"""Compute the Day-2 change between two generated NetAsCode YAML files (Ansible lane prototype).

Usage: yaml_delta.py OLD.yaml NEW.yaml OUT.yaml

Handled: EPGs added to or removed from an existing application profile; EPG physical-domain,
contract and static-path bindings added or removed; BD subnets added or removed; the BD
attributes arp_flooding and unicast_routing changed. Since 2026-11-10 also: filters and filter
entries; contracts, subjects and subject-filter bindings; OSPF interface policies; and, inside an
existing L3Out, static routes and next hops, external EPG subnets and interface-level BGP peers
(each add, change, remove). And these access policies: VLAN pools and ranges, physical domains,
AEPs with their domain bindings, leaf access port policy groups (AEP, named CDP and LLDP policy),
CDP / LLDP / LACP policies, PC and vPC policy groups, vPC domains, interface profiles with their
selectors and port blocks, and switch profiles with their selectors and interface-profile bindings.
Filter entries may also carry one TCP flag, an ICMP type, an ARP opcode and source ports; and
external EPGs may gain or lose contract bindings. L3Outs: a whole L3Out (BGP, OSPF or neither),
external EPGs, node profiles, nodes, interface profiles, port interfaces, the OSPF area, the
per-interface OSPF policy, route control profiles with contexts, and tenant match rules. Since 2026-12-14
also BFD interface policies and the BFD policy of an L3Out interface profile. Anything else that differs is listed as
unsupported and the script exits 3 without writing OUT, so this lane never silently skips part
of a change. Exit 0: delta written (possibly empty). Exit 1: bad input.

Evaluation prototype on branch eval/day2-ansible; not platform code.
"""
from __future__ import annotations

import copy
import re
import sys

import yaml

BD_ATTRS = {"arp_flooding": "arp_flooding", "unicast_routing": "enable_routing"}
EPG_BINDING_KEYS = ("domains", "provided_contracts", "consumed_contracts", "static_paths", "subnets")
EPG_KNOWN_KEYS = {"name", "bridge_domain", "description", *EPG_BINDING_KEYS}
KINDS = ("bd_update", "bd_subnet_add", "bd_subnet_remove", "epg_add", "epg_remove",
         "domain_add", "domain_remove", "contract_add", "contract_remove",
         "static_path_add", "static_path_remove", "epg_subnet_add", "epg_subnet_remove",
         # Batch 2 (2026-11-10). A *_set item is an add or an in-place change; "new: true" marks
         # an add, which is what gen_imports.py turns into an import block.
         "filter_set", "filter_remove", "filter_entry_set", "filter_entry_remove",
         "ct_set", "ct_remove", "subject_set", "subject_remove",
         "subject_filter_add", "subject_filter_remove",
         "ospf_policy_set", "ospf_policy_remove", "bfd_policy_set", "bfd_policy_remove",
         "static_route_set", "static_route_remove", "static_nh_set", "static_nh_remove",
         "extsubnet_set", "extsubnet_remove", "bgp_peer_set", "bgp_peer_remove",
         # Batch 3: access policies. These belong to the fabric, not to a tenant.
         "vlan_pool_set", "vlan_pool_remove", "vlan_range_set", "vlan_range_remove",
         "phys_domain_set", "phys_domain_remove", "aep_set", "aep_remove",
         "aep_domain_add", "aep_domain_remove", "ipg_set", "ipg_remove",
         # Batch 4
         "extepg_contract_add", "extepg_contract_remove",
         "cdp_set", "cdp_remove", "lldp_set", "lldp_remove", "lacp_set", "lacp_remove",
         "bundle_set", "bundle_remove", "vpc_domain_set", "vpc_domain_remove",
         "intprof_set", "intprof_remove", "port_selector_set", "port_selector_remove",
         "port_block_set", "port_block_remove",
         "swprof_set", "swprof_remove", "leaf_selector_set", "leaf_selector_remove",
         "swprof_intprof_add", "swprof_intprof_remove",
         # Batch 5: L3Out structure and route control
         "match_rule_set", "match_rule_remove", "match_prefix_set", "match_prefix_remove",
         "l3out_set", "l3out_remove", "rcp_set", "rcp_remove", "rctx_set", "rctx_remove",
         "extepg_set", "extepg_remove", "np_set", "np_remove", "node_set", "node_remove",
         "ifp_set", "ifp_remove", "intf_set", "intf_remove", "ospfif_set", "ospfif_remove",
         "bfdif_set", "bfdif_remove")

# Keys each object may carry for this lane to handle it. Anything else refuses the whole change.
ENTRY_KEYS = {"name", "description", "ether_type", "ip_protocol", "dest_from_port", "dest_to_port",
              "source_from_port", "source_to_port", "stateful", "apply_to_fragments",
              "tcp_rules", "icmpv4_type", "icmpv6_type", "arp_opcode"}
# APIC value (what the YAML and Terraform use) -> cisco.aci module choice.
TCP_FLAG = {"est": "established", "ack": "acknowledgment", "fin": "finish", "rst": "reset", "syn": "synchronize",
            "unspecified": "unspecified"}
ICMP4 = {"echo": "echo", "echo-rep": "echo_reply", "dst-unreach": "dst_unreachable", "src-quench": "src_quench",
         "time-exceeded": "time_exceeded", "unspecified": "unspecified"}
ICMP6 = {"dst-unreach": "dst_unreachable", "echo-req": "echo_request", "echo-rep": "echo_reply",
         "nbr-advert": "neighbor_advertisement", "nbr-solicit": "neighbor_solicitation", "redirect": "redirect",
         "time-exceeded": "time_exceeded", "unspecified": "unspecified"}
ARP = {"req": "arp_request", "reply": "arp_reply", "unspecified": "unspecified"}


def _entry_item(unsupported, label, e):
    """Module parameters for one filter entry; anything the module cannot express is refused."""
    item = {k: e[k] for k in ("description", "ether_type", "ip_protocol", "dest_from_port", "dest_to_port",
                              "source_from_port", "source_to_port", "stateful", "apply_to_fragments") if k in e}
    # The APIC stores 22 as "ssh". cisco.aci 3.0.0 translates the other named ports, not this one,
    # so a literal 22 would be sent again as a change on every run.
    for key in ("dest_from_port", "dest_to_port", "source_from_port", "source_to_port"):
        if str(item.get(key)) == "22":
            item[key] = "ssh"
    for key, table, out in (("icmpv4_type", ICMP4, "icmp_msg_type"), ("icmpv6_type", ICMP6, "icmp6_msg_type"),
                            ("arp_opcode", ARP, "arp_flag")):
        if key in e:
            if e[key] not in table:
                unsupported.append(f"{label}: {key} {e[key]} (the module has no such choice)")
            else:
                item[out] = table[e[key]]
    if "tcp_rules" in e:
        rules = e["tcp_rules"] if isinstance(e["tcp_rules"], list) else [e["tcp_rules"]]
        if len(rules) != 1 or rules[0] not in TCP_FLAG:
            unsupported.append(f"{label}: tcp_rules {rules} (the module sets exactly one flag)")
        else:
            item["tcp_flags"] = TCP_FLAG[rules[0]]
    return item

SUBJECT_KEYS = {"name", "description", "filters", "priority", "reverse_filter_ports", "apply_both_directions"}
OSPF_POLICY_KEYS = {"name", "description", "network_type", "hello_interval", "dead_interval", "cost",
                    "priority", "passive"}
