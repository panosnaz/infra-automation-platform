"""Turn a Day-2 delta into Terraform import blocks, so Terraform ADOPTS what Ansible created.

Usage: gen_imports.py DELTA.yaml OUT.tf [EXPECTED_CREATES.txt]

Without this, an object Ansible created is absent from Terraform state, so the next plan lists it
as "will be created" and the reviewer cannot tell it from a really new object (measured
2026-11-07: 13 of 24 "creates" already existed). With an import block the plan says "will be
imported" and shows any attribute where Ansible's result differs from what Terraform would set.

Only *_add items need a block. Updates and removals touch objects Terraform already tracks; the
refresh that every plan performs brings state up to date for those.

Not imported, on purpose: EPG domain bindings and subject-filter bindings. In main.tf they are
attributes (`relation_to_domains` of aci_application_epg, `relation_vz_rs_subj_filt_att` of
aci_contract_subject), not resources of their own, so they arrive with their parent.

Adopted by create instead of import (measured 2026-11-10, provider 2.20.0): aci_match_rule (an
import leaves tenant_dn unset, so the plan REPLACES the rule), its aci_match_route_destination_rule
children, and aci_l3out_ospf_interface_profile (the importer rejects its own DN). For these no
import block is written; their addresses go to EXPECTED_CREATES.txt, and check_sync_plan.py accepts
a "create" for exactly those addresses. Terraform then posts the same object over the existing one.

OUT.tf is for one sync run only: delete it afterwards. An import block whose target later leaves
the configuration is an error.

EVIDENCE: unit-tested only. Whether provider 2.20.0 accepts these ids for each resource type is
what the live trial has to show.
Evaluation prototype on branch eval/day2-ansible; not platform code.
"""
from __future__ import annotations

import json
import sys

import yaml


ADOPT_BY_CREATE = ("aci_match_rule.", "aci_match_route_destination_rule.", "aci_l3out_ospf_interface_profile.")


def blocks(delta: dict) -> list[tuple[str, str]]:
    """(resource address, APIC DN) for every importable object the delta's additions created."""
    return [(a, dn) for a, dn in _all(delta) if not a.startswith(ADOPT_BY_CREATE)]


def expected_creates(delta: dict) -> list[str]:
    """Addresses of new objects whose type cannot be imported safely: adopted by create."""
    return [a for a, _ in _all(delta) if a.startswith(ADOPT_BY_CREATE)]


