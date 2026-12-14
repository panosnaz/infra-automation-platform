"""Ansible executor: ownership table, YAML split, full declared set, prune and audit decisions."""
import copy
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXEC = ROOT / "platform" / "ansible" / "aci" / "executor"
sys.path.insert(0, str(EXEC))
import desired  # noqa: E402
import ownership  # noqa: E402
import prune  # noqa: E402

LAB = ROOT / "platform" / "netascode" / "aci" / "tenants.yaml"
PLAYBOOK = (EXEC / "apply.yml").read_text(encoding="utf-8")


def _doc():
    return {"apic": {
        "access_policies": {
            "l3_domains": [{"name": "Dom_A"}],
            "access_port_profiles": [{"name": "Leaf1_IntProf", "selectors": [
                {"name": "Hosts", "policy_group": "Host_IPG", "selector_type": "range",
                 "blocks": [{"name": "blk1", "from_card": 1, "to_card": 1, "from_port": 5, "to_port": 6}]}]}],
        },
        "tenants": [{
            "name": "acme",
            "vrfs": [{"name": "V1", "preferred_group": True,
                      "vzany": {"provided_contracts": ["Ct1"], "consumed_contracts": []}}],
            "bridge_domains": [{"name": "BD1", "vrf": "V1", "arp_flooding": True, "l3outs": ["Out1"],
                                "subnets": [{"ip": "10.1.1.1/24", "private": True}]}],
            "application_profiles": [{"name": "AP1", "endpoint_groups": [
                {"name": "EPG1", "bridge_domain": "BD1", "provided_contracts": ["Ct1"],
                 "subnets": [{"ip": "10.1.2.1/24", "scope": ["shared"]}],
                 "domains": [{"name": "Phys1", "domain_type": "physical"},
                             {"name": "VMM1", "domain_type": "vmm"}],
                 "static_paths": [{"pod_id": 1, "node_id": 101, "module": 1, "port": 7, "encap": "vlan-100"}]}]}],
            "filters": [{"name": "F1", "entries": [{"name": "http", "ether_type": "ip", "ip_protocol": "tcp",
                                                    "dest_from_port": "80", "dest_to_port": "80"}]}],
            "contracts": [{"name": "Ct1", "scope": "context",
                           "subjects": [{"name": "S1", "filters": ["F1"], "service_graph": "G1"}]}],
            "l3outs": [{"name": "Out1", "vrf": "V1", "domain": "Dom_B", "protocol": "ospf",
                        "ospf_interfaces": [{"area": "0.0.0.1", "policy": "Pol_inferred",
                                             "interface_key": "NP/IP"}],
                        "node_profiles": [{"name": "NP", "interface_profiles": [{"name": "IP"}]}]}],
            "services": {"devices": []},
        }],
    }}


# ---- ownership and split ----

def test_owner_of_foundation_and_leaf_classes():
    for cls in ("fvTenant", "fvCtx", "fvBD", "infraAccPortGrp", "fvnsVlanInstP", "vnsLDevVip"):
        assert ownership.owner(cls) == ownership.TERRAFORM
    for cls in ("fvAEPg", "fvRsPathAtt", "fvSubnet", "vzBrCP", "l3extOut", "infraHPortS", "fvRsBDToOut"):
        assert ownership.owner(cls) == ownership.ANSIBLE


def test_split_leaves_no_ansible_content_in_the_terraform_part():
    tf, ans = ownership.split(_doc())
    assert ownership.crossing_references(tf) == []
    t = tf["apic"]["tenants"][0]
    assert set(t) == {"name", "vrfs", "bridge_domains", "services"}
    assert t["bridge_domains"] == [{"name": "BD1", "vrf": "V1", "arp_flooding": True}]
    assert t["vrfs"] == [{"name": "V1", "preferred_group": True}]  # vzAny switch stays, its contracts go
    assert tf["apic"]["access_policies"]["access_port_profiles"] == [{"name": "Leaf1_IntProf"}]
    a = ans["apic"]["tenants"][0]
    assert a["bridge_domains"][0] == {"name": "BD1", "l3outs": ["Out1"],
                                      "subnets": [{"ip": "10.1.1.1/24", "private": True}]}
    assert "arp_flooding" not in str(ans)  # no Terraform attribute travels to Ansible