ROUTE_KEYS = {"prefix", "preference", "bfd", "description", "next_hops"}
HOP_KEYS = {"ip", "preference"}
EXTSUBNET_KEYS = {"ip", "scope", "aggregate"}
PEER_KEYS = {"ip", "remote_as", "local_as", "admin_state", "ttl", "weight", "allowed_self_as_count",
             "interface_key", "password_ref"}
OSPF_NETWORK_TYPE = {"point-to-point": "p2p", "broadcast": "bcast"}
BFD_POLICY_KEYS = {"name", "description", "admin_state", "detect_multiplier", "min_rx_interval", "min_tx_interval",
                   "echo_admin_state", "echo_rx_interval"}
# YAML key -> (cisco.aci 3.0.0 parameter of aci_interface_policy_bfd, the largest value that module accepts).
# Its checks are range(1, 50) and range(50, 999), so the APIC's maxima 50 and 999 fail there.
BFD_MODULE_PARAMS = {"admin_state": ("admin_state", None), "detect_multiplier": ("detection_multiplier", 49),
                     "min_rx_interval": ("min_receive_interval", 998), "min_tx_interval": ("min_transmit_interval", 998)}
# The module has no echo settings: apply.yml sends these APIC attributes with aci_rest, only where they differ.
BFD_ECHO_ATTRS = {"echo_admin_state": "echoAdminSt", "echo_rx_interval": "echoRxIntvl"}


def _diff(old: dict, new: dict):
    """(added keys, changed keys, removed keys) of two flat maps, each sorted."""
    return (sorted(set(new) - set(old), key=str), sorted((k for k in set(new) & set(old) if new[k] != old[k]), key=str),
            sorted(set(old) - set(new), key=str))


def _check_keys(unsupported, label, obj, allowed):
    extra = set(obj) - allowed
    if extra:
        unsupported.append(f"{label}: uses keys this lane does not handle: {sorted(extra)}")


def _without(d, key):
    return {k: v for k, v in d.items() if k != key}


def filters_and_contracts(delta, unsupported, tn, o, n):
    of, nf = by_name(o.get("filters")), by_name(n.get("filters"))
    for name in sorted(set(nf)):
        f = nf[name]
        is_new = name not in of
        changed = is_new or _without(of[name], "entries") != _without(f, "entries")
        oe, ne = by_name(of.get(name, {}).get("entries")), by_name(f.get("entries"))
        add, chg, rem = _diff(oe, ne)
        if changed or add or chg or rem:
            _check_keys(unsupported, f"{tn}/filter {name}", f, {"name", "description", "entries"})
        if changed:
            delta["filter_set"].append({"tenant": tn, "filter": name, "new": is_new,
                                        **({"description": f["description"]} if "description" in f else {})})
        for en in add + chg:
            e = ne[en]
            _check_keys(unsupported, f"{tn}/filter {name}/entry {en}", e, ENTRY_KEYS)
            delta["filter_entry_set"].append({
                "tenant": tn, "filter": name, "entry": en, "new": en in add,
                **_entry_item(unsupported, f"{tn}/filter {name}/entry {en}", e)})
        for en in rem:
            delta["filter_entry_remove"].append({"tenant": tn, "filter": name, "entry": en})
    for name in sorted(set(of) - set(nf)):
        delta["filter_remove"].append({"tenant": tn, "filter": name})  # its entries go with it

    oc, nc = by_name(o.get("contracts")), by_name(n.get("contracts"))
    for name in sorted(set(nc)):
        c = nc[name]
        is_new = name not in oc
        if is_new or oc[name] != c:
            _check_keys(unsupported, f"{tn}/contract {name}", c, {"name", "description", "scope", "subjects"})
        if is_new or _without(oc[name], "subjects") != _without(c, "subjects"):
            delta["ct_set"].append({"tenant": tn, "contract": name, "new": is_new,
                                    **{k: c[k] for k in ("scope", "description") if k in c}})
        osub, nsub = by_name(oc.get(name, {}).get("subjects")), by_name(c.get("subjects"))
        for sn in sorted(set(nsub)):
            sub = nsub[sn]
            sub_new = sn not in osub
            if sub_new or osub[sn] != sub:
                _check_keys(unsupported, f"{tn}/contract {name}/subject {sn}", sub, SUBJECT_KEYS)
            if sub_new or _without(osub[sn], "filters") != _without(sub, "filters"):
                delta["subject_set"].append({
                    "tenant": tn, "contract": name, "subject": sn, "new": sub_new,
                    **{k: sub[k] for k in ("description", "priority", "reverse_filter_ports", "apply_both_directions")
                       if k in sub}})
            old_f, new_f = set(osub.get(sn, {}).get("filters") or []), set(sub.get("filters") or [])
            for fl in sorted(new_f - old_f):
                delta["subject_filter_add"].append({"tenant": tn, "contract": name, "subject": sn, "filter": fl})
            for fl in sorted(old_f - new_f):
                delta["subject_filter_remove"].append({"tenant": tn, "contract": name, "subject": sn, "filter": fl})
        for sn in sorted(set(osub) - set(nsub)):
            delta["subject_remove"].append({"tenant": tn, "contract": name, "subject": sn})  # bindings go with it
    for name in sorted(set(oc) - set(nc)):
        delta["ct_remove"].append({"tenant": tn, "contract": name})  # its subjects go with it


def ospf_policies(delta, unsupported, tn, o, n):
    op, np_ = by_name(o.get("ospf_interface_policies")), by_name(n.get("ospf_interface_policies"))
    add, chg, rem = _diff(op, np_)
    for name in add + chg:
        p = np_[name]
        _check_keys(unsupported, f"{tn}/ospf interface policy {name}", p, OSPF_POLICY_KEYS)
        nt = str(p.get("network_type", "unspecified")).lower()
        delta["ospf_policy_set"].append({
            "tenant": tn, "policy": name, "new": name in add, "network_type": OSPF_NETWORK_TYPE.get(nt, nt),
            "controls": ["passive"] if p.get("passive") else ["unspecified"],
            **{k: p[k] for k in ("description", "hello_interval", "dead_interval", "cost", "priority") if k in p}})
    for name in rem:
        delta["ospf_policy_remove"].append({"tenant": tn, "policy": name})


def bfd_policies(delta, unsupported, tn, o, n):
    op, np_ = by_name(o.get("bfd_interface_policies")), by_name(n.get("bfd_interface_policies"))
    add, chg, rem = _diff(op, np_)
    for name in add + chg:
        p = np_[name]
        label = f"{tn}/BFD interface policy {name}"
        _check_keys(unsupported, label, p, BFD_POLICY_KEYS)
        item = {"tenant": tn, "policy": name, "new": name in add,
                **({"description": p["description"]} if "description" in p else {})}
        for key, (param, top) in BFD_MODULE_PARAMS.items():
            if p.get(key) is None:
                continue
            if top is not None and isinstance(p[key], int) and p[key] > top:
                unsupported.append(f"{label}: {key} {p[key]} (cisco.aci 3.0.0 accepts at most {top})")
            item[param] = p[key]
        echo = {attr: str(p[key]) for key, attr in BFD_ECHO_ATTRS.items() if p.get(key) is not None}
        if echo:
            item["echo"] = {"name": name, **echo}
        delta["bfd_policy_set"].append(item)
    for name in rem:
        delta["bfd_policy_remove"].append({"tenant": tn, "policy": name})


