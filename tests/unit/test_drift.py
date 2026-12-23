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


DOMATT = EPG + "/rsdomAtt-[uni/vmmp-VMware/dom-VC1]"


def test_added_domain_binding_keeps_pre_provision():
    # Until 2026-12-23 only immediate/lazy were mapped: adopting a pre-provision binding dropped it.
    e = _added("fvRsDomAtt", DOMATT, resImedcy="pre-provision", instrImedcy="immediate")
    assert e["proposal"]["arguments"]["resolution_immediacy"] == "pre-provision"
    assert e["proposal"]["arguments"]["deployment_immediacy"] == "immediate"
    # deployment immediacy has no pre-provision value: never proposed for it
    e = _added("fvRsDomAtt", DOMATT, resImedcy="lazy", instrImedcy="pre-provision")
    assert "deployment_immediacy" not in e["proposal"]["arguments"]


def _domatt_changed():
    return _line("changed", {
        "changed": True, "item": {"tenant": "acme", "ap": "AP1", "epg": "EPG1", "domain": "VC1"},
        "previous": [{"fvRsDomAtt": {"attributes": {"dn": DOMATT, "resImedcy": "pre-provision", "instrImedcy": "immediate"}}}],
        "sent": {"fvRsDomAtt": {"attributes": {"resImedcy": "immediate"}}}})


def test_a_domain_binding_immediacy_changed_by_hand_is_adopted_with_both_values():
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "RsDomAtt modified",
            "changeSet": "resImedcy (Old: immediate, New: pre-provision)"}
    r = _report(declared=[DOMATT], on_apic={DOMATT}, check_lines=[_domatt_changed()], history=_history({DOMATT: [hand]}),
                apic_attrs=lambda dn: {"resImedcy": "pre-provision", "instrImedcy": "immediate"})
    (e,) = r["changes"]
    # bind_epg_domain replaces the whole entry, so both immediacies are sent, as the APIC holds them.
    assert e["changed_side"] == "apic" and e["proposal"] == {"tool": "bind_epg_domain", "arguments": {
        "tenant": "acme", "application_profile": "AP1", "epg": "EPG1", "domain": "VC1", "domain_type": "vmm",
        "resolution_immediacy": "pre-provision", "deployment_immediacy": "immediate"}}