def test_split_declares_the_l3_domains_terraform_used_to_infer():
    tf, _ = ownership.split(_doc())
    assert tf["apic"]["access_policies"]["l3_domains"] == [{"name": "Dom_A"}, {"name": "Dom_B"}]


def test_split_does_not_modify_its_input():
    doc = _doc()
    before = copy.deepcopy(doc)
    ownership.split(doc)
    assert doc == before


def test_crossing_reference_is_reported():
    tf, _ = ownership.split(_doc())
    tf["apic"]["tenants"][0]["bridge_domains"][0]["l3outs"] = ["Out1"]
    assert ownership.crossing_references(tf) == ["acme/BD1: l3outs"]


def test_lab_document_splits_cleanly_and_is_fully_supported():
    nac = yaml.safe_load(LAB.read_text(encoding="utf-8"))
    tf, d, unsupported = desired.build(nac)
    assert unsupported == []
    assert ownership.crossing_references(tf) == []
    assert sum(len(v) for v in d.values()) > 0


# ---- the playbook and the table agree ----

def test_playbook_loops_over_exactly_the_declared_kinds():
    looped = set(re.findall(r'loop: "\{\{ ([a-z0-9_]+)', PLAYBOOK))
    # Two loops over peers derived from bgp_peer_set (the password-reference read and the password task).
    assert looped - {"bgp_peers_with_password", "bgp_peer_before"} == set(desired.KINDS)


def test_playbook_has_no_task_for_a_terraform_class_and_never_deletes():
    modules = set(re.findall(r"cisco\.aci\.(aci_[a-z0-9_]+):", PLAYBOOK))
    terraform_modules = {"aci_tenant", "aci_vrf", "aci_bd", "aci_vlan_pool", "aci_vlan_pool_encap_block",
                         "aci_domain", "aci_domain_to_vlan_pool", "aci_aep", "aci_aep_to_domain",
                         "aci_interface_policy_leaf_policy_group", "aci_interface_policy_leaf_profile",
                         "aci_switch_policy_leaf_profile", "aci_switch_leaf_selector",
                         "aci_interface_policy_cdp", "aci_interface_policy_lldp",
                         "aci_interface_policy_port_channel", "aci_switch_policy_vpc_protection_group"}
    assert modules and not (modules & terraform_modules)
    assert "state: absent" not in PLAYBOOK
    assert 'annotation: "orchestrator:ansible"' in PLAYBOOK


# ---- static-route BFD: set it, and clear it again (found 2026-12-14) ----
# "unspecified" is stored by the APIC as an empty value, so sending it on every run reports a change
# every run. Omitting it always (the old task) meant BFD, once set, could never be switched off:
# Nautobot said no BFD, the APIC kept rtCtrl=bfd, and every run reported "changed 0".

def _playbook_tasks():
    return yaml.safe_load(PLAYBOOK)[0]["tasks"]


def _static_route_tasks():
    tasks = _playbook_tasks()
    names = [t["name"] for t in tasks]
    read = names.index("L3Out static routes, as they are on the APIC now")
    write = names.index("L3Out static routes (add or change)")
    return read, write, tasks[read], tasks[write]


def test_static_routes_are_read_before_they_are_written_and_the_read_runs_in_the_dry_run():
    read, write, r, w = _static_route_tasks()
    assert read < write
    assert r["check_mode"] is False and r["cisco.aci.aci_l3out_static_routes"]["state"] == "query"
    assert r["register"] == "static_route_before"
    # Both loop over the same list, so the write can find its own route's read by index.
    assert r["loop"] == w["loop"] == "{{ static_route_set }}"
    assert w["loop_control"]["index_var"] == "route_idx"


def _bfd_sent(intent_bfd, apic_routes):
    """What the write task sends as `bfd` for one route: 'bfd', 'unspecified' or the omit marker."""
    import jinja2
    _, _, _, w = _static_route_tasks()
    template = w["cisco.aci.aci_l3out_static_routes"]["bfd"]
    return jinja2.Environment().from_string(template).render(
        item={"bfd": intent_bfd}, route_idx=0, omit="__omit__",
        static_route_before={"results": [{"current": apic_routes}]})


def _apic_route(rt_ctrl):
    return [{"ipRouteP": {"attributes": {"ip": "0.0.0.0/0", "rtCtrl": rt_ctrl}, "children": []}}]


