"""nip_demo.py: the NIP check and the demo reset's comparison, without any platform.

The check must say Present / Missing / Different exactly as the change set's header defines
(a list contains the items listed, [] means empty, same_value spellings are equal), and the reset
must find a step already at the starting point (`absent`, `expect`) so it writes nothing twice.
The real change sets are evaluated against fixed tool replies, positive and negative.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))

import nip_demo  # noqa: E402

VRF_CS = yaml.safe_load((ROOT / "docs" / "Configure-VRF-Route-Leaking-NIP.changeset.yaml").read_text(encoding="utf-8"))
VRF_RESET = yaml.safe_load((ROOT / "docs" / "Configure-VRF-Route-Leaking-NIP.demo-reset.yaml").read_text(encoding="utf-8"))


def test_walk_follows_keys_and_list_selectors():
    doc = {"a": {"items": [{"name": "x", "v": 1}, {"name": "y", "v": 2}]}}
    assert nip_demo.walk(doc, "a.items[name=y]") == {"name": "y", "v": 2}
    assert nip_demo.walk(doc, "a.items[name=z]") is None
    assert nip_demo.walk(doc, "a.missing") is None
    assert nip_demo.walk(doc, "") is doc


def test_matches_subset_contains_and_empty_list():
    assert nip_demo.matches({"a": 1}, {"a": 1, "b": 2})
    assert not nip_demo.matches({"a": 1}, {"a": 2})
    assert nip_demo.matches([{"n": 1}], [{"n": 2}, {"n": 1, "m": 0}])
    assert not nip_demo.matches([{"n": 3}], [{"n": 1}])
    assert nip_demo.matches([], [])
    assert not nip_demo.matches([], [{"n": 1}])


def test_same_value_spellings_are_equal_only_when_declared():
    same = nip_demo.same_value_map({"same_value": [["regular", "trunk"]]})
    assert nip_demo.matches({"mode": "regular"}, {"mode": "trunk"}, same)
    assert not nip_demo.matches({"mode": "regular"}, {"mode": "trunk"})
    assert not nip_demo.matches({"mode": "regular"}, {"mode": "native"}, same)


def _full_sales() -> dict:
    """A tenant reply in which every step of the VRF NIP is in place (built from the change set)."""
    epg = lambda name, bd, vid, static, contracts, extra=None: {  # noqa: E731
        "name": name, "bridge_domain": bd, "vid": vid,
        "description": {"Web_EPG": "Presales web consumer EPG", "SharedServices_EPG": "Shared services provider EPG"}[name],
        "domains": {"domains": [{"name": "Sales_PhyDom", "domain_type": "physical",
                                 "resolution_immediacy": "immediate", "deployment_immediacy": "immediate"}]},
        "static_paths": [static], "contracts": contracts, **(extra or {})}
    return {
        "tenant": "sales",
        "vrfs": [{"name": "Presales_VRF", "description": "Presales consumer VRF"},
                 {"name": "SharedServices_VRF", "description": "Shared services VRF for route leaking scenario"}],
        "bridge_domains": [
            {"name": "Presales_BD", "vrfs": ["Presales_VRF"], "subnets": [{"gateway_ip": "10.0.1.254/24", "scope": "shared"}]},
            {"name": "SharedServices_BD", "vrfs": ["SharedServices_VRF"], "subnets": []}],
        "application_profiles": [{"name": "eCommerce_AP", "epgs": [
            epg("Web_EPG", "Presales_BD", 11, {"node_id": 101, "pod_id": 1, "module": 1, "port": 5, "encap": "vlan-11", "mode": "regular"},
                {"consumed": ["WebServices_Ct"], "provided": []}),
            epg("SharedServices_EPG", "SharedServices_BD", 13,
                {"node_id": 102, "pod_id": 1, "module": 1, "port": 5, "encap": "vlan-13", "mode": "regular"},
                {"consumed": [], "provided": ["WebServices_Ct"]},
                {"subnets": {"subnets": [{"ip": "10.0.4.254/24", "scope": ["shared"]}]}})]}],
        "json_intent": {"aci_contracts": {
            "filters": [
                {"name": "WebServices_Filter", "entries": [{"name": "default", "ether_type": "ip", "ip_protocol": "unspecified"}]},
                {"name": "Web_Ports_Filter", "entries": [
                    {"name": "https", "ether_type": "ip", "ip_protocol": "tcp", "dest_from_port": "443", "dest_to_port": "443",
                     "tcp_rules": ["est"], "stateful": True, "apply_to_fragments": False},
                    {"name": "icmp-echo", "ether_type": "ip", "ip_protocol": "icmp", "icmpv4_type": "echo",
                     "stateful": False, "apply_to_fragments": False}]}],
            "contracts": [{"name": "WebServices_Ct", "scope": "tenant", "subjects": [
                {"name": "WebServices_Ct-subj", "filters": ["WebServices_Filter"]},
                {"name": "Web_Ports_Subj", "filters": ["Web_Ports_Filter"], "priority": "level1",
                 "apply_both_directions": True, "reverse_filter_ports": True}]}]}},
    }


def _fabric() -> dict:
    fabric = {"fabric_nodes": [{"name": "leaf-a", "node_id": 101, "pod_id": 1, "role": "leaf", "serial": "TEP-1-101"},
                               {"name": "leaf-b", "node_id": 102, "pod_id": 1, "role": "leaf", "serial": "TEP-1-102"}],
              "fabric_policies": {}}
    for s in VRF_CS["steps"]:   # every fabric step's own expected values
        c = s.get("check") or {}
        if c.get("source") == "fabric" and c["path"].startswith("fabric_policies."):
            _put(fabric, c["path"], copy.deepcopy(c["expect"]))
    return fabric


def _put(doc, path, value):
    parts = nip_demo._PART.findall(path)
    for i, part in enumerate(parts):
        key, fk, fv = nip_demo._ITEM.match(part).groups()
        last = i == len(parts) - 1
        if not fk:
            doc = doc.setdefault(key, value if last else {})
            continue
        items = doc.setdefault(key, [])
        item = next((x for x in items if str(x.get(fk)) == fv), None)
        if item is None:
            item = {fk: fv}
            items.append(item)
        if last:
            item.update(value)
        doc = item


def test_the_vrf_nip_is_all_present_when_everything_is_there():
    report = nip_demo.evaluate(VRF_CS, {"fabric": _fabric(), "tenant": _full_sales()})
    assert report["totals"] == {"Present": 27, "Not checkable": 1}
    assert {c["id"]: c["state"] for c in report["changes"]} == {"C1": "already applied", "C2": "already applied"}


def test_the_reset_state_gives_the_demo_check_the_reset_file_expects():
    tenant = _full_sales()
    tenant["vrfs"] = [v for v in tenant["vrfs"] if v["name"] != "SharedServices_VRF"]
    tenant["bridge_domains"] = [b for b in tenant["bridge_domains"] if b["name"] != "SharedServices_BD"]
    tenant["bridge_domains"][0]["subnets"][0]["scope"] = "private"
    ap = tenant["application_profiles"][0]
    ap["epgs"] = [e for e in ap["epgs"] if e["name"] != "SharedServices_EPG"]
    tenant["json_intent"]["aci_contracts"]["contracts"][0]["scope"] = "context"
    sources = {"fabric": _fabric(), "tenant": tenant}

    report = nip_demo.evaluate(VRF_CS, sources)
    assert nip_demo.expected_ok(report, VRF_RESET["expected_check"]) == []
    # and every reset step sees itself as done, so a second reset writes nothing
    for step in VRF_RESET["steps"]:
        assert nip_demo.holds(step["done_when"], sources, {}), step["what"]


def test_a_changed_value_is_different_and_not_the_demo_start():
    tenant = _full_sales()
    tenant["application_profiles"][0]["epgs"][0]["static_paths"][0]["encap"] = "vlan-99"
    report = nip_demo.evaluate(VRF_CS, {"fabric": _fabric(), "tenant": tenant})
    diff = [s for s in report["steps"] if s["result"] == "Different"]
    assert [s["step"] for s in diff] == ["21"] and "vlan-99" in diff[0]["why"][0]
    assert nip_demo.expected_ok(report, VRF_RESET["expected_check"])   # not the starting point


def test_after_the_demo_every_reset_step_still_has_work_to_do():
    sources = {"fabric": _fabric(), "tenant": _full_sales()}
    for step in VRF_RESET["steps"]:
        assert not nip_demo.holds(step["done_when"], sources, {}), step["what"]


# ---- an approved removal (format 1, 2026-11-26): a C item with `removes: true` -------------
REMOVAL_CS = {
    "steps": [],
    "change_existing": [{
        "id": "C1", "step": 15, "removes": True,
        "question": "Remove the subnet 10.0.19.254/24 from Backup_BD?",
        "check": {"source": "tenant", "path": "bridge_domains[name=Backup_BD].subnets[gateway_ip=10.0.19.254/24]",
                  "from": {"scope": "public"}, "absent": True},
        "write": [{"remove_bridge_domain_subnet": {"tenant": "sales", "bridge_domain": "Backup_BD",
                                                   "gateway_ip": "10.0.19.254/24"}}]}],
}


def _backup_bd(*subnets) -> dict:
    return {"tenant": {"bridge_domains": [{"name": "Backup_BD", "subnets": [
        {"gateway_ip": ip, "scope": scope} for ip, scope in subnets]}]}, "fabric": {}}


def test_a_removal_is_still_to_apply_while_the_object_is_there():
    report = nip_demo.evaluate(REMOVAL_CS, _backup_bd(("10.0.9.254/24", "private"), ("10.0.19.254/24", "public")))
    assert report["changes"] == [{"id": "C1", "step": "15", "state": "still to apply"}]


def test_a_removal_is_applied_once_the_object_is_gone():
    report = nip_demo.evaluate(REMOVAL_CS, _backup_bd(("10.0.9.254/24", "private")))
    assert report["changes"][0]["state"] == "already applied"


def test_a_removal_target_with_another_value_is_not_asked():
    """The question names a value; if the object now holds another one, it is not the object asked about."""
    report = nip_demo.evaluate(REMOVAL_CS, _backup_bd(("10.0.19.254/24", "private")))
    assert report["changes"][0]["state"] == "object missing or another value"


# ---- the subnet clash check (2026-11-26) ---------------------------------------------------
PBR_CS = yaml.safe_load((ROOT / "docs" / "Configure-PBR-NIP-FW_Virtual.changeset.yaml").read_text(encoding="utf-8"))


def _tenant_with_shared_services() -> dict:
    """The tenant as the VRF leaking NIP leaves it: SharedServices_EPG owns 10.0.4.254/24."""
    return {"tenant": {
        "bridge_domains": [{"name": "Backup_BD", "subnets": [{"gateway_ip": "10.0.9.254/24"}]},
                           {"name": "Presales_BD", "subnets": [{"gateway_ip": "10.0.1.254/24"}]}],
        "application_profiles": [{"name": "eCommerce_AP", "epgs": [
            {"name": "SharedServices_EPG", "subnets": {"subnets": [{"ip": "10.0.4.254/24", "scope": ["shared"]}]}}]}]},
        "fabric": {}}


def test_the_guides_backup_subnet_would_clash_with_shared_services():
    cs = copy.deepcopy(PBR_CS)
    step15 = next(s for s in cs["steps"] if s["step"] == 15)
    step15["write"][0]["create_bridge_domain"]["gateway_ip"] = "10.0.4.254/24"   # the guide's value
    found = nip_demo.subnet_clashes(cs, _tenant_with_shared_services())
    assert found and "10.0.4.254/24" in found[0] and "SharedServices_EPG" in found[0]


def test_the_pbr_nip_as_written_has_no_subnet_clash():
    assert nip_demo.subnet_clashes(PBR_CS, _tenant_with_shared_services()) == []


def test_a_subnet_already_on_its_own_object_is_not_a_clash():
    """Re-checking a NIP after it was implemented must not report the NIP against itself."""
    src = _tenant_with_shared_services()
    src["tenant"]["bridge_domains"].append({"name": "DB_BD", "subnets": [{"gateway_ip": "10.0.2.254/24"}]})
    assert nip_demo.subnet_clashes(PBR_CS, src) == []


# ---- verify: the APIC read-back against the change set's verify_on_apic rows (2026-12-03) --------

def _readback(**node):
    return [
        {"dn": "uni/tn-sales/AbsGraph-FW_SGT", "found": True, "class": "vnsAbsGraph",
         "attributes": {"uiTemplateType": "ONE_NODE_FW_ROUTED"}, "children": []},
        {"dn": "uni/tn-sales/AbsGraph-FW_SGT/AbsNode-N1", "found": True, "class": "vnsAbsNode",
         "attributes": {"funcTemplateType": "FW_ROUTED", "routingMode": "Redirect", **node}, "children": []},
    ]


_ROW = {"row": "FW_SGT routed", "contains": "AbsGraph-FW_SGT",
        "expect": [{"object": "AbsNode-N1", "values": {"funcTemplateType": "FW_ROUTED", "routingMode": "Redirect"}}]}


def test_verify_passes_when_the_values_are_the_nips():
    assert nip_demo.verify_row(_ROW, _readback()) == []


def test_verify_finds_a_wrong_value_on_an_object_that_exists():
    """The case that went unnoticed: N1 existed, without faults, with funcTemplateType OTHER."""
    assert nip_demo.verify_row(_ROW, _readback(funcTemplateType="OTHER")) == [
        'AbsNode-N1: funcTemplateType NIP "FW_ROUTED" / APIC "OTHER"']


def test_verify_finds_a_missing_object_and_a_faulty_one():
    assert nip_demo.verify_row(_ROW, []) == ["no object with AbsGraph-FW_SGT in the read-back"]
    gone = _readback()
    gone[1]["found"] = False
    assert nip_demo.verify_row(_ROW, gone) == ["AbsNode-N1: not on the APIC"]
    assert nip_demo.verify_row(_ROW, _readback()[:1]) == ["AbsNode-N1: not in the read-back"]
    faulty = _readback()
    faulty[0]["faults"] = [{"code": "F1690", "severity": "minor"}]
    assert nip_demo.verify_row(_ROW, faulty) == ["uni/tn-sales/AbsGraph-FW_SGT: fault F1690"]
    assert nip_demo.verify_row({"row": "r", "contains": "AbsGraph-FW_SGT"}, _readback(funcTemplateType="OTHER")) == []


def test_verify_ignores_a_fault_the_apic_has_already_cleared():
    # Pipeline 482 (2026-12-12): F0757 "configuration is invalid" was raised while the graph was being
    # built and cleared once its device was complete; the APIC keeps it as cleared / retaining for a
    # while. The graph was valid (configIssues empty, its instance applied), yet the row read WRONG.
    cleared = _readback()
    cleared[0]["faults"] = [{"code": "F0757", "severity": "cleared", "lc": "retaining",
                             "descr": "Service graph template FW_SGT for tenant sales configuration is invalid."}]
    assert nip_demo.verify_row(_ROW, cleared) == []
    cleared[0]["faults"].append({"code": "F1690", "severity": "minor", "lc": "raised"})
    assert nip_demo.verify_row(_ROW, cleared) == ["uni/tn-sales/AbsGraph-FW_SGT: fault F1690"]