def _bfd_policy_name(ref, tn, declared):
    """(name the binding sends, problem). The module relates by name, which the APIC resolves in the
    tenant first and in common second, so a DN is accepted only where the name resolves to it."""
    ref = str(ref)
    if not ref.startswith("uni/"):
        return ref, None if ref in declared else f"BFD interface policy {ref} is not declared in the tenant"
    m = re.fullmatch(r"uni/tn-([^/]+)/bfdIfPol-([^/]+)", ref)
    if not m:
        return None, f"{ref} is not a BFD interface policy DN"
    owner, name = m.groups()
    if owner == tn:
        return name, None if name in declared else f"BFD interface policy {name} is not declared in the tenant"
    if owner != "common":
        return None, f"{ref} is in another tenant (the binding names a policy, resolved in {tn} or common only)"
    if name in declared:
        return None, f"{ref}: the tenant declares a policy of the same name, which the APIC would use instead"
    return name, None


def access_policies(delta, unsupported, old_apic, new_apic):
    """VLAN pools and ranges, physical domains, AEPs and leaf access port policy groups.
    Returns the two apic dicts with those parts taken out, for the caller's "anything else?" test."""
    orest, nrest = ({k: copy.deepcopy(v) for k, v in a.items() if k != "tenants"} for a in (old_apic, new_apic))

    def take(rest, section, key):
        return by_name((rest.get(section) or {}).pop(key, None))

    opools, npools = take(orest, "fabric_policies", "vlan_pools"), take(nrest, "fabric_policies", "vlan_pools")
    for name in sorted(npools):
        pool = npools[name]
        is_new = name not in opools
        if is_new or opools[name] != pool:
            _check_keys(unsupported, f"vlan pool {name}", pool, {"name", "alloc_mode", "description", "ranges"})
        if not is_new and opools[name].get("alloc_mode") != pool.get("alloc_mode"):
            unsupported.append(f"vlan pool {name}: allocation mode changed (the pool would be replaced)")
        if is_new or _without(opools[name], "ranges") != _without(pool, "ranges"):
            delta["vlan_pool_set"].append({"pool": name, "alloc_mode": pool["alloc_mode"], "new": is_new,
                                           **({"description": pool["description"]} if "description" in pool else {})})
        orng = {(r["from"], r["to"]): r for r in opools.get(name, {}).get("ranges") or []}
        nrng = {(r["from"], r["to"]): r for r in pool.get("ranges") or []}
        add, chg, rem = _diff(orng, nrng)
        for k in add + chg:
            r = nrng[k]
            _check_keys(unsupported, f"vlan pool {name} range {k[0]}-{k[1]}", r, {"from", "to", "role", "alloc_mode", "description"})
            if r.get("role", "external") != "external":
                unsupported.append(f"vlan pool {name} range {k[0]}-{k[1]}: role {r['role']} (the module cannot set it)")
            delta["vlan_range_set"].append({"pool": name, "pool_alloc_mode": pool["alloc_mode"], "from": k[0], "to": k[1],
                                            "alloc_mode": r.get("alloc_mode", "inherit"), "new": k in add,
                                            **({"description": r["description"]} if "description" in r else {})})
        for k in rem:
            delta["vlan_range_remove"].append({"pool": name, "pool_alloc_mode": pool["alloc_mode"], "from": k[0], "to": k[1]})
    for name in sorted(set(opools) - set(npools)):
        delta["vlan_pool_remove"].append({"pool": name, "alloc_mode": opools[name]["alloc_mode"]})  # ranges go with it

    odom, ndom = take(orest, "access_policies", "physical_domains"), take(nrest, "access_policies", "physical_domains")
    add, chg, rem = _diff(odom, ndom)
    for name in add + chg:
        d = ndom[name]
        _check_keys(unsupported, f"physical domain {name}", d, {"name", "vlan_pool"})
        pool = d.get("vlan_pool")
        if name in chg and not pool:
            unsupported.append(f"physical domain {name}: VLAN pool removed")
        if pool and pool not in npools:
            unsupported.append(f"physical domain {name}: VLAN pool {pool} is not declared")
        delta["phys_domain_set"].append({"domain": name, "new": name in add,
                                         **({"pool": pool, "pool_alloc_mode": npools[pool]["alloc_mode"]}
                                            if pool in npools else {})})
    for name in rem:
        delta["phys_domain_remove"].append({"domain": name})

    def aep_domains(a):
        out = {}
        for d in a.get("domains") or []:
            dn, dt = (d, "physical") if isinstance(d, str) else (d["name"], d.get("type", "physical"))
            out[dn] = {"physical": "phys", "l3": "l3dom"}.get(dt, dt)
        return out

    oaep, naep = take(orest, "access_policies", "aeps"), take(nrest, "access_policies", "aeps")
    for name in sorted(naep):
        a = naep[name]
        is_new = name not in oaep
        if is_new or oaep[name] != a:
            _check_keys(unsupported, f"AEP {name}", a, {"name", "domains"})
        if is_new:
            delta["aep_set"].append({"aep": name, "new": True})
        od, nd = aep_domains(oaep.get(name, {})), aep_domains(a)
        for dn in sorted(nd):
            if od.get(dn) == nd[dn]:
                continue   # unchanged: nothing to apply, so its type is not judged (2026-11-27, vmm on HOST_AAEP)
            if nd[dn] not in ("phys", "l3dom"):
                unsupported.append(f"AEP {name}: domain {dn} of type {nd[dn]}")
            else:
                delta["aep_domain_add"].append({"aep": name, "domain": dn, "domain_type": nd[dn]})
        for dn in sorted(set(od) - set(nd)):
            delta["aep_domain_remove"].append({"aep": name, "domain": dn, "domain_type": od[dn]})
    for name in sorted(set(oaep) - set(naep)):
        delta["aep_remove"].append({"aep": name})  # its domain bindings go with it

    key = "leaf_interface_policy_groups"
    oipg, nipg = take(orest, "access_policies", key), take(nrest, "access_policies", key)
    add, chg, rem = _diff(oipg, nipg)
    for name in add + chg:
        g = nipg[name]
        _check_keys(unsupported, f"leaf access port policy group {name}", g, {"name", "aep", "cdp_policy", "lldp_policy"})
        for rel in ("aep", "cdp_policy", "lldp_policy"):
            if name in chg and rel in oipg[name] and rel not in g:
                unsupported.append(f"leaf access port policy group {name}: {rel} removed")
        delta["ipg_set"].append({"policy_group": name, "new": name in add,
                                 **{k: g[k] for k in ("aep", "cdp_policy", "lldp_policy") if k in g}})
    for name in rem:
        delta["ipg_remove"].append({"policy_group": name})

    def simple(key, kind, allowed, build):
        o_, n_ = take(orest, "access_policies", key), take(nrest, "access_policies", key)
        add, chg, rem = _diff(o_, n_)
        for name in add + chg:
            _check_keys(unsupported, f"{key} {name}", n_[name], allowed)
            delta[f"{kind}_set"].append({"name": name, "new": name in add, **build(n_[name])})
        for name in rem:
            delta[f"{kind}_remove"].append({"name": name, **build(o_[name])})
        return n_

    on = lambda v: {"enabled": True, "disabled": False}.get(v, v)  # noqa: E731
    simple("cdp_interface_policies", "cdp", {"name", "admin_state", "description"},
           lambda x: {**({"admin_state": on(x["admin_state"])} if "admin_state" in x else {}),
                      **({"description": x["description"]} if "description" in x else {})})
    simple("lldp_interface_policies", "lldp", {"name", "receive_state", "transmit_state", "description"},
           lambda x: {**{k: on(x[k]) for k in ("receive_state", "transmit_state") if k in x},
                      **({"description": x["description"]} if "description" in x else {})})
    simple("lacp_policies", "lacp", {"name", "mode", "min_links", "max_links"},
           lambda x: {k: x[k] for k in ("mode", "min_links", "max_links") if k in x})
    simple("vpc_domains", "vpc_domain", {"name", "domain_id", "node1", "node2", "vpc_domain_policy"},
           lambda x: {k: x[k] for k in ("domain_id", "node1", "node2", "vpc_domain_policy") if k in x})
    bundles = simple("pc_vpc_policy_groups", "bundle",
                     {"name", "bundle_type", "aep", "lacp_policy", "cdp_policy", "lldp_policy", "description"},
                     lambda x: {"lag_type": "node" if x["bundle_type"] == "vpc" else "link",
                                **{k: x[k] for k in ("aep", "lacp_policy", "cdp_policy", "lldp_policy", "description")
                                   if k in x}})

    def interface_type(policy_group):
        b = bundles.get(policy_group)
        return "switch_port" if b is None else ("vpc" if b["bundle_type"] == "vpc" else "port_channel")

    oprof, nprof = take(orest, "access_policies", "access_port_profiles"), take(nrest, "access_policies", "access_port_profiles")
    for pn in sorted(nprof):
        prof = nprof[pn]
        is_new = pn not in oprof
        if is_new or oprof[pn] != prof:
            _check_keys(unsupported, f"interface profile {pn}", prof, {"name", "description", "selectors"})
        if is_new or _without(oprof[pn], "selectors") != _without(prof, "selectors"):
            delta["intprof_set"].append({"profile": pn, "new": is_new,
                                         **({"description": prof["description"]} if "description" in prof else {})})
        osel, nsel = by_name(oprof.get(pn, {}).get("selectors")), by_name(prof.get("selectors"))
        for sn in sorted(nsel):
            sel = nsel[sn]
            sel_new = sn not in osel
            label = f"interface profile {pn}/selector {sn}"
            if sel_new or osel[sn] != sel:
                _check_keys(unsupported, label, sel, {"name", "blocks", "policy_group", "selector_type"})
                if sel.get("selector_type", "range") != "range":
                    unsupported.append(f"{label}: selector type {sel['selector_type']}")
            oblk, nblk = by_name(osel.get(sn, {}).get("blocks")), by_name(sel.get("blocks"))
            if not nblk:
                unsupported.append(f"{label}: no port block (the module creates a selector with its first block)")
                continue

            def block(bn):
                b = nblk[bn]
                _check_keys(unsupported, f"{label}/block {bn}", b, {"name", "from_card", "to_card", "from_port", "to_port"})
                return {"profile": pn, "selector": sn, "block": bn, "from_card": b["from_card"],
                        "to_card": b.get("to_card", b["from_card"]), "from_port": b["from_port"],
                        "to_port": b.get("to_port", b["from_port"])}

            first = sorted(nblk)[0]
            if sel_new or _without(osel[sn], "blocks") != _without(sel, "blocks"):
                # The module creates selector, first block and policy-group relation in one call.
                delta["port_selector_set"].append({**block(first), "policy_group": sel["policy_group"],
                                                   "interface_type": interface_type(sel["policy_group"]), "new": sel_new})
            add, chg, rem = _diff(oblk, nblk)
            for bn in add + chg:
                delta["port_block_set"].append({**block(bn), "new": bn in add})
            for bn in rem:
                delta["port_block_remove"].append({"profile": pn, "selector": sn, "block": bn})
        for sn in sorted(set(osel) - set(nsel)):
            delta["port_selector_remove"].append({"profile": pn, "selector": sn})  # its blocks go with it
    for pn in sorted(set(oprof) - set(nprof)):
        delta["intprof_remove"].append({"profile": pn})  # its selectors go with it

    osw, nsw = take(orest, "access_policies", "leaf_profiles"), take(nrest, "access_policies", "leaf_profiles")
    for pn in sorted(nsw):
        prof = nsw[pn]
        is_new = pn not in osw
        if is_new or osw[pn] != prof:
            _check_keys(unsupported, f"switch profile {pn}", prof, {"name", "selectors", "access_port_profiles"})
        if is_new:
            delta["swprof_set"].append({"profile": pn, "new": True})
        osel, nsel = by_name(osw.get(pn, {}).get("selectors")), by_name(prof.get("selectors"))
        for sn in sorted(nsel):
            sel = nsel[sn]
            label = f"switch profile {pn}/selector {sn}"
            if sn in osel and osel[sn] == sel:
                continue
            _check_keys(unsupported, label, sel, {"name", "node_blocks", "selector_type"})
            if sel.get("selector_type", "range") != "range":
                unsupported.append(f"{label}: selector type {sel['selector_type']}")
            if sn in osel:
                unsupported.append(f"{label}: changed in place (remove and add it instead)")
                continue
            blocks = sel.get("node_blocks") or []
            if len(blocks) != 1:
                unsupported.append(f"{label}: {len(blocks)} node blocks (the module creates a selector with exactly one)")
                continue
            b = blocks[0]
            _check_keys(unsupported, f"{label}/block {b['name']}", b, {"name", "from_node", "to_node"})
            delta["leaf_selector_set"].append({"profile": pn, "selector": sn, "block": b["name"], "from_node": b["from_node"],
                                               "to_node": b.get("to_node", b["from_node"]), "new": True})
        for sn in sorted(set(osel) - set(nsel)):
            b = (osel[sn].get("node_blocks") or [{}])[0]
            delta["leaf_selector_remove"].append({"profile": pn, "selector": sn, "block": b.get("name")})
        oi, ni = set(osw.get(pn, {}).get("access_port_profiles") or []), set(prof.get("access_port_profiles") or [])
        for ip in sorted(ni - oi):
            delta["swprof_intprof_add"].append({"profile": pn, "interface_profile": ip})
        for ip in sorted(oi - ni):
            delta["swprof_intprof_remove"].append({"profile": pn, "interface_profile": ip})
    for pn in sorted(set(osw) - set(nsw)):
        delta["swprof_remove"].append({"profile": pn})  # selectors and bindings go with it
    return orest, nrest