def test_a_changed_domain_binding_whose_apic_state_cannot_be_read_is_not_offered():
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "RsDomAtt modified",
            "changeSet": "resImedcy (Old: immediate, New: pre-provision)"}
    r = _report(declared=[DOMATT], on_apic={DOMATT}, check_lines=[_domatt_changed()], history=_history({DOMATT: [hand]}),
                apic_attrs=lambda dn: {})
    (e,) = r["changes"]
    assert e["proposal"] is None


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
    assert not e["adoptable"] and "bridge domain" in e["not_adoptable_reason"]
    # A hand-made L3Out is adopted whole (test_l3out_adoption.py); unread from the APIC, it is not offered.
    e = _added("l3extOut", "uni/tn-acme/out-ByHand")
    assert not e["adoptable"] and "could not be read from the APIC" in e["not_adoptable_reason"]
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
              "set_external_epg_subnet_scope": aci.SetExternalEpgSubnetScopeRequest,
              "create_static_path_binding": aci.CreateStaticPathBindingRequest,
              "create_filter": aci.CreateFilterRequest, "create_filter_entry": aci.CreateFilterEntryRequest,
              "create_contract_subject": aci.CreateContractSubjectRequest, "create_epg": aci.CreateEpgRequest}
    from mcp_server.schemas import aci_access
    schema["unbind_epg_static_path"] = aci_access.UnbindEpgStaticPathRequest
    schema.update(delete_filter_entry=aci_lifecycle.DeleteFilterEntryRequest,
                  delete_contract_subject=aci_lifecycle.DeleteContractSubjectRequest,
                  remove_external_epg_subnet=aci_lifecycle.RemoveExternalEpgSubnetRequest)
    # create_contract: first step of a contract adoption, tested below; create_whole_l3out: test_l3out_adoption.py
    assert set(schema) == set(ADOPTION_TOOLS) - {"create_contract", "create_whole_l3out"}
    path = EPG + "/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]]"
    flt, ct = "uni/tn-acme/flt-F1", "uni/tn-acme/brc-Ct1"
    group1 = [
        _added_with("fvRsPathAtt", path, {"encap": "vlan-100"})[path]["proposal"],
        _report(declared=[EPG, path], on_apic={EPG}, history=_history({path: [DELETED]}))["changes"][0]["proposal"],
        _added_with("vzFilter", "uni/tn-acme/flt-New", children=[HTTPS])["uni/tn-acme/flt-New"]["proposal"],
        _added_with("vzEntry", flt + "/e-https", HTTPS[1], declared=[flt])[flt + "/e-https"]["proposal"],
        _added_with("vzSubj", ct + "/subj-S", {"prio": "level1"}, declared=[ct],
                    children=[("vzRsSubjFiltAtt", {"tnVzFilterName": "F1"})])[ct + "/subj-S"]["proposal"],
        _report(declared=[EPG, SUBNET, flt], history=_history({flt: [DELETED]}))["changes"][0]["proposal"],
    ]
    epg = _added_with("fvAEPg", "uni/tn-acme/ap-AP1/epg-New",
                      children=[("fvRsBd", {"tnFvBDName": "BD1"})])["uni/tn-acme/ap-AP1/epg-New"]["proposal"]
    group1.append({"tool": epg["tool"], "arguments": {**epg["arguments"], "vid": 250}})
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
    proposals += group1
    proposals.append(drift.propose({
        "kind": "changed", "class": "l3extSubnet", "dn": "uni/tn-acme/out-O/instP-E/extsubnet-[1.1.1.0/24]",
        "attributes": {"scope": {"apic": "export-rtctrl", "nautobot": "import-security"}}})[0])
    for dn in ("uni/tn-acme/flt-web/e-http", "uni/tn-acme/brc-Web_Ct/subj-s1",
               "uni/tn-acme/out-L3/instP-Ext/extsubnet-[10.1.0.0/16]"):
        proposals.append(_report(declared=[dn], on_apic=set(), history=gone(dn))["changes"][0]["proposal"])
    assert all(proposals)
    assert {p["tool"] for p in proposals} == set(schema)   # every adoption tool is exercised here
    for p in proposals:
        schema[p["tool"]](**p["arguments"])  # raises on an unknown or invalid argument


# ---- group 1 (2026-11-12): static paths, filters, entries, subjects, EPG with a VLAN ID ----

def _added_with(cls, dn, attrs=None, children=(), declared=(), extra_foreign=()):
    foreign = [{"class": cls, "dn": dn, "annotation": ""}, *extra_foreign]
    kids = {dn: list(children)}
    r = _report(declared=[EPG, SUBNET, *declared], on_apic={EPG, SUBNET, *declared}, foreign=foreign,
                apic_attrs=lambda d: (attrs or {}) if d == dn else {}, apic_children=lambda d: kids.get(d, []))
    return {e["dn"]: e for e in r["changes"]}


def test_static_path_on_a_port_can_be_added_and_removed():
    dn = EPG + "/rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/7]]"
    e = _added_with("fvRsPathAtt", dn, {"encap": "vlan-100", "mode": "native"})[dn]
    assert e["proposal"] == {"tool": "create_static_path_binding", "arguments": {
        "tenant": "acme", "application_profile": "AP1", "epg": "EPG1", "pod_id": 1, "node_id": 101,
        "module": 1, "port": 7, "encap": "vlan-100", "mode": "native"}}
    (e,) = _report(declared=[EPG, dn], on_apic={EPG}, history=_history({dn: [DELETED]}))["changes"]
    assert e["proposal"] == {"tool": "unbind_epg_static_path", "arguments": {
        "tenant": "acme", "application_profile": "AP1", "epg": "EPG1", "pod_id": 1, "node_id": 101,
        "module": 1, "port": 7}}


