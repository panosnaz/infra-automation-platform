"""One owner per ACI class: the table, and the split of a customer's NetAsCode YAML by owner.

Decision 2026-11-11 (ADR-023, pending): Terraform owns the foundation, Ansible owns the leaves and
the self-contained subtrees. No class has two writers. This file is the only place that assigns a
class; the generator, the executor, the prune and the tests all read it.

Rules behind the table:
1. Ownership flows downwards: a Terraform parent may hold Ansible children, never the reverse.
2. References point to Terraform or stay inside Ansible.
3. A relation held as an attribute of a Terraform resource is Terraform's unless it is left
   undeclared (verified live 2026-11-11 for the BD's L3Out link, 2026-10-15 for vzAny contracts).
4. Ansible owns a class only where cisco.aci covers it (or aci_rest does).
5. One owner for the object's whole life.

EVIDENCE: unit-tested.
"""
from __future__ import annotations

import copy

TERRAFORM = "terraform"
ANSIBLE = "ansible"
STAMP = {TERRAFORM: "orchestrator:terraform", ANSIBLE: "orchestrator:ansible"}

# APIC classes Ansible owns. Everything the platform manages that is not listed is Terraform's.
ANSIBLE_CLASSES = frozenset({
    # tenant leaves
    "fvSubnet",            # BD and EPG subnets (never the BD itself)
    "fvRsBDToOut",         # the BD's link to an L3Out; the L3Out is Ansible's (rule 2)
    "fvAp", "fvAEPg", "fvRsDomAtt", "fvRsPathAtt", "fvRsCons", "fvRsProv", "fvRsBd",
    "fvESg", "fvEPgSelector", "fvEPSelector", "fvTagSelector", "fvRsScope",
    "vzFilter", "vzEntry", "vzBrCP", "vzSubj", "vzRsSubjFiltAtt", "vzRsSubjGraphAtt",
    "vzRsAnyToCons", "vzRsAnyToProv",   # vzAny's contract bindings; vzAny itself stays Terraform
    # the whole L3Out subtree
    "l3extOut", "l3extRsEctx", "l3extRsL3DomAtt", "l3extInstP", "l3extSubnet",
    "l3extLNodeP", "l3extRsNodeL3OutAtt", "l3extLoopBackIfP", "ipRouteP", "ipNexthopP",
    "l3extLIfP", "l3extRsPathL3OutAtt", "l3extMember", "l3extVirtualLIfP",
    "bgpExtP", "bgpPeerP", "bgpAsP", "bgpLocalAsnP", "bgpProtP",
    "ospfExtP", "ospfIfP", "ospfRsIfPol", "eigrpExtP", "eigrpIfP", "bfdIfP",
    "rtctrlProfile", "rtctrlCtxP", "rtctrlRsCtxPToSubjP", "l3extRsInstPToProfile",
    # tenant policies only L3Outs use
    "ospfIfPol", "eigrpIfPol", "bfdIfPol", "pimIfPol", "igmpIfPol", "qosCustomPol",
    "bgpBestPathCtrlPol", "bgpRtSummPol", "rtctrlSubjP", "rtctrlMatchRtDest",
    # access: which ports use a policy group
    "infraHPortS", "infraPortBlk", "infraRsAccBaseGrp",
})

# Tenant sections of the YAML that belong to Ansible as a whole.
ANSIBLE_TENANT_SECTIONS = (
    "application_profiles", "filters", "contracts", "l3outs", "match_rules",
    "ospf_interface_policies", "bfd_interface_policies", "pim_interface_policies",
    "igmp_interface_policies", "custom_qos_policies", "bgp_best_path_policies",
    "bgp_route_summarization_policies",
)
# Keys inside a Terraform object whose content is Ansible's.
ANSIBLE_BD_KEYS = ("subnets", "l3outs")
ANSIBLE_VRF_KEYS = ("vzany",)


def owner(apic_class: str) -> str:
    return ANSIBLE if apic_class in ANSIBLE_CLASSES else TERRAFORM


def split(nac: dict) -> tuple[dict, dict]:
    """Return (terraform_part, ansible_part) of one customer's NetAsCode document.

    The Terraform part is what main.tf reads: the same document with every Ansible section and key
    removed, and with the L3 domains that main.tf used to infer from L3Outs declared explicitly
    (otherwise taking the L3Outs out would make Terraform destroy those domains).

    The Ansible part keeps the full document shape so the executor can resolve names: tenants with
    their VRF and BD names (no Terraform attributes), plus every Ansible section and key.
    """
    tf = copy.deepcopy(nac)
    ans = {"apic": {"tenants": [], "access_policies": {"access_port_profiles": []}}}
    apic = tf.setdefault("apic", {})

    inferred = []
    for t in apic.get("tenants") or []:
        at = {"name": t["name"]}
        for l3 in t.get("l3outs") or []:
            if l3.get("domain") and l3["domain"] not in inferred:
                inferred.append(l3["domain"])
        for section in ANSIBLE_TENANT_SECTIONS:
            if section in t:
                at[section] = t.pop(section)
        at["vrfs"] = []
        for v in t.get("vrfs") or []:
            av = {"name": v["name"]}
            for k in ANSIBLE_VRF_KEYS:
                if k in v:
                    av[k] = v.pop(k)
            at["vrfs"].append(av)
        at["bridge_domains"] = []
        for b in t.get("bridge_domains") or []:
            ab = {"name": b["name"]}
            for k in ANSIBLE_BD_KEYS:
                if k in b:
                    ab[k] = b.pop(k)
            at["bridge_domains"].append(ab)
        ans["apic"]["tenants"].append(at)

    access = apic.get("access_policies") or {}
    for p in access.get("access_port_profiles") or []:
        ap = {"name": p["name"]}
        if "selectors" in p:
            ap["selectors"] = p.pop("selectors")
        ans["apic"]["access_policies"]["access_port_profiles"].append(ap)

    declared = {d["name"] for d in access.get("l3_domains") or []}
    missing = [d for d in inferred if d not in declared]
    if missing:
        apic.setdefault("access_policies", {}).setdefault("l3_domains", [])
        apic["access_policies"]["l3_domains"].extend({"name": d} for d in missing)
    return tf, ans


def crossing_references(tf_part: dict) -> list[str]:
    """Anything left in the Terraform part that names an Ansible object (rule 2). Empty when clean."""
    found = []
    for t in (tf_part.get("apic") or {}).get("tenants") or []:
        for section in ANSIBLE_TENANT_SECTIONS:
            if section in t:
                found.append(f"{t['name']}: section {section}")
        for b in t.get("bridge_domains") or []:
            found += [f"{t['name']}/{b['name']}: {k}" for k in ANSIBLE_BD_KEYS if k in b]
        for v in t.get("vrfs") or []:
            found += [f"{t['name']}/{v['name']}: {k}" for k in ANSIBLE_VRF_KEYS if k in v]
    for p in ((tf_part.get("apic") or {}).get("access_policies") or {}).get("access_port_profiles") or []:
        if "selectors" in p:
            found.append(f"interface profile {p['name']}: selectors")
    return found