def test_static_route_bfd_is_sent_when_the_intent_has_it():
    assert _bfd_sent("bfd", []) == "bfd"
    assert _bfd_sent("bfd", _apic_route("")) == "bfd"


def test_static_route_bfd_is_cleared_when_the_intent_drops_it():
    assert _bfd_sent("unspecified", _apic_route("bfd")) == "unspecified"


def test_static_route_bfd_is_not_sent_when_neither_side_has_it():
    # Sending "unspecified" here would report a change on every run.
    assert _bfd_sent("unspecified", _apic_route("")) == "__omit__"
    assert _bfd_sent("unspecified", []) == "__omit__"  # a route that does not exist yet


# ---- the full declared set ----

def test_full_set_covers_every_ansible_object_of_the_document():
    _, d, unsupported = desired.build(_doc())
    assert unsupported == []
    assert [i["ap"] for i in d["ap_set"]] == ["AP1"]
    assert [i["epg"] for i in d["epg_add"]] == ["EPG1"]
    assert {(i["domain"], i["domain_type"]) for i in d["domain_add"]} == {("Phys1", "phys"), ("VMM1", "vmm")}
    assert d["epg_subnet_add"][0]["scope"] == ["shared"]
    assert d["bd_l3out_add"] == [{"tenant": "acme", "bd": "BD1", "l3out": "Out1"}]
    assert d["vzany_contract_add"] == [{"tenant": "acme", "vrf": "V1", "contract": "Ct1", "contract_type": "provider"}]
    assert d["subject_graph_set"][0]["service_graph"] == "G1"
    assert [p["policy"] for p in d["ospf_policy_set"]] == ["Pol_inferred"]  # no longer inferred by Terraform
    assert len(d["port_selector_set"]) == 1 and d["port_selector_set"][0]["policy_group"] == "Host_IPG"


def test_full_set_is_deterministic():
    assert desired.build(_doc())[1] == desired.build(_doc())[1]


def test_unknown_ansible_content_is_refused_not_skipped():
    doc = _doc()
    doc["apic"]["tenants"][0]["application_profiles"][0]["endpoint_security_groups"] = [{"name": "ESG1"}]
    _, _, unsupported = desired.build(doc)
    assert any("application profile attributes" in u for u in unsupported)
    doc = _doc()
    doc["apic"]["tenants"][0]["vrfs"][0]["vzany"]["match_type"] = "All"
    assert any("vzAny keys" in u for u in desired.build(doc)[2])


def test_every_object_has_one_dn_inside_the_customer_scope():
    doc = _doc()
    _, d, _ = desired.build(doc)
    dns = [dn for dn, _ in desired.objects(d)]
    assert len(dns) == len(set(dns))
    scope = tuple(desired.scope(doc))
    assert scope == ("uni/tn-acme/", "uni/infra/accportprof-Leaf1_IntProf/")
    assert all(dn.startswith(scope) for dn in dns)
    for expected in ("uni/tn-acme/ap-AP1", "uni/tn-acme/BD-BD1/rsBDToOut-Out1",
                     "uni/tn-acme/ap-AP1/epg-EPG1/rsdomAtt-[uni/vmmp-VMware/dom-VMM1]",
                     "uni/tn-acme/ap-AP1/epg-EPG1/subnet-[10.1.2.1/24]",
                     "uni/tn-acme/ctx-V1/any/rsanyToProv-Ct1",
                     "uni/tn-acme/brc-Ct1/subj-S1/rsSubjGraphAtt",
                     "uni/infra/accportprof-Leaf1_IntProf/hports-Hosts-typ-range"):
        assert expected in dns


def _with_bundle_paths():
    doc = _doc()
    doc["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]["static_paths"] += [
        {"path_type": "vpc", "pod_id": 2, "node_id": 202, "node_id2": 201, "policy_group": "FW_vPC",
         "encap": "vlan-229"},
        {"path_type": "port_channel", "pod_id": 1, "node_id": 101, "policy_group": "FW_PC", "encap": "vlan-230",
         "mode": "untagged"},
    ]
    return doc