def test_port_channel_static_paths_stay_report_only_because_the_executor_would_refuse_them():
    for path in ("topology/pod-1/paths-101/pathep-[PC_Servers]", "topology/pod-1/protpaths-101-102/pathep-[vPC_A]"):
        dn = f"{EPG}/rspathAtt-[{path}]"
        e = _added_with("fvRsPathAtt", dn, {"encap": "vlan-100"})[dn]
        assert not e["adoptable"] and "port" in e["not_adoptable_reason"]


HTTPS = ("vzEntry", {"name": "https", "etherT": "ip", "prot": "tcp", "dFromPort": "https", "dToPort": "https",
                     "sFromPort": "unspecified", "sToPort": "unspecified", "tcpRules": "", "stateful": "yes",
                     "applyToFrag": "no", "arpOpc": "unspecified", "icmpv4T": "unspecified",
                     "icmpv6T": "unspecified", "matchDscp": "unspecified", "descr": ""})


def test_a_hand_made_filter_is_adopted_with_its_entries_in_one_call():
    flt, entry = "uni/tn-acme/flt-ByHand", "uni/tn-acme/flt-ByHand/e-https"
    got = _added_with("vzFilter", flt, {"descr": "made in the GUI"}, children=[HTTPS],
                      extra_foreign=[{"class": "vzEntry", "dn": entry, "annotation": ""}])
    assert got[flt]["proposal"] == {"tool": "create_filter", "arguments": {
        "tenant": "acme", "name": "ByHand", "description": "made in the GUI",
        "entries": [{"name": "https", "ether_type": "ip", "ip_protocol": "tcp",
                     "dest_from_port": "https", "dest_to_port": "https", "stateful": True}]}}
    assert not got[entry]["adoptable"] and got[flt]["id"] in got[entry]["not_adoptable_reason"]


def test_an_entry_added_to_a_declared_filter_and_what_the_executor_cannot_run():
    flt, entry = "uni/tn-acme/flt-F1", "uni/tn-acme/flt-F1/e-https"
    e = _added_with("vzEntry", entry, HTTPS[1], declared=[flt])[entry]
    assert e["proposal"]["tool"] == "create_filter_entry"
    assert e["proposal"]["arguments"] == {"tenant": "acme", "filter_name": "F1", "entry": {
        "name": "https", "ether_type": "ip", "ip_protocol": "tcp", "dest_from_port": "https",
        "dest_to_port": "https", "stateful": True}}
    two_flags = {**HTTPS[1], "tcpRules": "syn,ack"}
    e = _added_with("vzEntry", entry, two_flags, declared=[flt])[entry]
    assert not e["adoptable"] and "tcp_rules" in e["not_adoptable_reason"]
    e = _added_with("vzFilter", "uni/tn-acme/flt-Empty")["uni/tn-acme/flt-Empty"]
    assert not e["adoptable"] and "no entries" in e["not_adoptable_reason"]


def test_deleted_filter_and_contract_propose_their_removal():
    for dn, kind in (("uni/tn-acme/flt-F1", "filter"), ("uni/tn-acme/brc-Ct1", "contract")):
        (e,) = _report(declared=[EPG, SUBNET, dn], history=_history({dn: [DELETED]}))["changes"]
        assert e["proposal"] == {"tool": "delete_tenant_object", "arguments": {
            "tenant": "acme", "kind": kind, "name": dn.rsplit("-", 1)[1]}}


def test_a_subject_added_to_a_declared_contract():
    ct, subj = "uni/tn-acme/brc-Ct1", "uni/tn-acme/brc-Ct1/subj-Extra"
    kids = [("vzRsSubjFiltAtt", {"tnVzFilterName": "F2"}), ("vzRsSubjFiltAtt", {"tnVzFilterName": "F1"})]
    e = _added_with("vzSubj", subj, {"revFltPorts": "no", "prio": "level2", "targetDscp": "unspecified", "descr": ""},
                    children=kids, declared=[ct])[subj]
    assert e["proposal"] == {"tool": "create_contract_subject", "arguments": {
        "tenant": "acme", "contract": "Ct1", "name": "Extra", "filters": ["F1", "F2"],
        "apply_both_directions": True, "reverse_filter_ports": False, "priority": "level2", "service_graph": ""}}
    one_way = _added_with("vzSubj", subj, {}, children=[("vzInTerm", {})], declared=[ct])[subj]
    assert not one_way["adoptable"]
    graph = _added_with("vzSubj", subj, {}, children=[*kids, ("vzRsSubjGraphAtt", {"tnVnsAbsGraphName": "G"})],
                        declared=[ct])[subj]
    # since 2026-12-08 the tool carries the graph, so the subject is adopted with it
    assert graph["adoptable"] and graph["proposal"]["arguments"]["service_graph"] == "G"