L3OUT_KEYS = {"name", "vrf", "domain", "protocol", "description", "external_epgs", "node_profiles",
              "ospf_interfaces", "route_control_profiles"}
EXTEPG_KEYS = {"name", "description", "subnets", "provided_contracts", "consumed_contracts", "route_control_profiles"}
NODE_KEYS = {"pod_id", "node_id", "router_id", "router_id_as_loopback", "static_routes"}
INTF_KEYS = {"ip", "mtu", "svi", "mode", "port", "vlan", "module", "pod_id", "node_id", "interface_key", "bgp_peers"}
OSPFIF_KEYS = {"area", "name", "policy", "area_type", "interface_key"}
RCTX_KEYS = {"name", "order", "action", "set_rule", "match_rule", "description"}
PREFIX_KEYS = {"ip", "aggregate", "description", "less_than_mask", "greater_than_mask"}
L3OUT_PARTS = ("meta", "extepg", "extrp", "subnet", "ct", "np", "node", "route", "hop", "ifp", "intf", "peer",
               "ospfif", "bfdif", "rcp", "rctx")


def _flatten_l3out(l3, check=None):
    """One flat map per kind of object inside an L3Out. `check(label, obj, allowed)` validates keys
    (passed for the new YAML only: what is already deployed is not this change's business)."""
    check = check or (lambda *a: None)
    m = {k: {} for k in L3OUT_PARTS}
    if l3 is None:
        return m
    check("", l3, L3OUT_KEYS)
    ospf_ifs = l3.get("ospf_interfaces") or []
    meta = {k: l3.get(k) for k in ("vrf", "domain", "protocol", "description")}
    if l3.get("protocol") == "ospf":  # same derivation as main.tf's aci_l3out_ospf_external_policy
        first = ospf_ifs[0] if ospf_ifs else {}
        # area_ctrl is the APIC default; cisco.aci 3.0.0 fails ("can only join an iterable") without it.
        # The APIC stores area 0 as "backbone"; sending 0.0.0.0 reports a change on every run
        # (measured 2026-11-11).
        area = str(first.get("area", "0.0.0.0"))
        meta["ospf"] = {"area_id": "backbone" if area in ("0", "0.0.0.0") else area,
                        "area_type": first.get("area_type", "regular"),
                        "area_ctrl": ["redistribute", "summary"]}
    m["meta"][()] = meta
    for epg in l3.get("external_epgs") or []:
        check(f"external EPG {epg['name']}", epg, EXTEPG_KEYS)
        m["extepg"][epg["name"]] = {k: epg[k] for k in ("description",) if k in epg}
        for sn in epg.get("subnets") or []:
            m["subnet"][(epg["name"], sn["ip"])] = sn
        for key, ctype in (("provided_contracts", "provider"), ("consumed_contracts", "consumer")):
            for c in epg.get(key) or []:
                m["ct"][(epg["name"], ctype, c)] = True
        for rp in epg.get("route_control_profiles") or []:
            check(f"external EPG {epg['name']}/route profile", rp, {"name", "direction"})
            m["extrp"][(epg["name"], rp["direction"], rp["name"])] = True
    for prof in l3.get("node_profiles") or []:
        check(f"node profile {prof['name']}", prof, {"name", "description", "nodes", "interface_profiles"})
        m["np"][prof["name"]] = {k: prof[k] for k in ("description",) if k in prof}
        for node in prof.get("nodes") or []:
            nk = (prof["name"], node.get("pod_id", 1), node["node_id"])
            check(f"node profile {prof['name']}/node {node['node_id']}", node, NODE_KEYS)
            m["node"][nk] = {k: node[k] for k in ("router_id", "router_id_as_loopback") if k in node}
            for r in node.get("static_routes") or []:
                rk = (*nk, r["prefix"])
                m["route"][rk] = {k: v for k, v in r.items() if k != "next_hops"}
                for h in r.get("next_hops") or []:
                    m["hop"][(*rk, h["ip"])] = h
        for ifp in prof.get("interface_profiles") or []:
            check(f"interface profile {ifp['name']}", ifp, {"name", "description", "interfaces", "bfd_interface_policy"})
            m["ifp"][(prof["name"], ifp["name"])] = {k: ifp[k] for k in ("description",) if k in ifp}
            if ifp.get("bfd_interface_policy") is not None:
                m["bfdif"][(prof["name"], ifp["name"])] = {"policy": ifp["bfd_interface_policy"]}
            for it in ifp.get("interfaces") or []:
                label = f"interface profile {ifp['name']}/interface"
                if it.get("path_type", "port") != "port":
                    check(label, {"path_type": 1}, set())  # vPC and other path types stay in lane 1
                    continue
                check(f"{label} eth{it['module']}/{it['port']}", it, INTF_KEYS)
                ik = (prof["name"], ifp["name"], it.get("pod_id", 1), it["node_id"], it["module"], it["port"])
                m["intf"][ik] = {k: it[k] for k in ("ip", "mtu", "svi", "mode", "vlan") if k in it}
                for peer in it.get("bgp_peers") or []:
                    m["peer"][(*ik, peer["ip"])] = peer
    for o in ospf_ifs:
        check(f"OSPF interface {o.get('interface_key')}", o, OSPFIF_KEYS)
        key = str(o.get("interface_key") or "")
        if key.count("/") != 1:
            check(f"OSPF interface '{key}'", {"interface_key not of the form NodeProfile/InterfaceProfile": 1}, set())
            continue
        m["ospfif"][tuple(key.split("/"))] = {k: o[k] for k in ("policy",) if o.get(k) is not None}
    for rcp in l3.get("route_control_profiles") or []:
        check(f"route control profile {rcp['name']}", rcp, {"name", "type", "description", "contexts"})
        m["rcp"][rcp["name"]] = {"type": rcp.get("type", "global"), **{k: rcp[k] for k in ("description",) if k in rcp}}
        for ctx in rcp.get("contexts") or []:
            label = f"route control profile {rcp['name']}/context {ctx['name']}"
            check(label, ctx, RCTX_KEYS)
            if ctx.get("set_rule") is not None:
                check(label, {"set_rule": 1}, set())
            m["rctx"][(rcp["name"], ctx["name"])] = {k: ctx[k] for k in ("order", "action", "match_rule", "description")
                                                     if ctx.get(k) is not None}
    return m