def test_vpc_and_port_channel_static_paths_are_declared_not_refused():
    # 2026-12-11: the multi-pod A1 NIP's vPC paths stopped every pipeline at owner_split
    # (KeyError 'port'), and once past that would have been refused as "only port handled".
    _, d, unsupported = desired.build(_with_bundle_paths())
    assert unsupported == []
    by_type = {p["interface_type"]: p for p in d["static_path_add"]}
    assert set(by_type) == {"switch_port", "vpc", "port_channel"}
    assert by_type["vpc"].items() >= {"pod": 2, "leafs": ["201", "202"], "interface": "FW_vPC", "encap": 229,
                                   "mode": "regular"}.items()
    assert by_type["port_channel"].items() >= {"pod": 1, "leafs": ["101"], "interface": "FW_PC", "encap": 230,
                                            "mode": "untagged"}.items()
    assert by_type["switch_port"].items() >= {"pod": 1, "leafs": ["101"], "interface": "1/7", "node": 101,
                                           "module": 1, "port": 7}.items()


def test_vpc_and_port_channel_static_paths_have_the_apic_dn():
    _, d, _ = desired.build(_with_bundle_paths())
    dns = [dn for dn, _ in desired.objects(d)]
    epg = "uni/tn-acme/ap-AP1/epg-EPG1"
    for path in ("topology/pod-2/protpaths-201-202/pathep-[FW_vPC]",
                 "topology/pod-1/paths-101/pathep-[FW_PC]",
                 "topology/pod-1/paths-101/pathep-[eth1/7]"):
        assert f"{epg}/rspathAtt-[{path}]" in dns


def test_a_fex_static_path_is_still_refused():
    doc = _doc()
    doc["apic"]["tenants"][0]["application_profiles"][0]["endpoint_groups"][0]["static_paths"].append(
        {"path_type": "fex", "pod_id": 1, "node_id": 101, "fex_id": 150, "module": 1, "port": 1, "encap": "vlan-5"})
    assert any("static path type fex" in u for u in desired.build(doc)[2])


def test_the_static_path_task_takes_its_type_leafs_and_interface_from_the_item():
    task = PLAYBOOK.split("- name: EPG static paths (add)")[1].split("- name:")[0]
    assert 'interface_type: "{{ item.interface_type }}"' in task
    assert 'leafs: "{{ item.leafs }}"' in task
    assert 'interface: "{{ item.interface }}"' in task


def test_system_tenants_are_never_in_scope():
    doc = _doc()
    doc["apic"]["tenants"].append({"name": "common"})
    assert not any("tn-common" in s for s in desired.scope(doc))


# ---- prune and audit ----

SCOPE = ["uni/tn-acme/"]
A, T = "orchestrator:ansible", "orchestrator:terraform"


def _o(cls, dn, annotation=A):
    return {"class": cls, "dn": dn, "annotation": annotation}


def test_prune_takes_stamped_undeclared_objects_only():
    found = [_o("fvAEPg", "uni/tn-acme/ap-AP1/epg-KEEP"),
             _o("fvAEPg", "uni/tn-acme/ap-AP1/epg-GONE"),
             _o("fvAEPg", "uni/tn-acme/ap-AP1/epg-HAND", ""),
             _o("fvAEPg", "uni/tn-acme/ap-AP1/epg-TF", T)]
    plan = prune.decide(["uni/tn-acme/ap-AP1/epg-KEEP"], SCOPE, found)
    assert [o["dn"] for o in plan["prune"]] == ["uni/tn-acme/ap-AP1/epg-GONE"]
    assert [o["dn"] for o in plan["foreign"]] == ["uni/tn-acme/ap-AP1/epg-HAND", "uni/tn-acme/ap-AP1/epg-TF"]
    assert plan["adopt"] == []


def test_a_graph_dropped_from_a_kept_subject_is_pruned_and_nothing_else():
    # The multi-pod model resets drop the graph from Redirect_FW and keep the subject and its filter.
    # The link is declared only while the subject names a graph, so the prune takes it -- and only it.
    doc = _doc()
    del doc["apic"]["tenants"][0]["contracts"][0]["subjects"][0]["service_graph"]
    _, d, _ = desired.build(doc)
    dns = [dn for dn, _ in desired.objects(d)]
    subj = "uni/tn-acme/brc-Ct1/subj-S1"
    assert subj in dns and subj + "/rssubjFiltAtt-F1" in dns and subj + "/rsSubjGraphAtt" not in dns
    found = [_o("vzBrCP", "uni/tn-acme/brc-Ct1"), _o("vzSubj", subj),
             _o("vzRsSubjFiltAtt", subj + "/rssubjFiltAtt-F1"), _o("vzRsSubjGraphAtt", subj + "/rsSubjGraphAtt")]
    plan = prune.decide(dns, desired.scope(doc), found)
    assert [o["dn"] for o in plan["prune"]] == [subj + "/rsSubjGraphAtt"]
    assert plan["foreign"] == []


