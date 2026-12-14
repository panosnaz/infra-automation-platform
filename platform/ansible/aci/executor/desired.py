"""Build the FULL declared set of Ansible-owned objects for one customer, for apply.yml.

Usage: desired.py NETASCODE.yaml DESIRED.yaml [TERRAFORM_PART.yaml]

Reads the customer's whole NetAsCode document, splits it by owner (ownership.split), and writes
every Ansible-owned object as a list item of the kind apply.yml loops over. With the third
argument it also writes the Terraform part, which is what `terraform plan` must read.

There is no delta and no "last deployed" file: the same input always gives the same full set, and
cisco.aci makes each task a no-op when the APIC already matches.

Fails closed: if the Ansible part holds anything apply.yml has no task for, nothing is written and
the exit code is 3. A part that is silently skipped would be an object nobody owns.

Exit 0: written. Exit 1: bad input. Exit 3: refused (unsupported content listed).
EVIDENCE: unit-tested.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_imports  # noqa: E402
import ownership  # noqa: E402
import yaml_delta  # noqa: E402

# Kinds apply.yml loops over. Every one is always present in DESIRED.yaml, possibly empty.
KINDS = (
    "port_selector_set", "port_block_set",
    "filter_set", "filter_entry_set", "ct_set", "subject_set", "subject_filter_add",
    "subject_graph_set", "vzany_contract_add", "ospf_policy_set", "bfd_policy_set",
    "bd_subnet_add", "ap_set", "epg_add", "domain_add", "epg_subnet_add", "contract_add", "static_path_add",
    "match_rule_set", "match_prefix_set", "l3out_set", "bd_l3out_add", "rcp_set", "rctx_set",
    "extepg_set", "np_set", "node_set", "ifp_set", "intf_set", "ospfif_set", "bfdif_set",
    "extepg_contract_add", "extsubnet_set", "static_route_set", "static_nh_set", "bgp_peer_set",
)


def _prepare(tf_part: dict, ans_part: dict):
    """(base, full, extra, unsupported): two documents yaml_delta.compute can diff so that every
    Ansible object shows as an addition, plus the items compute does not know."""
    extra = {k: [] for k in ("ap_set", "subject_graph_set", "vzany_contract_add", "bd_l3out_add")}
    unsupported = []
    fabric = {k: copy.deepcopy(v) for k, v in (tf_part.get("apic") or {}).items() if k != "tenants"}
    full = {"apic": {**copy.deepcopy(fabric), "tenants": copy.deepcopy(ans_part["apic"]["tenants"])}}
    base = {"apic": {**copy.deepcopy(fabric), "tenants": []}}

    # Interface selectors: the profile is Terraform's, its selectors are Ansible's.
    selectors = {p["name"]: p.get("selectors") or []
                 for p in (ans_part["apic"].get("access_policies") or {}).get("access_port_profiles") or []}
    for p in (full["apic"].get("access_policies") or {}).get("access_port_profiles") or []:
        if selectors.get(p["name"]):
            p["selectors"] = copy.deepcopy(selectors.pop(p["name"]))
    selectors = {k: v for k, v in selectors.items() if v}
    if selectors:
        unsupported.append(f"selectors for interface profiles Terraform does not declare: {sorted(selectors)}")

    for t in full["apic"]["tenants"]:
        tn = t["name"]
        bt = {"name": tn, "vrfs": [], "bridge_domains": [], "application_profiles": []}
        for v in t.get("vrfs") or []:
            vz = v.pop("vzany", None) or {}
            for key, ctype in (("provided_contracts", "provider"), ("consumed_contracts", "consumer")):
                for c in vz.pop(key, None) or []:
                    extra["vzany_contract_add"].append({"tenant": tn, "vrf": v["name"], "contract": c,
                                                        "contract_type": ctype})
            if vz:
                unsupported.append(f"{tn}/{v['name']}: vzAny keys not handled: {sorted(vz)}")
            bt["vrfs"].append({"name": v["name"]})
        for b in t.get("bridge_domains") or []:
            for l3 in b.pop("l3outs", None) or []:
                extra["bd_l3out_add"].append({"tenant": tn, "bd": b["name"], "l3out": l3})
            bt["bridge_domains"].append({"name": b["name"]})
        for ap in t.get("application_profiles") or []:
            item = {"tenant": tn, "ap": ap["name"]}
            if ap.get("description"):
                item["description"] = ap["description"]
            extra["ap_set"].append(item)
            # The base holds the same profile without EPGs, so compute sees every EPG as an addition
            # and still refuses profile content it does not know (endpoint security groups, ...).
            bt["application_profiles"].append({k: copy.deepcopy(v) for k, v in ap.items()
                                               if k in ("name", "description")})
        for c in t.get("contracts") or []:
            for s in c.get("subjects") or []:
                graph = s.pop("service_graph", None)
                if graph:
                    extra["subject_graph_set"].append({"tenant": tn, "contract": c["name"],
                                                       "subject": s["name"], "service_graph": graph})
        # OSPF interface policies an L3Out names but nobody declares: Terraform used to infer them
        # (network type broadcast). They are Ansible's class now, so declare them the same way.
        declared = {p["name"] for p in t.get("ospf_interface_policies") or []}
        for l3 in t.get("l3outs") or []:
            for o in l3.get("ospf_interfaces") or []:
                pol = o.get("policy")
                if pol and pol not in declared:
                    t.setdefault("ospf_interface_policies", []).append({"name": pol, "network_type": "broadcast"})
                    declared.add(pol)
        base["apic"]["tenants"].append(bt)
    return base, full, extra, unsupported


def build(nac: dict):
    """(terraform_part, desired, unsupported). `desired` maps every kind in KINDS to its items."""
    tf_part, ans_part = ownership.split(nac)
    crossing = ownership.crossing_references(tf_part)
    base, full, extra, unsupported = _prepare(tf_part, ans_part)
    unsupported = [f"Terraform part still names an Ansible object: {c}" for c in crossing] + unsupported
    delta, more = yaml_delta.compute(base, full)
    unsupported += more
    delta.update(extra)
    stray = sorted(k for k, v in delta.items() if v and k not in KINDS)
    if stray:
        unsupported.append(f"content of kinds the executor has no task for: {stray}")
    return tf_part, {k: delta.get(k) or [] for k in KINDS}, unsupported


def objects(desired: dict) -> list[tuple[str, str | None]]:
    """(APIC DN, Terraform address or None) for every declared object the prune may judge.

    The address is where the object lives in today's Terraform state (used by the migration to
    take it out of state). None: the object was an attribute of its parent's resource there.
    """
    out = [(dn, addr) for addr, dn in gen_imports._all(desired)]  # noqa: SLF001
    for a in desired["ap_set"]:
        out.append((f"uni/tn-{a['tenant']}/ap-{a['ap']}", f'aci_application_profile.this["{a["tenant"]}/{a["ap"]}"]'))
    for d in desired["domain_add"]:
        dom = f"uni/vmmp-VMware/dom-{d['domain']}" if d["domain_type"] == "vmm" else f"uni/phys-{d['domain']}"
        out.append((f"uni/tn-{d['tenant']}/ap-{d['ap']}/epg-{d['epg']}/rsdomAtt-[{dom}]", None))
    for s in desired["epg_subnet_add"]:
        ip = f"{s['gateway']}/{s['mask']}"
        out.append((f"uni/tn-{s['tenant']}/ap-{s['ap']}/epg-{s['epg']}/subnet-[{ip}]",
                    f'aci_subnet.epg["{s["tenant"]}/{s["ap"]}/{s["epg"]}/{ip}"]'))
    for s in desired["subject_filter_add"]:
        out.append((f"uni/tn-{s['tenant']}/brc-{s['contract']}/subj-{s['subject']}/rssubjFiltAtt-{s['filter']}", None))
    for s in desired["subject_graph_set"]:
        out.append((f"uni/tn-{s['tenant']}/brc-{s['contract']}/subj-{s['subject']}/rsSubjGraphAtt", None))
    for v in desired["vzany_contract_add"]:
        rn = {"provider": "rsanyToProv", "consumer": "rsanyToCons"}[v["contract_type"]]
        out.append((f"uni/tn-{v['tenant']}/ctx-{v['vrf']}/any/{rn}-{v['contract']}", None))
    for b in desired["bd_l3out_add"]:
        out.append((f"uni/tn-{b['tenant']}/BD-{b['bd']}/rsBDToOut-{b['l3out']}", None))
    for c in desired["extepg_contract_add"]:
        rn = {"provider": "rsprov", "consumer": "rscons"}[c["contract_type"]]
        out.append((f"uni/tn-{c['tenant']}/out-{c['l3out']}/instP-{c['extepg']}/{rn}-{c['contract']}", None))
    return out


def scope(nac: dict) -> list[str]:
    """DN prefixes this customer's Ansible objects may live under. The prune never leaves them."""
    apic = nac.get("apic") or {}
    out = [f"uni/tn-{t['name']}/" for t in apic.get("tenants") or [] if t["name"] not in ("common", "infra", "mgmt")]
    out += [f"uni/infra/accportprof-{p['name']}/"
            for p in (apic.get("access_policies") or {}).get("access_port_profiles") or []]
    return out


def main(argv):
    if len(argv) not in (3, 4):
        print(__doc__)
        return 1
    try:
        nac = yaml.safe_load(open(argv[1], encoding="utf-8"))
        assert isinstance(nac["apic"]["tenants"], list)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot read input: {type(exc).__name__}")
        return 1
    tf_part, desired, unsupported = build(nac)
    if unsupported:
        print("REFUSED: the Ansible part contains content the executor cannot apply:")
        for u in unsupported:
            print(f"  - {u}")
        return 3
    doc = {**desired, "executor_scope": scope(nac),
           "executor_objects": [dn for dn, _ in objects(desired)]}
    with open(argv[2], "w", encoding="utf-8", newline="\n") as fh:
        yaml.safe_dump(doc, fh, sort_keys=False)
    if len(argv) == 4:
        with open(argv[3], "w", encoding="utf-8", newline="\n") as fh:
            yaml.safe_dump(tf_part, fh, sort_keys=False)
    total = sum(len(v) for v in desired.values())
    print(f"Declared for Ansible: {total} item(s), {len(doc['executor_objects'])} object(s)")
    for k in KINDS:
        if desired[k]:
            print(f"  {k}: {len(desired[k])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