def _all(delta: dict) -> list[tuple[str, str]]:
    out = []
    for s in delta.get("bd_subnet_add") or []:
        ip = f"{s['gateway']}/{s['mask']}"
        out.append((f'aci_subnet.this["{s["tenant"]}/{s["bd"]}/{ip}"]',
                    f"uni/tn-{s['tenant']}/BD-{s['bd']}/subnet-[{ip}]"))
    for e in delta.get("epg_add") or []:
        out.append((f'aci_application_epg.this["{e["tenant"]}/{e["ap"]}/{e["epg"]}"]',
                    f"uni/tn-{e['tenant']}/ap-{e['ap']}/epg-{e['epg']}"))
    for c in delta.get("contract_add") or []:
        kind, rn = {"provider": ("provided", "rsprov"), "consumer": ("consumed", "rscons")}[c["contract_type"]]
        out.append((f'aci_epg_to_contract.this["{c["tenant"]}/{c["ap"]}/{c["epg"]}/{kind}/{c["contract"]}"]',
                    f"uni/tn-{c['tenant']}/ap-{c['ap']}/epg-{c['epg']}/{rn}-{c['contract']}"))
    for p in delta.get("static_path_add") or []:
        # Keys as main.tf's local.static_path_bindings builds them; the path is the APIC tDn.
        kind = p.get("path_type", "port")
        key = (f"vpc/{p['node']}-{p['node2']}/{p['policy_group']}" if kind == "vpc"
               else f"pc/{p['node']}/{p['policy_group']}" if kind == "port_channel"
               else f"{p['node']}/{p['module']}/{p['port']}")
        path = p.get("path") or f"topology/pod-{p['pod']}/paths-{p['node']}/pathep-[eth{p['module']}/{p['port']}]"
        out.append((f'aci_epg_to_static_path.this["{p["tenant"]}/{p["ap"]}/{p["epg"]}/{key}"]',
                    f"uni/tn-{p['tenant']}/ap-{p['ap']}/epg-{p['epg']}/rspathAtt-[{path}]"))
    # Batch 2: a *_set item is imported only when it is an add ("new").
    def new(kind):
        return [i for i in delta.get(kind) or [] if i.get("new")]

    for f in new("filter_set"):
        out.append((f'aci_filter.this["{f["tenant"]}/{f["filter"]}"]', f"uni/tn-{f['tenant']}/flt-{f['filter']}"))
    for e in new("filter_entry_set"):
        out.append((f'aci_filter_entry.this["{e["tenant"]}/{e["filter"]}/{e["entry"]}"]',
                    f"uni/tn-{e['tenant']}/flt-{e['filter']}/e-{e['entry']}"))
    for c in new("ct_set"):
        out.append((f'aci_contract.this["{c["tenant"]}/{c["contract"]}"]', f"uni/tn-{c['tenant']}/brc-{c['contract']}"))
    for s in new("subject_set"):
        out.append((f'aci_contract_subject.this["{s["tenant"]}/{s["contract"]}/{s["subject"]}"]',
                    f"uni/tn-{s['tenant']}/brc-{s['contract']}/subj-{s['subject']}"))
    for o in new("ospf_policy_set"):
        out.append((f'aci_ospf_interface_policy.this["{o["tenant"]}/{o["policy"]}"]',
                    f"uni/tn-{o['tenant']}/ospfIfPol-{o['policy']}"))
    for b in new("bfd_policy_set"):
        out.append((f'aci_bfd_interface_policy.this["{b["tenant"]}/{b["policy"]}"]',
                    f"uni/tn-{b['tenant']}/bfdIfPol-{b['policy']}"))
    for x in new("extsubnet_set"):
        out.append((f'aci_l3_ext_subnet.this["{x["tenant"]}/{x["l3out"]}/{x["extepg"]}/{x["network"]}"]',
                    f"uni/tn-{x['tenant']}/out-{x['l3out']}/instP-{x['extepg']}/extsubnet-[{x['network']}]"))

    def node_dn(r):
        return (f"uni/tn-{r['tenant']}/out-{r['l3out']}/lnodep-{r['node_profile']}"
                f"/rsnodeL3OutAtt-[topology/pod-{r['pod']}/node-{r['node']}]")

    def node_key(r):
        return f"{r['tenant']}/{r['l3out']}/{r['node_profile']}/{r['node']}"

    for r in new("static_route_set"):
        out.append((f'aci_l3out_static_route.this["{node_key(r)}/{r["prefix"]}"]', f"{node_dn(r)}/rt-[{r['prefix']}]"))
    for h in new("static_nh_set"):
        out.append((f'aci_l3out_static_route_next_hop.this["{node_key(h)}/{h["prefix"]}/{h["nexthop"]}"]',
                    f"{node_dn(h)}/rt-[{h['prefix']}]/nh-[{h['nexthop']}]"))
    for b in new("bgp_peer_set"):
        key = (f"{b['tenant']}/{b['l3out']}/{b['node_profile']}/{b['interface_profile']}"
               f"/{b['node']}/{b['module']}/{b['port']}/{b['peer_ip']}")
        path = f"topology/pod-{b['pod']}/paths-{b['node']}/pathep-[eth{b['module']}/{b['port']}]"
        out.append((f'aci_bgp_peer_connectivity_profile.this["{key}"]',
                    f"uni/tn-{b['tenant']}/out-{b['l3out']}/lnodep-{b['node_profile']}/lifp-{b['interface_profile']}"
                    f"/rspathL3OutAtt-[{path}]/peerP-[{b['peer_ip']}]"))
    # Batch 3: access policies.
    for v in new("vlan_pool_set"):
        out.append((f'aci_vlan_pool.this["{v["pool"]}"]', f"uni/infra/vlanns-[{v['pool']}]-{v['alloc_mode']}"))
    for r in new("vlan_range_set"):
        out.append((f'aci_ranges.this["{r["pool"]}/{r["from"]}"]',
                    f"uni/infra/vlanns-[{r['pool']}]-{r['pool_alloc_mode']}/from-[vlan-{r['from']}]-to-[vlan-{r['to']}]"))
    for d in new("phys_domain_set"):
        out.append((f'aci_physical_domain.this["{d["domain"]}"]', f"uni/phys-{d['domain']}"))
    for a in new("aep_set"):
        out.append((f'aci_attachable_access_entity_profile.this["{a["aep"]}"]', f"uni/infra/attentp-{a['aep']}"))
    for i in new("ipg_set"):
        out.append((f'aci_leaf_access_port_policy_group.this["{i["policy_group"]}"]',
                    f"uni/infra/funcprof/accportgrp-{i['policy_group']}"))
    # Batch 4. External EPG contract bindings are attributes of the external EPG: no import.
    for c in new("cdp_set"):
        out.append((f'aci_cdp_interface_policy.named["{c["name"]}"]', f"uni/infra/cdpIfP-{c['name']}"))
    for l in new("lldp_set"):
        out.append((f'aci_lldp_interface_policy.named["{l["name"]}"]', f"uni/infra/lldpIfP-{l['name']}"))
    for l in new("lacp_set"):
        out.append((f'aci_lacp_policy.this["{l["name"]}"]', f"uni/infra/lacplagp-{l['name']}"))
    for b in new("bundle_set"):
        out.append((f'aci_leaf_access_bundle_policy_group.this["{b["name"]}"]', f"uni/infra/funcprof/accbundle-{b['name']}"))
    for v in new("vpc_domain_set"):
        out.append((f'aci_vpc_explicit_protection_group.this["{v["name"]}"]', f"uni/fabric/protpol/expgep-{v['name']}"))
    for i in new("intprof_set"):
        out.append((f'aci_leaf_interface_profile.xml_compatible["{i["profile"]}"]', f"uni/infra/accportprof-{i['profile']}"))
    for x in new("port_selector_set"):
        out.append((f'aci_access_port_selector.xml_compatible["{x["profile"]}/{x["selector"]}"]',
                    f"uni/infra/accportprof-{x['profile']}/hports-{x['selector']}-typ-range"))
    for x in new("port_block_set"):
        out.append((f'aci_access_port_block.xml_compatible["{x["profile"]}/{x["selector"]}/{x["block"]}"]',
                    f"uni/infra/accportprof-{x['profile']}/hports-{x['selector']}-typ-range/portblk-{x['block']}"))
    for w in new("swprof_set"):
        out.append((f'aci_leaf_profile.xml_compatible["{w["profile"]}"]', f"uni/infra/nprof-{w['profile']}"))
    for x in new("leaf_selector_set"):
        sel = f"uni/infra/nprof-{x['profile']}/leaves-{x['selector']}-typ-range"
        out.append((f'aci_leaf_selector.xml_compatible["{x["profile"]}/{x["selector"]}"]', sel))
        out.append((f'aci_node_block.xml_compatible["{x["profile"]}/{x["selector"]}/{x["block"]}"]', f"{sel}/nodeblk-{x['block']}"))
    # Batch 5: L3Out structure and route control.
    def out_dn(x):
        return f"uni/tn-{x['tenant']}/out-{x['l3out']}"

    def out_key(x):
        return f"{x['tenant']}/{x['l3out']}"

    for m in new("match_rule_set"):
        out.append((f'aci_match_rule.this["{m["tenant"]}/{m["match_rule"]}"]', f"uni/tn-{m['tenant']}/subj-{m['match_rule']}"))
    for m in new("match_prefix_set"):
        out.append((f'aci_match_route_destination_rule.this["{m["tenant"]}/{m["match_rule"]}/{m["ip"]}"]',
                    f"uni/tn-{m['tenant']}/subj-{m['match_rule']}/dest-[{m['ip']}]"))
    for l in new("l3out_set"):
        out.append((f'aci_l3_outside.this["{out_key(l)}"]', out_dn(l)))
        proto = (l.get("l3protocol") or [None])[0]
        if proto == "bgp":
            out.append((f'aci_l3out_bgp_external_policy.this["{out_key(l)}"]', f"{out_dn(l)}/bgpExtP"))
        if proto == "ospf":
            out.append((f'aci_l3out_ospf_external_policy.this["{out_key(l)}"]', f"{out_dn(l)}/ospfExtP"))
    for r in new("rcp_set"):
        out.append((f'aci_route_control_profile.this["{out_key(r)}/{r["profile"]}"]', f"{out_dn(r)}/prof-{r['profile']}"))
    for r in new("rctx_set"):
        out.append((f'aci_route_control_context.this["{out_key(r)}/{r["profile"]}/{r["context"]}"]',
                    f"{out_dn(r)}/prof-{r['profile']}/ctx-{r['context']}"))
    for e in delta.get("extepg_set") or []:
        if e.get("new"):
            out.append((f'aci_external_network_instance_profile.this["{out_key(e)}/{e["extepg"]}"]',
                        f"{out_dn(e)}/instP-{e['extepg']}"))
        for rp in e.get("new_route_profiles") or []:
            out.append((f'aci_relation_from_external_epg_to_route_control_profile.this'
                        f'["{out_key(e)}/{e["extepg"]}/{rp["direction"]}/{rp["name"]}"]',
                        f"{out_dn(e)}/instP-{e['extepg']}/rsinstPToProfile-[{rp['name']}]-{rp['direction']}"))
    for n in new("np_set"):
        out.append((f'aci_logical_node_profile.this["{out_key(n)}/{n["node_profile"]}"]', f"{out_dn(n)}/lnodep-{n['node_profile']}"))
    for n in new("node_set"):
        out.append((f'aci_logical_node_to_fabric_node.this["{out_key(n)}/{n["node_profile"]}/{n["node"]}"]',
                    f"{out_dn(n)}/lnodep-{n['node_profile']}/rsnodeL3OutAtt-[topology/pod-{n['pod']}/node-{n['node']}]"))
    for i in new("ifp_set"):
        out.append((f'aci_logical_interface_profile.this["{out_key(i)}/{i["node_profile"]}/{i["interface_profile"]}"]',
                    f"{out_dn(i)}/lnodep-{i['node_profile']}/lifp-{i['interface_profile']}"))
    for i in new("intf_set"):
        path = f"topology/pod-{i['pod']}/paths-{i['node']}/pathep-[eth{i['module']}/{i['port']}]"
        out.append((f'aci_l3out_path_attachment.this["{out_key(i)}/{i["node_profile"]}/{i["interface_profile"]}'
                    f'/{i["node"]}/{i["module"]}/{i["port"]}"]',
                    f"{out_dn(i)}/lnodep-{i['node_profile']}/lifp-{i['interface_profile']}/rspathL3OutAtt-[{path}]"))
    for o in new("ospfif_set"):
        out.append((f'aci_l3out_ospf_interface_profile.this["{out_key(o)}/{o["node_profile"]}/{o["interface_profile"]}"]',
                    f"{out_dn(o)}/lnodep-{o['node_profile']}/lifp-{o['interface_profile']}/ospfIfP"))
    for b in new("bfdif_set"):
        out.append((f'aci_l3out_bfd_interface_profile.this["{out_key(b)}/{b["node_profile"]}/{b["interface_profile"]}"]',
                    f"{out_dn(b)}/lnodep-{b['node_profile']}/lifp-{b['interface_profile']}/bfdIfP"))
    return out


def render(pairs: list[tuple[str, str]]) -> str:
    lines = ["# Generated by gen_imports.py for one sync run. Delete after the apply.", ""]
    for address, dn in pairs:
        # json.dumps gives a correctly quoted HCL string for the id.
        lines += ["import {", f"  to = {address}", f"  id = {json.dumps(dn)}", "}", ""]
    return "\n".join(lines)


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__)
        return 1
    try:
        delta = yaml.safe_load(open(argv[1], encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot read delta: {type(exc).__name__}")
        return 1
    pairs = blocks(delta)
    with open(argv[2], "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render(pairs))
    print(f"Import blocks: {len(pairs)}")
    if len(argv) == 4:
        expected = expected_creates(delta)
        with open(argv[3], "w", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(a + "\n" for a in expected))
        print(f"Adopt by create: {len(expected)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