def test_terraform_s_own_subject_graph_link_counts_as_ansible_s():
    # A local or pre-migration state holding the link as its own resource hands it to Ansible too.
    assert ownership.is_ansible_address('aci_rest_managed.subject_graph["acme/Ct1/S1"]')


def test_prune_lists_only_the_top_of_a_removed_subtree_children_first():
    found = [_o("fvAp", "uni/tn-acme/ap-OLD"),
             _o("fvAEPg", "uni/tn-acme/ap-OLD/epg-E"),
             _o("fvRsPathAtt", "uni/tn-acme/ap-OLD/epg-E/rspathAtt-[x]"),
             _o("fvRsPathAtt", "uni/tn-acme/ap-AP1/epg-KEEP/rspathAtt-[y]"),
             _o("vzBrCP", "uni/tn-acme/brc-OLD")]
    plan = prune.decide(["uni/tn-acme/ap-AP1/epg-KEEP"], SCOPE, found)
    assert [o["dn"] for o in plan["prune"]] == ["uni/tn-acme/ap-AP1/epg-KEEP/rspathAtt-[y]",
                                               "uni/tn-acme/ap-OLD", "uni/tn-acme/brc-OLD"]


def test_declared_object_without_the_stamp_is_adopted_not_foreign():
    plan = prune.decide(["uni/tn-acme/flt-F1"], SCOPE, [_o("vzFilter", "uni/tn-acme/flt-F1", T)])
    assert [o["dn"] for o in plan["adopt"]] == ["uni/tn-acme/flt-F1"]
    assert plan["prune"] == plan["foreign"] == []


def test_prune_never_leaves_the_scope_or_the_prunable_classes():
    found = [_o("fvAEPg", "uni/tn-other/ap-A/epg-E"),      # another customer
             _o("fvBD", "uni/tn-acme/BD-BD9"),             # Terraform's class
             _o("fvRsBd", "uni/tn-acme/ap-AP1/epg-KEEP/rsbd")]  # helper child
    plan = prune.decide(["uni/tn-acme/ap-AP1/epg-KEEP"], SCOPE, found)
    assert plan == {"prune": [], "foreign": [], "adopt": []}


def test_empty_input_never_prunes():
    with pytest.raises(ValueError, match="no declared objects"):
        prune.decide([], SCOPE, [_o("fvAEPg", "uni/tn-acme/ap-AP1/epg-E")])
    with pytest.raises(ValueError, match="empty scope"):
        prune.decide(["uni/tn-acme/flt-F1"], [], [])


def test_declared_object_outside_the_scope_is_refused():
    with pytest.raises(ValueError, match="outside the customer's scope"):
        prune.decide(["uni/tn-other/flt-F1"], SCOPE, [])


def test_prune_refuses_to_take_a_hand_made_object_down_with_its_parent():
    found = [_o("fvAEPg", "uni/tn-acme/ap-AP1/epg-GONE"),
             _o("fvRsPathAtt", "uni/tn-acme/ap-AP1/epg-GONE/rspathAtt-[hand]", "")]
    with pytest.raises(ValueError, match="not made by the platform"):
        prune.decide(["uni/tn-acme/flt-F1"], SCOPE, found)


def test_route_profile_binding_takes_its_external_epg_stamp():
    epg = "uni/tn-acme/out-O/instP-E"
    binding = _o("l3extRsInstPToProfile", f"{epg}/rsinstPToProfile-[RP]-export", "")
    # declared: nothing to adopt, although the module never stamps it
    plan = prune.decide([epg, binding["dn"]], SCOPE, [_o("l3extInstP", epg), binding])
    assert plan == {"prune": [], "foreign": [], "adopt": []}
    # its external EPG is pruned: it goes with it instead of blocking the prune as "hand-made"
    plan = prune.decide(["uni/tn-acme/flt-F1"], SCOPE, [_o("l3extInstP", epg), binding])
    assert [o["dn"] for o in plan["prune"]] == [epg] and plan["foreign"] == []
    # only the binding is removed from intent: pruned on its own
    plan = prune.decide([epg], SCOPE, [_o("l3extInstP", epg), binding])
    assert [o["dn"] for o in plan["prune"]] == [binding["dn"]]
    # after the migration it still carries Terraform's old stamp: same answer
    old = {**binding, "annotation": T}
    assert prune.decide([epg, old["dn"]], SCOPE, [_o("l3extInstP", epg), old])["adopt"] == []
    # under a hand-made external EPG it stays foreign
    plan = prune.decide(["uni/tn-acme/flt-F1"], SCOPE, [_o("l3extInstP", epg, ""), binding])
    assert len(plan["foreign"]) == 2 and plan["prune"] == []


