"""Approved adoption, detection side (ADR-023): the report of hand-made APIC changes."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "ansible" / "aci" / "executor"))
import drift  # noqa: E402

EPG = "uni/tn-acme/ap-AP1/epg-EPG1"
SUBNET = "uni/tn-acme/BD-BD1/subnet-[10.1.1.1/24]"
EPG_ITEM = {"tenant": "acme", "ap": "AP1", "epg": "EPG1", "bd": "BD1", "description": "web tier"}

# Audit records as the lab APIC returns them (format read live 2026-11-12), newest first.
STAMPED = {"ind": "modification", "user": "admin", "created": "2026-11-12T12:20:40",
           "descr": "AEPg EPG1 modified From IP:172.30.46.122",
           "changeSet": "annotation (Old: orchestrator:terraform, New: orchestrator:ansible)"}
CREATED = {"ind": "creation", "user": "admin", "created": "2026-11-06T15:38:47",
           "descr": "AEPg EPG1 created From IP:172.30.46.122",
           "changeSet": "annotation:orchestrator:terraform, descr:web tier, name:EPG1, prefGrMemb:exclude"}
BY_HAND = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00",
           "descr": "AEPg EPG1 modified From IP:10.20.30.40",
           "changeSet": "descr (Old: web tier, New: edited in the GUI)"}
DELETED = {"ind": "deletion", "user": "jdoe", "created": "2026-11-12T14:05:00",
           "descr": "Subnet 10.1.1.1/24 deleted From IP:10.20.30.40", "changeSet": ""}


def _line(status, result, label="x"):
    return f"{status}: [localhost] => (item={label}) => {json.dumps(result)}"


def _epg_changed(sent_attrs=None, apic_descr="edited in the GUI"):
    return _line("changed", {
        "changed": True, "item": EPG_ITEM,
        "previous": [{"fvAEPg": {"attributes": {"dn": EPG, "descr": apic_descr, "prefGrMemb": "exclude",
                                               "annotation": "orchestrator:ansible"}}}],
        "sent": {"fvAEPg": {"attributes": sent_attrs or {"descr": "web tier"}}},
    })


def _history(by_dn):
    return lambda dn: by_dn.get(dn, [])


def _report(**kw):
    args = dict(declared=[EPG, SUBNET], on_apic={EPG, SUBNET}, foreign=[], check_lines=[],
                history=_history({EPG: [BY_HAND, STAMPED, CREATED], SUBNET: [DELETED, CREATED]}))
    args.update(kw)
    return drift.build_report(**args)


# ---- reading the dry run ----

def test_a_changed_setting_is_read_with_both_values():
    (c,) = drift.changed_from_check(["TASK [EPGs]", _epg_changed()])
    assert (c["kind"], c["class"], c["dn"]) == ("changed", "fvAEPg", EPG)
    assert c["attributes"] == {"descr": {"apic": "edited in the GUI", "nautobot": "web tier"}}


def test_a_label_only_write_is_not_a_difference():
    line = _line("changed", {"changed": True, "item": EPG_ITEM,
                             "previous": [{"fvAEPg": {"attributes": {"dn": EPG}}}],
                             "sent": {"fvAEPg": {"attributes": {"annotation": "orchestrator:ansible"}}}})
    assert drift.changed_from_check([line]) == []


def test_unchanged_and_missing_objects_are_not_listed_as_changed():
    ok = _line("ok", {"changed": False, "item": EPG_ITEM, "previous": [{"fvAEPg": {"attributes": {"dn": EPG}}}],
                      "sent": {}})
    missing = _line("changed", {"changed": True, "item": EPG_ITEM, "previous": [],
                                "sent": {"fvAEPg": {"attributes": {"name": "EPG1", "descr": "web tier"}}}})
    assert drift.changed_from_check([ok, missing, "PLAY RECAP ****", "not json => {oops"]) == []


def test_a_child_that_would_be_written_is_reported_by_class():
    line = _line("changed", {"changed": True, "item": EPG_ITEM,
                             "previous": [{"fvAEPg": {"attributes": {"dn": EPG}}}],
                             "sent": {"fvAEPg": {"attributes": {}, "children": [
                                 {"fvRsBd": {"attributes": {"tnFvBDName": "BD1"}}}]}}})
    (c,) = drift.changed_from_check([line])
    assert c["children"] == ["fvRsBd"] and c["attributes"] == {}


# ---- which side changed: the APIC audit log decides ----

def test_audit_record_values_are_parsed_even_with_commas_and_brackets():
    cs = "annotation (Old: a, New: b), descr (Old: web, tier (v1), New: x), prio (Old: , New: level1)"
    assert drift._was_changed_from(cs, "descr") == "web, tier (v1)"
    assert drift._was_changed_from(cs, "prio") == ""
    assert drift._was_changed_from(cs, "name") is None
    assert drift._was_changed_from(CREATED["changeSet"], "descr") is None  # creation is not a change


def test_a_setting_changed_away_from_nautobots_value_is_hand_made():
    (e,) = _report(check_lines=[_epg_changed()])["changes"]
    assert e["changed_side"] == "apic" and e["adoptable"]
    assert e["proposal"] == {"tool": "update_epg", "arguments": {
        "tenant": "acme", "application_profile": "AP1", "name": "EPG1", "description": "edited in the GUI"}}
    assert e["last_apic_change"] == {"user": "jdoe", "time": "2026-11-12T14:02:00", "action": "modification",
                                     "detail": "AEPg EPG1 modified From IP:10.20.30.40"}


def test_a_value_nautobot_never_had_on_the_apic_is_a_pending_run_not_a_gui_change():
    # Nautobot now says "web tier v2"; the APIC still holds what it was created with.
    line = _epg_changed(sent_attrs={"descr": "web tier v2"}, apic_descr="web tier")
    (e,) = _report(check_lines=[line], history=_history({EPG: [STAMPED, CREATED]}))["changes"]
    assert e["changed_side"] == "nautobot" and not e["adoptable"] and e["proposal"] is None
    assert "last_apic_change" not in e


def test_a_hand_change_from_some_other_value_is_not_offered():
    # The GUI edit started from "old text", not from Nautobot's current "web tier": both sides moved.
    other = {**BY_HAND, "changeSet": "descr (Old: old text, New: edited in the GUI)"}
    (e,) = _report(check_lines=[_epg_changed()], history=_history({EPG: [other, CREATED]}))["changes"]
    assert e["changed_side"] == "unknown" and not e["adoptable"]


def test_without_the_audit_log_nothing_is_offered():
    r = _report(check_lines=[_epg_changed()], on_apic={EPG}, history=lambda dn: None)
    assert [e["changed_side"] for e in r["changes"]] == ["unknown", "unknown"]
    assert r["summary"] == {"total": 2, "hand_made": 0, "adoptable": 0}


def test_a_new_object_in_nautobot_is_not_reported_as_deleted_by_hand():
    (e,) = _report(on_apic={EPG}, history=_history({}))["changes"]
    assert (e["kind"], e["changed_side"], e["adoptable"]) == ("deleted", "nautobot", False)


def test_an_object_deleted_by_hand_proposes_its_removal_from_nautobot():
    (e,) = _report(on_apic={EPG})["changes"]
    assert (e["kind"], e["changed_side"]) == ("deleted", "apic")
    assert e["proposal"] == {"tool": "remove_bridge_domain_subnet", "arguments": {
        "tenant": "acme", "bridge_domain": "BD1", "gateway_ip": "10.1.1.1/24"}}
    assert e["last_apic_change"]["user"] == "jdoe"


def test_only_the_top_of_a_deleted_subtree_is_listed():
    binding = EPG + "/rscons-Ct1"
    r = _report(declared=[EPG, binding, SUBNET], on_apic={SUBNET},
                history=_history({EPG: [{**DELETED, "descr": "AEPg EPG1 deleted"}]}))
    assert [e["dn"] for e in r["changes"]] == [EPG]
    assert r["changes"][0]["proposal"]["tool"] == "delete_tenant_object"


# ---- proposals ----

def _added(cls, dn, **apic):
    foreign = [{"class": cls, "dn": dn, "annotation": ""}]
    (e,) = _report(foreign=foreign, apic_attrs=lambda _dn: apic)["changes"]
    return e


def test_added_bd_subnet_proposes_add_with_its_scope():
    e = _added("fvSubnet", "uni/tn-acme/BD-BD1/subnet-[10.9.9.1/24]", scope="shared,public", descr="lab")
    assert e["changed_side"] == "apic"
    assert e["proposal"] == {"tool": "add_bridge_domain_subnet", "arguments": {
        "tenant": "acme", "bridge_domain": "BD1", "gateway_ip": "10.9.9.1/24",
        "subnet_scope": "public,shared", "description": "lab"}}


def test_added_contract_and_domain_bindings():
    e = _added("fvRsProv", EPG + "/rsprov-Ct9")
    assert e["proposal"] == {"tool": "bind_epg_contract", "arguments": {
        "tenant": "acme", "application_profile": "AP1", "epg": "EPG1", "contract": "Ct9", "relation": "provided"}}
    e = _added("fvRsDomAtt", EPG + "/rsdomAtt-[uni/vmmp-VMware/dom-VC1]", resImedcy="immediate", instrImedcy="lazy")
    assert e["proposal"]["tool"] == "bind_epg_domain"
    assert e["proposal"]["arguments"] == {
        "tenant": "acme", "application_profile": "AP1", "epg": "EPG1", "domain": "VC1", "domain_type": "vmm",
        "resolution_immediacy": "immediate", "deployment_immediacy": "lazy"}
    assert _added("fvRsDomAtt", EPG + "/rsdomAtt-[uni/phys-P1]")["proposal"]["arguments"]["domain_type"] == "physical"


def test_added_and_rescoped_external_subnet():
    dn = "uni/tn-acme/out-Out1/instP-Ext1/extsubnet-[172.16.9.0/24]"
    e = _added("l3extSubnet", dn, scope="import-security,export-rtctrl", aggregate="")
    assert e["proposal"] == {"tool": "add_external_epg_subnet", "arguments": {
        "tenant": "acme", "l3out": "Out1", "external_epg": "Ext1", "ip": "172.16.9.0/24",
        "scope": ["export-rtctrl", "import-security"]}}
    line = _line("changed", {"changed": True, "item": {},
                             "previous": [{"l3extSubnet": {"attributes": {"dn": dn, "scope": "export-rtctrl"}}}],
                             "sent": {"l3extSubnet": {"attributes": {"scope": "import-security"}}}})
    hist = _history({dn: [{"ind": "modification", "changeSet": "scope (Old: import-security, New: export-rtctrl)"}]})
    (e,) = _report(declared=[dn], on_apic={dn}, check_lines=[line], history=hist)["changes"]
    assert e["proposal"] == {"tool": "set_external_epg_subnet_scope", "arguments": {
        "tenant": "acme", "l3out": "Out1", "external_epg": "Ext1", "ip": "172.16.9.0/24", "scope": ["export-rtctrl"]}}


def test_what_no_tool_covers_is_reported_with_the_reason_never_guessed():
    e = _added("fvAEPg", "uni/tn-acme/ap-AP1/epg-ByHand")
    assert not e["adoptable"] and "VLAN ID" in e["not_adoptable_reason"]
    e = _added("vzEntry", "uni/tn-acme/flt-F1/e-telnet")
    assert not e["adoptable"] and "by hand" in e["not_adoptable_reason"]
    both = {**BY_HAND, "changeSet": "descr (Old: web tier, New: edited in the GUI), floodOnEncap (Old: enabled, New: disabled)"}
    (e,) = _report(check_lines=[_epg_changed(sent_attrs={"descr": "web tier", "floodOnEncap": "enabled"})],
                   history=_history({EPG: [both]}))["changes"]
    assert e["changed_side"] == "apic" and not e["adoptable"] and "floodOnEncap" in e["not_adoptable_reason"]


def test_every_proposed_tool_and_argument_exists_in_the_mcp_schemas():
    """The pipeline proposes, the MCP server validates: the two must name the same things."""
    sys.path.insert(0, str(ROOT / "mcp-server" / "src"))
    import pytest
    pytest.importorskip("pydantic")
    from mcp_server.schemas import aci, aci_lifecycle
    from mcp_server.tools.aci_adoption import ADOPTION_TOOLS
    schema = {"add_bridge_domain_subnet": aci_lifecycle.AddBridgeDomainSubnetRequest,
              "remove_bridge_domain_subnet": aci_lifecycle.RemoveBridgeDomainSubnetRequest,
              "unbind_epg_contract": aci_lifecycle.UnbindEpgContractRequest,
              "unbind_epg_domain": aci_lifecycle.UnbindEpgDomainRequest,
              "delete_tenant_object": aci_lifecycle.DeleteTenantObjectRequest,
              "update_epg": aci_lifecycle.UpdateEpgRequest,
              "bind_epg_contract": aci.BindEpgContractRequest, "bind_epg_domain": aci.BindEpgDomainRequest,
              "add_external_epg_subnet": aci.AddExternalEpgSubnetRequest,
              "set_external_epg_subnet_scope": aci.SetExternalEpgSubnetScopeRequest}
    assert set(schema) == set(ADOPTION_TOOLS)
    gone = lambda dn: _history({dn: [DELETED]})  # noqa: E731
    proposals = [
        _added("fvSubnet", "uni/tn-acme/BD-BD1/subnet-[10.9.9.1/24]", scope="public")["proposal"],
        _added("fvRsCons", EPG + "/rscons-Ct9")["proposal"],
        _added("fvRsDomAtt", EPG + "/rsdomAtt-[uni/phys-P1]", resImedcy="lazy")["proposal"],
        _added("l3extSubnet", "uni/tn-acme/out-O/instP-E/extsubnet-[1.1.1.0/24]", scope="import-security")["proposal"],
        _report(on_apic={EPG})["changes"][0]["proposal"],
        _report(on_apic={SUBNET}, history=gone(EPG))["changes"][0]["proposal"],
        _report(check_lines=[_epg_changed()])["changes"][0]["proposal"],
    ]
    for dn in (EPG + "/rsprov-Ct1", EPG + "/rsdomAtt-[uni/phys-P1]"):
        proposals.append(_report(declared=[EPG, dn], on_apic={EPG}, history=gone(dn))["changes"][0]["proposal"])
    assert all(proposals)
    assert {p["tool"] for p in proposals} <= set(schema)
    for p in proposals:
        schema[p["tool"]](**p["arguments"])  # raises on an unknown or invalid argument


def test_ids_are_stable_and_follow_the_apic_value():
    a = _report(check_lines=[_epg_changed()])["changes"][0]["id"]
    assert a == _report(check_lines=[_epg_changed()])["changes"][0]["id"]
    assert a != _report(check_lines=[_epg_changed(apic_descr="edited again")])["changes"][0]["id"]