def test_a_hand_made_epg_is_adoptable_once_the_approver_gives_a_vlan_id():
    dn = "uni/tn-acme/ap-AP1/epg-ByHand"
    e = _added_with("fvAEPg", dn, {"descr": "pilot"}, children=[("fvRsBd", {"tnFvBDName": "BD1"})])[dn]
    assert e["adoptable"]
    assert e["proposal"]["tool"] == "create_epg" and "vid" not in e["proposal"]["arguments"]
    assert e["proposal"]["arguments"] == {"tenant": "acme", "application_profile": "AP1", "name": "ByHand",
                                          "bridge_domain": "BD1", "description": "pilot"}
    assert list(e["proposal"]["needs_from_approver"]) == ["vid"]
    no_bd = _added_with("fvAEPg", dn, {})[dn]
    assert not no_bd["adoptable"] and "bridge domain" in no_bd["not_adoptable_reason"]


def test_children_of_a_hand_made_epg_say_which_adoption_comes_first():
    epg, binding = "uni/tn-acme/ap-AP1/epg-ByHand", "uni/tn-acme/ap-AP1/epg-ByHand/rscons-Ct1"
    got = _added_with("fvAEPg", epg, {}, children=[("fvRsBd", {"tnFvBDName": "BD1"})],
                      extra_foreign=[{"class": "fvRsCons", "dn": binding, "annotation": ""}])
    assert got[binding]["adoptable"] and got[binding]["adopt_after"] == got[epg]["id"]


def test_ids_are_stable_and_follow_the_apic_value():
    a = _report(check_lines=[_epg_changed()])["changes"][0]["id"]
    assert a == _report(check_lines=[_epg_changed()])["changes"][0]["id"]
    assert a != _report(check_lines=[_epg_changed(apic_descr="edited again")])["changes"][0]["id"]


# ---- the last successful apply settles what the audit log alone cannot (found live 2026-11-13) ----
# Pipeline 105: a GUI edit was adopted and applied, then Nautobot went back to the old value. The
# audit record still read "Old = Nautobot's value", so the report called Nautobot's own change hand-made.


def test_a_difference_older_than_the_last_apply_comes_from_nautobot_not_from_the_gui():
    # BY_HAND is from 14:02; an apply started at 15:00 left the APIC equal to Nautobot.
    r = _report(check_lines=[_epg_changed()], last_apply="2026-11-12T15:00:00.000Z")
    (e,) = r["changes"]
    assert e["changed_side"] == "nautobot" and not e["adoptable"] and e["proposal"] is None
    assert "last successful apply" in e["not_adoptable_reason"] and "last_apic_change" not in e
    assert r["last_apply_at"] == "2026-11-12T15:00:00.000Z"


def test_a_gui_change_made_after_the_last_apply_stays_hand_made():
    (e,) = _report(check_lines=[_epg_changed()], last_apply="2026-11-12T13:00:00.000+00:00")["changes"]
    assert e["changed_side"] == "apic" and e["adoptable"]


def test_a_deletion_older_than_the_last_apply_is_not_offered_as_hand_made():
    (e,) = _report(on_apic={EPG}, last_apply="2026-11-12T15:00:00Z")["changes"]
    assert (e["kind"], e["changed_side"], e["adoptable"]) == ("deleted", "nautobot", False)