def test_ospf_backbone_area_is_sent_the_way_the_apic_stores_it():
    doc = _doc()
    doc["apic"]["tenants"][0]["l3outs"][0]["ospf_interfaces"][0]["area"] = "0.0.0.0"
    assert desired.build(doc)[1]["l3out_set"][0]["ospf"]["area_id"] == "backbone"
    assert desired.build(_doc())[1]["l3out_set"][0]["ospf"]["area_id"] == "0.0.0.1"


def test_ssh_port_is_sent_the_way_the_apic_stores_it():
    # The APIC stores port 22 as "ssh"; cisco.aci 3.0.0 translates 80, 443 and others but not 22,
    # so "22" would be re-sent as a change on every run (seen in the lab dry run 2026-11-12).
    doc = _doc()
    doc["apic"]["tenants"][0]["filters"][0]["entries"][0].update(dest_from_port="22", dest_to_port=22)
    entry = desired.build(doc)[1]["filter_entry_set"][0]
    assert (entry["dest_from_port"], entry["dest_to_port"]) == ("ssh", "ssh")
    assert desired.build(_doc())[1]["filter_entry_set"][0]["dest_from_port"] == "80"


# ---- migration: which Terraform state addresses move ----

MAIN_TF = (ROOT / "platform" / "terraform" / "aci" / "main.tf").read_text(encoding="utf-8")


def test_every_ansible_resource_named_in_the_table_exists_in_main_tf():
    declared = set(re.findall(r'^resource "([a-z0-9_]+)" "([a-z0-9_]+)"', MAIN_TF, re.M))
    types = {t for t, _ in declared}
    blocks = {f"{t}.{n}" for t, n in declared}
    for entry in ownership.ANSIBLE_TF_RESOURCES:
        assert entry in (blocks if "." in entry else types), entry


def test_foundation_resources_never_migrate():
    for addr in ('aci_tenant.this["sales"]', 'aci_vrf.this["sales/V"]', 'aci_bridge_domain.this["sales/BD"]',
                 'aci_any.this["sales/V"]', 'aci_vlan_pool.this["P"]', 'aci_physical_domain.this["D"]',
                 'aci_l3_domain_profile.this["D"]', 'aci_leaf_interface_profile.this["P"]',
                 'aci_rest_managed.ntp_policy', 'aci_logical_device_context.this["sales/G"]',
                 'aci_bgp_timers.this["sales/T"]', 'aci_neighbor_discovery_interface_policy.this["sales/N"]'):
        assert not ownership.is_ansible_address(addr), addr


def test_leaf_resources_migrate():
    state = ['aci_tenant.this["sales"]', 'aci_subnet.this["sales/BD/10.0.0.1/24"]', 'aci_subnet.epg["sales/AP/E/10.0.1.1/24"]',
             'aci_application_epg.this["sales/AP/E"]', 'aci_l3_outside.this["sales/Out"]',
             'aci_access_port_selector.xml_compatible["P/S"]',
             'aci_rest_managed.l3out_subnet_route_summarization["k"]', 'aci_rest_managed.snmp_policy', ""]
    assert ownership.migration_addresses(state) == state[1:7]


def test_address_lister_prints_nothing_when_nothing_is_left():
    # The plan job's guard tests the output for "not empty". A blank line for an empty result made
    # it stop pipeline 96 although the state was clean (2026-11-12).
    import subprocess
    run = lambda text: subprocess.run([sys.executable, str(EXEC / "ownership.py")], input=text,
                                      capture_output=True, text=True, check=True).stdout
    assert run('aci_tenant.this["sales"]\naci_vrf.this["sales/V1"]\n') == ""
    assert run('aci_tenant.this["sales"]\naci_filter.this["sales/F1"]\n') == 'aci_filter.this["sales/F1"]\n'