def match_rules(delta, unsupported, tn, o, n):
    om, nm = by_name(o.get("match_rules")), by_name(n.get("match_rules"))
    for name in sorted(nm):
        rule = nm[name]
        is_new = name not in om
        if is_new or om[name] != rule:
            _check_keys(unsupported, f"{tn}/match rule {name}", rule, {"name", "description", "prefixes"})
        if is_new or _without(om[name], "prefixes") != _without(rule, "prefixes"):
            delta["match_rule_set"].append({"tenant": tn, "match_rule": name, "new": is_new,
                                            **({"description": rule["description"]} if "description" in rule else {})})
        op_ = {x["ip"]: x for x in om.get(name, {}).get("prefixes") or []}
        np_ = {x["ip"]: x for x in rule.get("prefixes") or []}
        add, chg, rem = _diff(op_, np_)
        for ip in add + chg:
            x = np_[ip]
            _check_keys(unsupported, f"{tn}/match rule {name}/prefix {ip}", x, PREFIX_KEYS)
            delta["match_prefix_set"].append({
                "tenant": tn, "match_rule": name, "ip": ip, "new": ip in add,
                **({"aggregate": "yes" if x["aggregate"] else "no"} if "aggregate" in x else {}),
                **({"from_prefix_length": x["greater_than_mask"]} if "greater_than_mask" in x else {}),
                **({"to_prefix_length": x["less_than_mask"]} if "less_than_mask" in x else {}),
                **({"description": x["description"]} if "description" in x else {})})
        for ip in rem:
            delta["match_prefix_remove"].append({"tenant": tn, "match_rule": name, "ip": ip})
    for name in sorted(set(om) - set(nm)):
        delta["match_rule_remove"].append({"tenant": tn, "match_rule": name})  # its prefixes go with it