def test_an_object_added_by_hand_stays_hand_made_whenever_the_last_apply_was():
    # An apply never removes or labels an undeclared object, so its age says nothing.
    r = _report(foreign=[{"class": "fvSubnet", "dn": "uni/tn-acme/BD-BD1/subnet-[10.9.9.1/24]"}],
                apic_attrs=lambda dn: {"ip": "10.9.9.1/24", "scope": "private"},
                last_apply="2026-11-12T15:00:00Z")
    (e,) = r["changes"]
    assert e["changed_side"] == "apic" and e["adoptable"]


def test_an_unknown_or_unreadable_apply_time_changes_nothing():
    for value in (None, "", "not a time"):
        (e,) = _report(check_lines=[_epg_changed()], last_apply=value)["changes"]
        assert e["changed_side"] == "apic" and e["adoptable"]


def test_the_last_apply_is_the_newest_successful_owner_apply_job_on_this_branch():
    env = {"CI_API_V4_URL": "http://gl/api/v4", "CI_PROJECT_ID": "1", "CI_COMMIT_REF_NAME": "work",
           "PIPELINE_STATUS_TOKEN": "t"}
    jobs = [{"name": "ansible_owner_plan", "ref": "work", "started_at": "2026-11-13T15:00:00Z"},
            {"name": "ansible_owner_apply", "ref": "other", "started_at": "2026-11-13T14:30:00Z"},
            {"name": "ansible_owner_apply", "ref": "work", "started_at": "2026-11-13T14:18:00Z"},
            {"name": "ansible_owner_apply", "ref": "work", "started_at": "2026-11-12T12:20:00Z"}]
    asked = []

    def fetch(url, token):
        asked.append((url, token))
        return jobs if "page=1" in url else []

    assert drift.last_owner_apply(env, fetch) == "2026-11-13T14:18:00Z"
    assert asked[0] == ("http://gl/api/v4/projects/1/jobs?scope[]=success&per_page=100&page=1", "t")


def test_the_last_apply_is_unknown_without_a_token_or_when_gitlab_fails():
    env = {"CI_API_V4_URL": "http://gl/api/v4", "CI_PROJECT_ID": "1", "CI_COMMIT_REF_NAME": "work"}
    assert drift.last_owner_apply(env, lambda url, token: 1 / 0) is None

    def broken(url, token):
        raise OSError("down")

    assert drift.last_owner_apply({**env, "PIPELINE_STATUS_TOKEN": "t"}, broken) is None
    assert drift.last_owner_apply({**env, "PIPELINE_STATUS_TOKEN": "t"}, lambda url, token: []) is None


# ---- group 2: one entry, one subject, one external subnet, removed or edited by hand ----

ENTRY = "uni/tn-acme/flt-web/e-http"
SUBJ = "uni/tn-acme/brc-Web_Ct/subj-s1"
EXTSN = "uni/tn-acme/out-L3/instP-Ext/extsubnet-[10.1.0.0/16]"


def _gone(dn, cls):
    return _report(declared=[dn], on_apic=set(), history=_history({dn: [{**DELETED, "descr": f"{cls} deleted"}]}))


def test_an_entry_a_subject_and_an_external_subnet_deleted_by_hand_propose_their_removal():
    assert _gone(ENTRY, "vzEntry")["changes"][0]["proposal"] == {
        "tool": "delete_filter_entry", "arguments": {"tenant": "acme", "filter_name": "web", "entry_name": "http"}}
    assert _gone(SUBJ, "vzSubj")["changes"][0]["proposal"] == {
        "tool": "delete_contract_subject", "arguments": {"tenant": "acme", "contract": "Web_Ct", "name": "s1"}}
    assert _gone(EXTSN, "l3extSubnet")["changes"][0]["proposal"] == {
        "tool": "remove_external_epg_subnet",
        "arguments": {"tenant": "acme", "l3out": "L3", "external_epg": "Ext", "ip": "10.1.0.0/16"}}