# --- an AEP with a VMM domain (2026-11-27) --------------------------------------------------
# Live: every pipeline after the PBR NIP attached vCenter_VMM to HOST_AAEP failed at owner_split
# ("AEP HOST_AAEP: domain vCenter_VMM of type vmm"). AEPs are Terraform's; the executor only diffs
# two documents holding the same fabric part, so an unchanged domain must not be judged at all.

def _nac_with_vmm_on_aep():
    return {"apic": {
        "fabric_policies": {"vlan_pools": [{"name": "dyn", "alloc_mode": "dynamic",
                                            "ranges": [{"from": 100, "to": 199, "role": "external"}]}],
                            "vmm_domains": [{"name": "vCenter_VMM", "vendor": "VMware", "vlan_pool": "dyn"}]},
        "access_policies": {"physical_domains": [{"name": "Sales_PhyDom"}],
                            "aeps": [{"name": "HOST_AAEP", "domains": ["Sales_PhyDom", {"name": "vCenter_VMM", "type": "vmm"}]}]},
        "tenants": [{"name": "sales", "vrfs": [{"name": "v"}]}]}}


def test_a_vmm_domain_on_an_aep_does_not_stop_the_split():
    _, _, unsupported = desired.build(_nac_with_vmm_on_aep())
    assert unsupported == []


def test_adding_a_vmm_domain_to_an_aep_by_delta_is_still_refused():
    """The Day-2 delta path has no task for it: an ADDED vmm domain stays refused there."""
    import yaml_delta
    old = _nac_with_vmm_on_aep()
    old["apic"]["access_policies"]["aeps"][0]["domains"] = ["Sales_PhyDom"]
    _, unsupported = yaml_delta.compute(old, _nac_with_vmm_on_aep())
    assert any("vCenter_VMM of type vmm" in u for u in unsupported)


# ---- BFD interface policies and their binding on an L3Out interface profile (2026-12-14) ----
# Until then the executor refused both: create_bfd_interface_policy and
# bind_l3out_interface_profile_policies(bfd_interface_policy=...) wrote intent that stopped every
# later pipeline of the tenant at the Ansible step.

def _doc_with_bfd(policy=None, ref="BFD_Fast"):
    doc = _doc()
    t = doc["apic"]["tenants"][0]
    t["bfd_interface_policies"] = [policy or {
        "name": "BFD_Fast", "description": "fast", "admin_state": "enabled", "detect_multiplier": 3,
        "min_rx_interval": 100, "min_tx_interval": 150, "echo_admin_state": "disabled", "echo_rx_interval": 200}]
    t["l3outs"][0]["node_profiles"][0]["interface_profiles"][0]["bfd_interface_policy"] = ref
    return doc


def test_a_bfd_policy_and_its_binding_are_declared_not_refused():
    _, d, unsupported = desired.build(_doc_with_bfd())
    assert unsupported == []
    assert d["bfd_policy_set"] == [{
        "tenant": "acme", "policy": "BFD_Fast", "new": True, "description": "fast", "admin_state": "enabled",
        "detection_multiplier": 3, "min_receive_interval": 100, "min_transmit_interval": 150,
        "echo": {"name": "BFD_Fast", "echoAdminSt": "disabled", "echoRxIntvl": "200"}}]
    assert d["bfdif_set"] == [{"tenant": "acme", "l3out": "Out1", "node_profile": "NP", "interface_profile": "IP",
                               "new": True, "policy": "BFD_Fast"}]


def test_a_bfd_policy_without_echo_settings_sends_none():
    _, d, unsupported = desired.build(_doc_with_bfd({"name": "BFD_Fast", "detect_multiplier": 5}))
    assert unsupported == []
    assert d["bfd_policy_set"] == [{"tenant": "acme", "policy": "BFD_Fast", "new": True, "detection_multiplier": 5}]


def test_a_bfd_binding_by_dn_becomes_the_name_the_module_takes():
    for ref in ("BFD_Fast", "uni/tn-acme/bfdIfPol-BFD_Fast"):
        _, d, unsupported = desired.build(_doc_with_bfd(ref=ref))
        assert unsupported == [] and d["bfdif_set"][0]["policy"] == "BFD_Fast", ref
    # common's policy: the APIC resolves a name in the tenant first, then in common.
    _, d, unsupported = desired.build(_doc_with_bfd(ref="uni/tn-common/bfdIfPol-default"))
    assert unsupported == [] and d["bfdif_set"][0]["policy"] == "default"