def l3outs(delta, unsupported, tn, o, n, declared_l3_domains=()):
    ol, nl = by_name(o.get("l3outs")), by_name(n.get("l3outs"))
    old_domains = {l.get("domain") for l in ol.values()} | set(declared_l3_domains)
    known_ospf = {p["name"] for p in n.get("ospf_interface_policies") or []} | \
                 {x.get("policy") for l in ol.values() for x in l.get("ospf_interfaces") or []}
    known_bfd = {p["name"] for p in n.get("bfd_interface_policies") or []}
    for name in sorted(set(ol) - set(nl)):
        delta["l3out_remove"].append({"tenant": tn, "l3out": name})  # everything inside goes with it
    for name in sorted(nl):
        base = {"tenant": tn, "l3out": name}
        l3_new = name not in ol

        def check(label, obj, allowed, _name=name):
            _check_keys(unsupported, f"{tn}/{_name}" + (f"/{label}" if label else ""), obj, allowed)

        fo = _flatten_l3out(ol.get(name))
        fn = _flatten_l3out(nl[name], check if l3_new or ol[name] != nl[name] else None)

        meta, ometa = fn["meta"][()], fo["meta"].get(())
        if l3_new or ometa != meta:
            if not l3_new and ometa.get("protocol") != meta.get("protocol"):
                unsupported.append(f"{tn}/{name}: routing protocol changed")
            if meta.get("protocol") not in (None, "bgp", "ospf"):
                unsupported.append(f"{tn}/{name}: protocol {meta['protocol']}")
            if meta.get("domain") and meta["domain"] not in old_domains:
                unsupported.append(f"{tn}/{name}: L3 domain {meta['domain']} does not exist yet (Terraform would create it)")
            delta["l3out_set"].append({**base, "new": l3_new, "vrf": meta["vrf"],
                                       **{k: meta[k] for k in ("domain", "description", "ospf") if meta.get(k) is not None},
                                       **({"l3protocol": [meta["protocol"]]} if meta.get("protocol") else {})})

        add, chg, rem = _diff(fo["rcp"], fn["rcp"])
        for k in add + chg:
            delta["rcp_set"].append({**base, "profile": k, "new": k in add, **fn["rcp"][k]})
        for k in rem:
            delta["rcp_remove"].append({**base, "profile": k})
        add, chg, rem = _diff(fo["rctx"], fn["rctx"])
        for k in add + chg:
            delta["rctx_set"].append({**base, "profile": k[0], "context": k[1], "new": k in add, **fn["rctx"][k]})
        for k in rem:
            delta["rctx_remove"].append({**base, "profile": k[0], "context": k[1]})

        # External EPGs. Their route-profile bindings are set by the same module call.
        if set(fo["extrp"]) - set(fn["extrp"]) and not l3_new:
            lost = sorted(k for k in set(fo["extrp"]) - set(fn["extrp"]) if k[0] in fn["extepg"])
            if lost:
                unsupported.append(f"{tn}/{name}: route profile removed from external EPG {lost[0][0]} "
                                   "(the module cannot clear it)")
        add, chg, rem = _diff(fo["extepg"], fn["extepg"])
        grew = {k[0] for k in set(fn["extrp"]) - set(fo["extrp"])}
        for k in sorted(set(add + chg) | grew):
            rps = {f"{d}_profile": rp for (e, d, rp) in sorted(fn["extrp"]) if e == k}
            delta["extepg_set"].append({**base, "extepg": k, "new": k in add, **fn["extepg"][k],
                                        **({"route_control_profiles": rps} if rps else {}),
                                        "new_route_profiles": [{"direction": d, "name": rp}
                                                               for (e, d, rp) in sorted(set(fn["extrp"]) - set(fo["extrp"])) if e == k]})
        for k in rem:
            delta["extepg_remove"].append({**base, "extepg": k})
        for k in sorted(set(fn["ct"]) - set(fo["ct"])):
            delta["extepg_contract_add"].append({**base, "extepg": k[0], "contract_type": k[1], "contract": k[2]})
        for k in sorted(set(fo["ct"]) - set(fn["ct"])):
            delta["extepg_contract_remove"].append({**base, "extepg": k[0], "contract_type": k[1], "contract": k[2]})
        add, chg, rem = _diff(fo["subnet"], fn["subnet"])
        for k in add + chg:
            sn = fn["subnet"][k]
            check(f"{k[0]}/subnet {k[1]}", sn, EXTSUBNET_KEYS)
            delta["extsubnet_set"].append({**base, "extepg": k[0], "network": k[1], "new": k in add,
                                           **{x: sn[x] for x in ("scope", "aggregate") if x in sn}})
        for k in rem:
            delta["extsubnet_remove"].append({**base, "extepg": k[0], "network": k[1]})

        # Node profiles, nodes, interface profiles, interfaces, per-interface OSPF.
        add, chg, rem = _diff(fo["np"], fn["np"])
        for k in add + chg:
            delta["np_set"].append({**base, "node_profile": k, "new": k in add, **fn["np"][k]})
        for k in rem:
            delta["np_remove"].append({**base, "node_profile": k})
        add, chg, rem = _diff(fo["node"], fn["node"])
        for k in add + chg:
            v = fn["node"][k]
            delta["node_set"].append({**base, "node_profile": k[0], "pod": k[1], "node": k[2], "new": k in add,
                                      **({"router_id": v["router_id"]} if "router_id" in v else {}),
                                      **({"router_id_as_loopback": "yes" if v["router_id_as_loopback"] else "no"}
                                         if "router_id_as_loopback" in v else {})})
        for k in rem:
            delta["node_remove"].append({**base, "node_profile": k[0], "pod": k[1], "node": k[2]})
        add, chg, rem = _diff(fo["ifp"], fn["ifp"])
        for k in add + chg:
            delta["ifp_set"].append({**base, "node_profile": k[0], "interface_profile": k[1], "new": k in add, **fn["ifp"][k]})
        for k in rem:
            delta["ifp_remove"].append({**base, "node_profile": k[0], "interface_profile": k[1]})

        def intf(k):
            return {**base, "node_profile": k[0], "interface_profile": k[1], "pod": k[2], "node": k[3],
                    "module": k[4], "port": k[5]}

        add, chg, rem = _diff(fo["intf"], fn["intf"])
        for k in add + chg:
            v = fn["intf"][k]
            # Same derivation as main.tf's aci_l3out_path_attachment.
            itype = "ext-svi" if v.get("svi") else ("sub-interface" if v.get("vlan") is not None else "l3-port")
            delta["intf_set"].append({**intf(k), "new": k in add, "interface_type": itype,
                                      **({"address": v["ip"]} if "ip" in v else {}),
                                      **({"encap": f"vlan-{v['vlan']}"} if v.get("vlan") is not None else {}),
                                      **{x: v[x] for x in ("mode", "mtu") if x in v}})
        for k in rem:
            delta["intf_remove"].append(intf(k))
        add, chg, rem = _diff(fo["ospfif"], fn["ospfif"])
        for k in add + chg:
            v = fn["ospfif"][k]
            if k not in fn["ifp"]:
                unsupported.append(f"{tn}/{name}: OSPF interface {k[0]}/{k[1]} names no interface profile of this L3Out")
            if v.get("policy") and v["policy"] not in known_ospf:
                unsupported.append(f"{tn}/{name}: OSPF interface policy {v['policy']} is not declared (Terraform would infer it)")
            delta["ospfif_set"].append({**base, "node_profile": k[0], "interface_profile": k[1], "new": k in add, **v})
        for k in rem:
            delta["ospfif_remove"].append({**base, "node_profile": k[0], "interface_profile": k[1]})
        add, chg, rem = _diff(fo["bfdif"], fn["bfdif"])
        for k in add + chg:
            policy, problem = _bfd_policy_name(fn["bfdif"][k]["policy"], tn, known_bfd)
            if problem:
                unsupported.append(f"{tn}/{name}: interface profile {k[0]}/{k[1]}: {problem}")
            delta["bfdif_set"].append({**base, "node_profile": k[0], "interface_profile": k[1], "new": k in add,
                                       "policy": policy})
        for k in rem:
            delta["bfdif_remove"].append({**base, "node_profile": k[0], "interface_profile": k[1]})

        def route(k):
            return {**base, "node_profile": k[0], "pod": k[1], "node": k[2], "prefix": k[3]}

        add, chg, rem = _diff(fo["route"], fn["route"])
        for k in add + chg:
            r = fn["route"][k]
            check(f"node-{k[2]}/route {k[3]}", {**r, "next_hops": 1}, ROUTE_KEYS)
            # Same defaults as main.tf's aci_l3out_static_route.
            delta["static_route_set"].append({**route(k), "new": k in add, "preference": r.get("preference", 1),
                                              "bfd": "bfd" if r.get("bfd") else "unspecified",
                                              **({"description": r["description"]} if "description" in r else {})})
        for k in rem:
            delta["static_route_remove"].append(route(k))  # its next hops go with it
        gone = set(rem)
        add, chg, rem = _diff(fo["hop"], fn["hop"])
        for k in add + chg:
            h = fn["hop"][k]
            check(f"node-{k[2]}/route {k[3]}/next hop {k[4]}", h, HOP_KEYS)
            delta["static_nh_set"].append({**route(k[:4]), "nexthop": k[4], "new": k in add,
                                           **({"preference": h["preference"]} if "preference" in h else {})})
        for k in rem:
            if k[:4] not in gone:
                delta["static_nh_remove"].append({**route(k[:4]), "nexthop": k[4]})

        def peer(k):
            return {**intf(k[:6]), "peer_ip": k[6]}

        add, chg, rem = _diff(fo["peer"], fn["peer"])
        for k in add + chg:
            pr = fn["peer"][k]
            check(f"BGP peer {k[6]}", pr, PEER_KEYS)
            for req in ("remote_as", "local_as"):
                if req not in pr:
                    unsupported.append(f"{tn}/{name}/BGP peer {k[6]}: {req} is missing")
            # Same defaults as main.tf's aci_bgp_peer_connectivity_profile, so both tools send the same values.
            delta["bgp_peer_set"].append({**peer(k), "new": k in add, "remote_as": pr.get("remote_as"),
                                          "local_as": pr.get("local_as"),
                                          "admin_state": "enabled" if pr.get("admin_state", True) else "disabled",
                                          "ttl": pr.get("ttl", 1), "weight": pr.get("weight", 0),
                                          "allowed_self_as_count": pr.get("allowed_self_as_count", 0),
                                          # A Vault reference, never the password: apply.yml looks it up.
                                          **({"password_ref": pr["password_ref"]} if pr.get("password_ref") else {})})
        for k in rem:
            delta["bgp_peer_remove"].append(peer(k))