def _entry_changed():
    return _line("changed", {
        "changed": True, "item": {"tenant": "acme", "filter": "web", "entry": "http"},
        "previous": [{"vzEntry": {"attributes": {"dn": ENTRY, "name": "http", "etherT": "ip", "prot": "tcp",
                                                "dFromPort": "8080", "dToPort": "8080"}}}],
        "sent": {"vzEntry": {"attributes": {"dFromPort": "http", "dToPort": "http"}}}})


def test_an_entry_edited_by_hand_is_adopted_by_replacing_it_with_what_the_apic_holds():
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "Entry modified",
            "changeSet": "dFromPort (Old: http, New: 8080), dToPort (Old: http, New: 8080)"}
    r = _report(declared=[ENTRY], on_apic={ENTRY}, check_lines=[_entry_changed()], history=_history({ENTRY: [hand]}),
                apic_attrs=lambda dn: {"name": "http", "etherT": "ip", "prot": "tcp", "dFromPort": "8080", "dToPort": "8080",
                                       "sFromPort": "unspecified", "sToPort": "unspecified", "tcpRules": ""})
    (e,) = r["changes"]
    assert e["changed_side"] == "apic" and e["proposal"] == {"tool": "create_filter_entry", "arguments": {
        "tenant": "acme", "filter_name": "web",
        "entry": {"name": "http", "ether_type": "ip", "ip_protocol": "tcp", "dest_from_port": "8080", "dest_to_port": "8080"}}}


def test_a_subject_edited_by_hand_is_adopted_by_replacing_it_with_its_filters():
    line = _line("changed", {
        "changed": True, "item": {"tenant": "acme", "contract": "Web_Ct", "subject": "s1"},
        "previous": [{"vzSubj": {"attributes": {"dn": SUBJ, "name": "s1", "revFltPorts": "no", "descr": ""}}}],
        "sent": {"vzSubj": {"attributes": {"revFltPorts": "yes"}}}})
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "Subj modified",
            "changeSet": "revFltPorts (Old: yes, New: no)"}
    r = _report(declared=[SUBJ], on_apic={SUBJ}, check_lines=[line], history=_history({SUBJ: [hand]}),
                apic_attrs=lambda dn: {"name": "s1", "revFltPorts": "no", "prio": "unspecified", "targetDscp": "unspecified"},
                apic_children=lambda dn: [("vzRsSubjFiltAtt", {"tnVzFilterName": "web"})])
    (e,) = r["changes"]
    assert e["proposal"] == {"tool": "create_contract_subject", "arguments": {
        "tenant": "acme", "contract": "Web_Ct", "name": "s1", "filters": ["web"],
        "apply_both_directions": True, "reverse_filter_ports": False, "service_graph": ""}}


def test_an_edited_entry_whose_apic_state_cannot_be_read_is_not_offered():
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "Entry modified",
            "changeSet": "dFromPort (Old: http, New: 8080), dToPort (Old: http, New: 8080)"}
    r = _report(declared=[ENTRY], on_apic={ENTRY}, check_lines=[_entry_changed()], history=_history({ENTRY: [hand]}),
                apic_attrs=lambda dn: {})
    (e,) = r["changes"]
    assert not e["adoptable"] and "could not be read" in e["not_adoptable_reason"]


# ---- group 3: a whole hand-made contract, adopted as ordered steps ----

HCT = "uni/tn-acme/brc-ByHand"
DECLARED_FILTERS = ["uni/tn-acme/flt-F1", "uni/tn-acme/flt-F2"]


def _hand_contract(subjects, contract_attrs=None, declared=DECLARED_FILTERS, contract_children=None):
    """subjects: {name: (attrs, [filter names] or [(class, attrs)])}"""
    foreign, attrs, kids = [{"class": "vzBrCP", "dn": HCT, "annotation": ""}], {HCT: contract_attrs or {"scope": "context"}}, {}
    for name, (sattrs, filters) in subjects.items():
        sdn = f"{HCT}/subj-{name}"
        foreign.append({"class": "vzSubj", "dn": sdn, "annotation": ""})
        attrs[sdn] = {"name": name, **sattrs}
        kids[sdn] = [f if isinstance(f, tuple) else ("vzRsSubjFiltAtt", {"tnVzFilterName": f}) for f in filters]
        for f in filters:
            if not isinstance(f, tuple):
                foreign.append({"class": "vzRsSubjFiltAtt", "dn": f"{sdn}/rssubjFiltAtt-{f}", "annotation": ""})
    kids[HCT] = contract_children if contract_children is not None else [("vzSubj", {"name": n}) for n in subjects]
    r = _report(declared=[EPG, SUBNET, *declared], on_apic={EPG, SUBNET, *declared}, foreign=foreign,
                apic_attrs=lambda d: attrs.get(d, {}), apic_children=lambda d: kids.get(d, []))
    return {e["dn"]: e for e in r["changes"]}