def test_a_bfd_binding_the_apic_would_resolve_elsewhere_is_refused():
    for ref, why in (("BFD_Missing", "not declared"),
                     ("uni/tn-other/bfdIfPol-X", "another tenant"),
                     # The tenant's own BFD_Fast would win over common's: not what the DN says.
                     ("uni/tn-common/bfdIfPol-BFD_Fast", "same name"),
                     ("uni/tn-acme/ospfIfPol-BFD_Fast", "not a BFD interface policy")):
        _, _, unsupported = desired.build(_doc_with_bfd(ref=ref))
        assert any(why in u for u in unsupported), (ref, unsupported)


def test_bfd_values_cisco_aci_refuses_are_refused_here_by_name():
    # cisco.aci 3.0.0 checks range(1, 50) and range(50, 999): the maxima the APIC and the tool allow fail.
    for key, value in (("detect_multiplier", 50), ("min_rx_interval", 999), ("min_tx_interval", 999)):
        _, _, unsupported = desired.build(_doc_with_bfd({"name": "BFD_Fast", key: value}))
        assert any(key in u and str(value) in u for u in unsupported), (key, unsupported)


def test_unknown_bfd_policy_keys_are_still_refused():
    _, _, unsupported = desired.build(_doc_with_bfd({"name": "BFD_Fast", "authentication_key": "x"}))
    assert any("authentication_key" in u for u in unsupported)


def test_bfd_objects_are_declared_for_the_prune():
    _, d, _ = desired.build(_doc_with_bfd())
    dns = [dn for dn, _ in desired.objects(d)]
    assert "uni/tn-acme/bfdIfPol-BFD_Fast" in dns
    assert "uni/tn-acme/out-Out1/lnodep-NP/lifp-IP/bfdIfP" in dns
    assert {"bfdIfPol", "bfdIfP"} <= set(prune.PRUNABLE)


def _task(name):
    tasks = _playbook_tasks()
    names = [t["name"] for t in tasks]
    return names.index(name), tasks[names.index(name)]


def test_bfd_policies_are_read_before_they_are_written_and_the_read_runs_in_the_dry_run():
    r_i, r = _task("BFD interface policies, as they are on the APIC now")
    w_i, w = _task("BFD interface policies (add or change)")
    e_i, e = _task("BFD interface policy echo settings (change)")
    b_i, _ = _task("L3Out BFD interface profiles (add or change)")
    i_i, _ = _task("L3Out interface profiles (add or change)")
    assert r_i < w_i < e_i < b_i and i_i < b_i  # policy before its binding; the profile before both
    assert r["check_mode"] is False and r["cisco.aci.aci_interface_policy_bfd"]["state"] == "query"
    assert r["register"] == "bfd_policy_before"
    assert r["loop"] == e["loop"] == w["loop"] == "{{ bfd_policy_set }}"
    assert e["loop_control"]["index_var"] == "bfd_idx"


def _echo_sent(echo, apic):
    """Whether the echo task runs for one policy: the APIC lacks the policy or holds other echo values."""
    import jinja2
    _, e = _task("BFD interface policy echo settings (change)")
    item = {"tenant": "acme", "policy": "BFD_Fast", **({"echo": echo} if echo is not None else {})}
    current = [] if apic is None else [{"bfdIfPol": {"attributes": {"name": "BFD_Fast", "adminSt": "enabled", **apic}}}]
    return bool(jinja2.Environment().compile_expression(e["when"])(
        item=item, bfd_idx=0, bfd_policy_before={"results": [{"current": current}]}))


def test_bfd_echo_settings_are_sent_only_where_the_apic_differs():
    echo = {"name": "BFD_Fast", "echoAdminSt": "disabled", "echoRxIntvl": "200"}
    assert _echo_sent(echo, None)                                                   # not there yet
    assert _echo_sent(echo, {"echoAdminSt": "enabled", "echoRxIntvl": "200"})       # changed by hand
    assert not _echo_sent(echo, {"echoAdminSt": "disabled", "echoRxIntvl": "200"})  # as declared
    assert not _echo_sent(None, {"echoAdminSt": "enabled", "echoRxIntvl": "50"})    # no echo intent
