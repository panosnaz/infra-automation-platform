#!/usr/bin/env python3
"""Execution Framework -- Stage 2 (Validation), schema/determinism half.

Confirms a NetAsCode YAML file is well-formed before it enters the pipeline.
Does not touch Nautobot or OPA -- referential validation against live
Nautobot and Policy evaluation are separate, later stages (see
knowledge/architecture/Execution-Framework.md §2.2).

Each domain has its own shape: ACI's file is `apic: tenants: [...]`, EVPN's
is `fabric: devices: [...], tenants: [...]` (platform/python/generator/
evpn_transformer.py). Until 2026-11-17 only the ACI check existed, so EVPN's
validation failed on every run with "missing the top-level 'apic' key".

Usage:
    python3 validate_nac.py <path-to-yaml> [cisco_aci|vxlan_evpn]   (default cisco_aci)
"""
from __future__ import annotations

import ipaddress
import sys

import yaml

_EVPN_ROLES = {"leaf", "spine", "border-leaf"}
_MAX_ASN = 4294967295
_MAX_VNI = 16777214


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_aci(data) -> tuple[list[str], str]:
    """(problems, summary)."""
    if not isinstance(data, dict) or "apic" not in data:
        return ["missing the top-level 'apic' key"], ""
    tenants = (data["apic"] or {}).get("tenants")
    if not tenants:
        return ["has no tenants under 'apic.tenants'"], ""
    for tenant in tenants:
        if "name" not in tenant:
            return [f"a tenant entry is missing 'name': {tenant}"], ""
    names = ", ".join(t["name"] for t in tenants)
    return [], f"{len(tenants)} tenant(s) found: {names}"


def check_evpn(data) -> tuple[list[str], str]:
    """(problems, summary). Every problem is reported, not only the first."""
    if not isinstance(data, dict) or not isinstance(data.get("fabric"), dict):
        return ["missing the top-level 'fabric' key"], ""
    fabric = data["fabric"]
    problems: list[str] = []

    devices = fabric.get("devices")
    if not isinstance(devices, list) or not devices:
        problems.append("has no devices under 'fabric.devices': nothing to deploy")
        devices = []
    seen_devices: set[str] = set()
    for device in devices:
        name = device.get("name") if isinstance(device, dict) else None
        if not name:
            problems.append(f"a device entry is missing 'name': {device}")
            continue
        if name in seen_devices:
            problems.append(f"device {name} appears twice")
        seen_devices.add(name)
        asn = device.get("bgp_asn")
        if not _is_int(asn) or not 1 <= asn <= _MAX_ASN:
            problems.append(f"device {name}: bgp_asn {asn!r} is not an AS number")
        if device.get("role") not in _EVPN_ROLES:
            problems.append(f"device {name}: role {device.get('role')!r} is not one of {sorted(_EVPN_ROLES)}")
        for peer in device.get("bgp_peers") or []:
            try:
                ipaddress.ip_address(str(peer.get("peer_ip")))
            except ValueError:
                problems.append(f"device {name}: BGP peer address {peer.get('peer_ip')!r} is not an IP address")
            remote = peer.get("remote_asn")
            if not _is_int(remote) or not 1 <= remote <= _MAX_ASN:
                problems.append(f"device {name}: BGP peer {peer.get('peer_ip')}: remote_asn {remote!r} is not an AS number")

    tenants = fabric.get("tenants")
    if tenants is None:
        tenants = []
    if not isinstance(tenants, list):
        problems.append("'fabric.tenants' is not a list")
        tenants = []
    vnis: dict[int, str] = {}

    def _vni(value, where: str) -> None:
        if not _is_int(value) or not 1 <= value <= _MAX_VNI:
            problems.append(f"{where}: VNI {value!r} is not between 1 and {_MAX_VNI}")
        elif value in vnis:
            problems.append(f"{where}: VNI {value} is already used by {vnis[value]}")
        else:
            vnis[value] = where

    for tenant in tenants:
        tname = tenant.get("name") if isinstance(tenant, dict) else None
        if not tname:
            problems.append(f"a tenant entry is missing 'name': {tenant}")
            continue
        for vrf in tenant.get("vrfs") or []:
            if not vrf.get("name"):
                problems.append(f"tenant {tname}: a VRF entry is missing 'name'")
            elif "l3_vni" in vrf:
                _vni(vrf["l3_vni"], f"tenant {tname} VRF {vrf['name']}")
        for bd in tenant.get("bridge_domains") or []:
            if not bd.get("name"):
                problems.append(f"tenant {tname}: a bridge domain entry is missing 'name'")
                continue
            vlan = bd.get("vlan_id")
            if not _is_int(vlan) or not 1 <= vlan <= 4094:
                problems.append(f"tenant {tname} bridge domain {bd['name']}: vlan_id {vlan!r} is not between 1 and 4094")
            if "l2_vni" in bd:
                _vni(bd["l2_vni"], f"tenant {tname} bridge domain {bd['name']}")

    summary = (f"{len(devices)} device(s): {', '.join(sorted(seen_devices))}; "
               f"{len(tenants)} tenant(s)")
    return problems, summary


CHECKS = {"cisco_aci": check_aci, "vxlan_evpn": check_evpn}


def main() -> int:
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] not in CHECKS):
        print(f"Usage: validate_nac.py <path-to-yaml> [{'|'.join(CHECKS)}]", file=sys.stderr)
        return 2

    path = sys.argv[1]
    domain = sys.argv[2] if len(sys.argv) == 3 else "cisco_aci"
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    problems, summary = CHECKS[domain](data)
    if problems:
        for problem in problems:
            print(f"FAIL: {path}: {problem}", file=sys.stderr)
        return 1
    print(f"OK: {path} is well-formed ({domain}) -- {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