def test_a_hand_made_contract_is_adopted_as_ordered_steps():
    got = _hand_contract({"Web": ({"revFltPorts": "yes"}, ["F1", "F2"]), "Mgmt": ({"revFltPorts": "no", "prio": "level2"}, ["F2"])},
                         contract_attrs={"scope": "tenant", "descr": "made in the GUI"})
    p = got[HCT]["proposal"]
    assert got[HCT]["adoptable"] and got[HCT]["changed_side"] == "apic"
    assert (p["tool"], p["arguments"]) == ("create_contract", {
        "tenant": "acme", "name": "ByHand", "filter_name": "F2", "scope": "tenant", "description": "made in the GUI"})
    assert p["then"] == [
        {"tool": "create_contract_subject", "arguments": {
            "tenant": "acme", "contract": "ByHand", "name": "Mgmt", "filters": ["F2"],
            "apply_both_directions": True, "reverse_filter_ports": False, "priority": "level2", "service_graph": ""}},
        {"tool": "create_contract_subject", "arguments": {
            "tenant": "acme", "contract": "ByHand", "name": "Web", "filters": ["F1", "F2"],
            "apply_both_directions": True, "reverse_filter_ports": True, "service_graph": ""}},
        # create_contract always makes a subject "<name>-subj"; the APIC has none of that name
        {"tool": "delete_contract_subject", "arguments": {"tenant": "acme", "contract": "ByHand", "name": "ByHand-subj"}},
    ]


def test_a_subject_with_the_default_name_replaces_the_one_create_contract_makes():
    p = _hand_contract({"ByHand-subj": ({}, ["F1"])})[HCT]["proposal"]
    assert [s["tool"] for s in p["then"]] == ["create_contract_subject"]
    assert p["then"][0]["arguments"]["name"] == "ByHand-subj"


def test_the_parts_of_a_hand_made_contract_are_adopted_with_it_not_one_by_one():
    got = _hand_contract({"Web": ({}, ["F1"])})
    subj = got[HCT + "/subj-Web"]
    assert not subj["adoptable"] and "adopted together with its contract" in subj["not_adoptable_reason"]
    assert not got[HCT + "/subj-Web/rssubjFiltAtt-F1"]["adoptable"]


def test_a_hand_made_contract_is_refused_whole_when_any_part_cannot_be_adopted():
    cases = (
        (dict(subjects={}), "no subject"),
        (dict(subjects={"Web": ({}, ["F1", "Unknown"])}), "filter 'Unknown' is not in Nautobot"),
        (dict(subjects={"Web": ({}, ["F1"])}, contract_attrs={"scope": "weird"}), "scope 'weird'"),
        (dict(subjects={"Web": ({}, [("vzRsSubjFiltAtt", {"tnVzFilterName": "F1"}), ("vzRsSubjGraphAtt", {})])}), "service graph"),
        (dict(subjects={"Web": ({}, [("vzInTerm", {})])}), "one-way"),
        (dict(subjects={"Web": ({"targetDscp": "AF11"}, ["F1"])}), "target DSCP"),
        # a subject the report did not list (it carries a label, or could not be read): never adopt half a contract
        (dict(subjects={"Web": ({}, ["F1"])}, contract_children=[("vzSubj", {"name": "Web"}), ("vzSubj", {"name": "Other"})]),
         "subject 'Other'"),
        (dict(subjects={"Web": ({}, ["F1"])}, contract_children=[("vzSubj", {"name": "Web"}), ("vzRsGraphAtt", {})]),
         "vzRsGraphAtt"),
    )
    for kwargs, expected in cases:
        e = _hand_contract(**kwargs)[HCT]
        assert not e["adoptable"] and e["proposal"] is None, expected
        assert expected in e["not_adoptable_reason"], (expected, e["not_adoptable_reason"])


