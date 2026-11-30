"""APIC's own interface policies: always present, never declared or managed by the platform.

A policy group may select one of these by name (2026-11-30), 'default' included -- a NIP that
states 'default' gets it set explicitly; a group that names none leaves the relation unset. They are
created by the APIC itself (read from the lab APIC 2026-11-30: lacpLagPol, cdpIfPol and
lldpIfPol under uni/infra), so declaring one would make Terraform own -- and on a destroy
delete -- an APIC system object. The create tools therefore refuse these names, and a
reference to one needs no declaration.

The same three lists are in platform/python/generator/transformer.py (APIC_BUILTIN_POLICIES)
and platform/terraform/aci/main.tf (local.apic_builtin_policies); the unit tests of each side
pin them, so a change has to be made in all three.
"""
from __future__ import annotations

DEFAULT = "default"

LACP = (DEFAULT, "system-static-on", "system-lacp-active", "system-lacp-passive",
        "system-mac-pinning", "system-mac-pinning-physical-nic-load")
CDP = (DEFAULT, "system-cdp-enabled", "system-cdp-disabled")
LLDP = (DEFAULT, "system-lldp-enabled", "system-lldp-disabled")

BY_KIND = {"lacp": LACP, "cdp": CDP, "lldp": LLDP}


def is_builtin(kind: str, name: str | None) -> bool:
    return bool(name) and name in BY_KIND[kind]


def refuse_builtin_name(kind: str, name: str) -> str:
    """Schema validator helper for the create_<kind>_policy tools."""
    if name in BY_KIND[kind]:
        raise ValueError(
            f"'{name}' is one of APIC's built-in {kind.upper()} policies -- select it on a policy group "
            "by name instead; it must not be created or managed by the platform"
        )
    return name