def by_name(items):
    return {i["name"]: i for i in items or []}


def subnet_scope(s):
    return [k for k in ("private", "public", "shared") if s.get(k)] or ["private"]


def domain_items(epg):
    out = {}
    for d in epg.get("domains", []) or []:
        out[d["name"]] = d
    return out


STATIC_PATH_TYPES = ("port", "port_channel", "vpc")


def path_key(p):
    """The path's APIC target (tDn): one key per path, whatever its type. A FEX path, which the
    executor does not run, still gets a key so that it can be reported as unsupported."""
    pod, kind = p.get("pod_id", 1), p.get("path_type", "port")
    if kind == "vpc":
        a, b = sorted((int(p["node_id"]), int(p["node_id2"])))
        return f"topology/pod-{pod}/protpaths-{a}-{b}/pathep-[{p['policy_group']}]"
    if kind == "port_channel":
        return f"topology/pod-{pod}/paths-{p['node_id']}/pathep-[{p['policy_group']}]"
    if kind == "port":
        return f"topology/pod-{pod}/paths-{p['node_id']}/pathep-[eth{p.get('module', 1)}/{p['port']}]"
    return f"{kind}:{sorted(p.items())}"


def static_path_item(base, p):
    """One static_path_add/remove item: what aci_static_binding_to_epg needs (interface_type, leafs,
    interface), the APIC target `path`, and for a port its node/module/port (gen_imports, drift)."""
    kind = p.get("path_type", "port")
    item = {**base, "pod": p.get("pod_id", 1), "path_type": kind, "path": path_key(p),
            "encap": int(str(p["encap"]).replace("vlan-", "")), "mode": p.get("mode", "regular")}
    if kind == "vpc":
        a, b = sorted((int(p["node_id"]), int(p["node_id2"])))
        return {**item, "interface_type": "vpc", "leafs": [str(a), str(b)], "interface": p["policy_group"],
                "node": a, "node2": b, "policy_group": p["policy_group"]}
    if kind == "port_channel":
        return {**item, "interface_type": "port_channel", "leafs": [str(p["node_id"])],
                "interface": p["policy_group"], "node": p["node_id"], "policy_group": p["policy_group"]}
    module = p.get("module", 1)
    return {**item, "interface_type": "switch_port", "leafs": [str(p["node_id"])],
            "interface": f"{module}/{p['port']}", "node": p["node_id"], "module": module, "port": p["port"]}


def bindings(delta, unsupported, base, old_epg, new_epg):
    label = f"{base['tenant']}/{base['ap']}/{base['epg']}"
    od, nd = domain_items(old_epg), domain_items(new_epg)
    for name in sorted(nd):
        d = nd[name]
        if d.get("domain_type") not in ("physical", "vmm"):
            unsupported.append(f"{label}: domain {name} of type {d.get('domain_type')} (only physical and vmm handled)")
            continue
        if od.get(name) != d:
            # vmm: VMware is the only provider main.tf models (aci_vmm_domain under uni/vmmp-VMware).
            kind = ({"domain_type": "vmm", "vm_provider": "vmware"} if d["domain_type"] == "vmm"
                    else {"domain_type": "phys"})
            delta["domain_add"].append({**base, "domain": name, **kind,
                                        "deploy_immediacy": d.get("deployment_immediacy"),
                                        "resolution_immediacy": d.get("resolution_immediacy")})
    for name in sorted(set(od) - set(nd)):
        delta["domain_remove"].append({**base, "domain": name, "domain_type": "phys"})
    osn, nsn = ({s["ip"]: s for s in e.get("subnets") or []} for e in (old_epg, new_epg))
    for ip in sorted(nsn):
        if osn.get(ip) != nsn[ip]:
            _check_keys(unsupported, f"{label}: subnet {ip}", nsn[ip], {"ip", "scope", "description"})
            gw, mask = ip.split("/")
            delta["epg_subnet_add"].append({**base, "gateway": gw, "mask": int(mask),
                                            "scope": nsn[ip].get("scope") or ["private"],
                                            **({"description": nsn[ip]["description"]} if nsn[ip].get("description") else {})})
    for ip in sorted(set(osn) - set(nsn)):
        gw, mask = ip.split("/")
        delta["epg_subnet_remove"].append({**base, "gateway": gw, "mask": int(mask)})
    for key, ctype in (("provided_contracts", "provider"), ("consumed_contracts", "consumer")):
        oc, nc = set(old_epg.get(key) or []), set(new_epg.get(key) or [])
        for c in sorted(nc - oc):
            delta["contract_add"].append({**base, "contract": c, "contract_type": ctype})
        for c in sorted(oc - nc):
            delta["contract_remove"].append({**base, "contract": c, "contract_type": ctype})
    op = {path_key(p): p for p in old_epg.get("static_paths") or []}
    np_ = {path_key(p): p for p in new_epg.get("static_paths") or []}
    for k in sorted(np_):
        p = np_[k]
        if p.get("path_type", "port") not in STATIC_PATH_TYPES:
            unsupported.append(f"{label}: static path type {p.get('path_type')} "
                               f"(only {', '.join(STATIC_PATH_TYPES)} handled)")
            continue
        if op.get(k) != p:
            delta["static_path_add"].append(static_path_item(base, p))
    for k in sorted(set(op) - set(np_)):
        p = op[k]
        if p.get("path_type", "port") in STATIC_PATH_TYPES:
            delta["static_path_remove"].append(static_path_item(base, p))