def test_every_step_of_a_contract_adoption_fits_its_tools_schema():
    sys.path.insert(0, str(ROOT / "mcp-server" / "src"))
    import pytest
    pytest.importorskip("pydantic")
    from mcp_server.schemas import aci, aci_lifecycle
    from mcp_server.tools.aci_adoption import ADOPTION_TOOLS
    schema = {"create_contract": aci.CreateContractRequest, "create_contract_subject": aci.CreateContractSubjectRequest,
              "delete_contract_subject": aci_lifecycle.DeleteContractSubjectRequest}
    p = _hand_contract({"Web": ({}, ["F1", "F2"]), "Mgmt": ({"prio": "level2"}, ["F2"])})[HCT]["proposal"]
    for step in [p, *p["then"]]:
        assert step["tool"] in ADOPTION_TOOLS
        schema[step["tool"]](**step["arguments"])


def test_the_text_report_shows_every_step_of_a_multi_step_adoption(capsys):
    # Found live 2026-11-14 (pipeline 139): the job log showed only create_contract, the JSON all four steps.
    foreign = [{"class": "vzBrCP", "dn": HCT, "annotation": ""}, {"class": "vzSubj", "dn": HCT + "/subj-Web", "annotation": ""}]
    kids = {HCT: [("vzSubj", {"name": "Web"})], HCT + "/subj-Web": [("vzRsSubjFiltAtt", {"tnVzFilterName": "F1"})]}
    drift.print_report(_report(declared=[EPG, SUBNET, *DECLARED_FILTERS], on_apic={EPG, SUBNET, *DECLARED_FILTERS},
                               foreign=foreign, apic_attrs=lambda d: {"scope": "context"} if d == HCT else {"name": "Web"},
                               apic_children=lambda d: kids.get(d, [])))
    out = capsys.readouterr().out
    assert "adopt: create_contract" in out
    assert "then (step 2): create_contract_subject" in out and "then (step 3): delete_contract_subject" in out


# ---- subjects with a service graph (2026-12-08): create_contract_subject carries the graph ----

def _subject_edited(children):
    line = _line("changed", {
        "changed": True, "item": {"tenant": "acme", "contract": "Web_Ct", "subject": "s1"},
        "previous": [{"vzSubj": {"attributes": {"dn": SUBJ, "name": "s1", "revFltPorts": "yes", "descr": ""}}}],
        "sent": {"vzSubj": {"attributes": {"revFltPorts": "no"}}}})
    hand = {"ind": "modification", "user": "jdoe", "created": "2026-11-12T14:02:00", "descr": "Subj modified",
            "changeSet": "revFltPorts (Old: no, New: yes)"}
    r = _report(declared=[SUBJ], on_apic={SUBJ}, check_lines=[line], history=_history({SUBJ: [hand]}),
                apic_attrs=lambda dn: {"name": "s1", "revFltPorts": "yes", "prio": "unspecified", "targetDscp": "unspecified"},
                apic_children=lambda dn: children)
    (e,) = r["changes"]
    return e


def test_a_redirect_subject_edited_by_hand_is_adopted_with_its_graph():
    e = _subject_edited([("vzRsSubjFiltAtt", {"tnVzFilterName": "web"}), ("vzRsSubjGraphAtt", {"tnVnsAbsGraphName": "FW_SGT"})])
    assert e["adoptable"] and e["proposal"]["arguments"]["service_graph"] == "FW_SGT"


def test_a_subject_without_a_graph_is_adopted_as_direct_so_a_graph_removed_by_hand_stays_removed():
    e = _subject_edited([("vzRsSubjFiltAtt", {"tnVzFilterName": "web"})])
    assert e["proposal"]["arguments"]["service_graph"] == ""