def compute(old, new):
    delta = {k: [] for k in KINDS}
    unsupported = []
    orest, nrest = access_policies(delta, unsupported, old.get("apic") or {}, new.get("apic") or {})
    if orest != nrest:
        unsupported.append("fabric or access policies changed beyond the access policies this lane handles "
                           "(see the module docstring)")
    ot, nt = by_name(old["apic"].get("tenants")), by_name(new["apic"].get("tenants"))
    if set(ot) != set(nt):
        unsupported.append(f"tenants added or removed: {sorted(set(ot) ^ set(nt))}")
    for tn in sorted(set(ot) & set(nt)):
        o, n = copy.deepcopy(ot[tn]), copy.deepcopy(nt[tn])
        obd, nbd = by_name(o.get("bridge_domains")), by_name(n.get("bridge_domains"))
        if set(obd) != set(nbd):
            unsupported.append(f"{tn}: bridge domains added or removed")
        for bn in sorted(set(obd) & set(nbd)):
            ob, nb = obd[bn], nbd[bn]
            upd = {}
            for key, param in BD_ATTRS.items():
                if ob.get(key) != nb.get(key):
                    if key not in nb:
                        unsupported.append(f"{tn}/{bn}: {key} removed from intent (no reset value known)")
                    else:
                        upd[param] = nb[key]
            if upd:
                delta["bd_update"].append({"tenant": tn, "bd": bn, **upd})
            os_, ns_ = ({s["ip"]: s for s in b.get("subnets") or []} for b in (ob, nb))
            for ip in sorted(set(ns_) - set(os_)):
                gw, mask = ip.split("/")
                delta["bd_subnet_add"].append({"tenant": tn, "bd": bn, "gateway": gw, "mask": int(mask),
                                               "scope": subnet_scope(ns_[ip])})
            for ip in sorted(set(os_) - set(ns_)):
                gw, mask = ip.split("/")
                delta["bd_subnet_remove"].append({"tenant": tn, "bd": bn, "gateway": gw, "mask": int(mask)})
            for ip in sorted(set(os_) & set(ns_)):
                if os_[ip] != ns_[ip]:
                    unsupported.append(f"{tn}/{bn}: subnet {ip} attributes changed")
            for b in (ob, nb):
                for key in [*BD_ATTRS, "subnets"]:
                    b.pop(key, None)
            if ob != nb:
                unsupported.append(f"{tn}/{bn}: other bridge domain attributes changed")
        oap, nap = by_name(o.get("application_profiles")), by_name(n.get("application_profiles"))
        if set(oap) != set(nap):
            unsupported.append(f"{tn}: application profiles added or removed")
        for an in sorted(set(oap) & set(nap)):
            oe, ne = by_name(oap[an].get("endpoint_groups")), by_name(nap[an].get("endpoint_groups"))
            for en in sorted(set(ne) - set(oe)):
                e = ne[en]
                extra = set(e) - EPG_KNOWN_KEYS
                if extra:
                    unsupported.append(f"{tn}/{an}/{en}: new EPG uses unhandled keys {sorted(extra)}")
                item = {"tenant": tn, "ap": an, "epg": en, "bd": e["bridge_domain"]}
                if e.get("description"):
                    item["description"] = e["description"]
                delta["epg_add"].append(item)
                bindings(delta, unsupported, {"tenant": tn, "ap": an, "epg": en}, {}, e)
            for en in sorted(set(oe) - set(ne)):
                delta["epg_remove"].append({"tenant": tn, "ap": an, "epg": en})
            for en in sorted(set(oe) & set(ne)):
                a, b = oe[en], ne[en]
                bindings(delta, unsupported, {"tenant": tn, "ap": an, "epg": en}, a, b)
                strip = lambda e: {k: v for k, v in e.items() if k not in EPG_BINDING_KEYS}  # noqa: E731
                if strip(a) != strip(b):
                    unsupported.append(f"{tn}/{an}/{en}: EPG attributes other than bindings changed")
            for ap in (oap[an], nap[an]):
                ap.pop("endpoint_groups", None)
            if oap[an] != nap[an]:
                unsupported.append(f"{tn}/{an}: application profile attributes changed")
        filters_and_contracts(delta, unsupported, tn, o, n)
        ospf_policies(delta, unsupported, tn, o, n)
        bfd_policies(delta, unsupported, tn, o, n)
        match_rules(delta, unsupported, tn, o, n)
        declared = [d["name"] for d in ((old.get("apic") or {}).get("access_policies") or {}).get("l3_domains") or []]
        l3outs(delta, unsupported, tn, o, n, declared)
        for t in (o, n):
            for section in ("bridge_domains", "application_profiles", "filters", "contracts",
                            "ospf_interface_policies", "bfd_interface_policies", "l3outs", "match_rules"):
                t.pop(section, None)
        changed = sorted(k for k in set(o) | set(n) if o.get(k) != n.get(k))
        if changed:
            unsupported.append(f"{tn}: tenant sections changed that this lane does not handle: {changed}")
    return delta, unsupported


def main(argv):
    if len(argv) != 4:
        print(__doc__)
        return 1
    try:
        old = yaml.safe_load(open(argv[1], encoding="utf-8"))
        new = yaml.safe_load(open(argv[2], encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot read input: {type(exc).__name__}")
        return 1
    delta, unsupported = compute(old, new)
    if unsupported:
        print("REFUSED: this change contains parts the Ansible lane does not handle:")
        for u in unsupported:
            print(f"  - {u}")
        return 3
    with open(argv[3], "w", encoding="utf-8", newline="\n") as fh:
        yaml.safe_dump(delta, fh, sort_keys=False)
    total = sum(len(v) for v in delta.values())
    print(f"Delta: {total} item(s)" + ("" if total else " -- nothing to do"))
    for k in KINDS:
        if delta[k]:
            print(f"  {k}: {len(delta[k])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
