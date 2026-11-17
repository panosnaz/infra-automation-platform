"""A whole hand-made L3Out, adopted as one Nautobot write; BGP peer password references.

Scope: knowledge/architecture/ACI-L3Out-Adoption-Scope.md. The fixture is a read-only capture of the
lab's two L3Outs (2026-11-17) with Nautobot's entries for them: rebuilt from what the APIC holds, they
must come out as Nautobot holds them.
"""
import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
EXECUTOR = ROOT / "platform" / "ansible" / "aci" / "executor"
sys.path.insert(0, str(EXECUTOR))
import desired  # noqa: E402
import drift  # noqa: E402
import prune  # noqa: E402
import yaml_delta  # noqa: E402

FX = json.loads((Path(__file__).parent / "fixtures" / "l3out-apic-2026-11-17.json").read_text(encoding="utf-8"))
BGP, OSPF = "uni/tn-sales/out-BGP_L3Out", "uni/tn-sales/out-OSPF_L3Out"


def _subtree(dn, hand_made=True):
    """[(class, attributes)]; hand-made = no platform label on anything."""
    out = []
    for o in FX["apic"][dn]:
        cls, body = next(iter(o.items()))
        a = dict(body["attributes"])
        if hand_made:
            a["annotation"] = ""
        out.append((cls, a))
    return out


def _normal(value, label_keys=("interface_key",)):
    """Order-free and without free labels: Nautobot's entry and the rebuild differ only there. An empty
    description is no description: the executor sends the APIC the same empty value either way."""
    if isinstance(value, dict):
        return {k: _normal(v, label_keys) for k, v in value.items() if v not in (None, "") and k not in label_keys}
    if isinstance(value, list):
        return sorted((_normal(v, label_keys) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    return value


def _nautobot(name):
    entry = copy.deepcopy(FX["nautobot"][name])
    for o in entry.get("ospf_interfaces") or []:
        o["key"] = o.pop("interface_key")   # meaningful here (node profile / interface profile): keep it
    return entry


def _rebuilt(dn):
    entry, why = drift._l3out_rebuild(dn, _subtree(dn))
    assert entry is not None, why
    for o in entry.get("ospf_interfaces") or []:
        o["key"] = o.pop("interface_key")
    return entry


@pytest.mark.parametrize("dn, name", [(BGP, "BGP_L3Out"), (OSPF, "OSPF_L3Out")])
def test_the_lab_l3outs_rebuild_exactly_as_nautobot_holds_them(dn, name):
    assert _normal(_rebuilt(dn)) == _normal(_nautobot(name))


def test_the_rebuild_names_interfaces_and_peers_by_port():
    entry, _ = drift._l3out_rebuild(BGP, _subtree(BGP))
    intf = entry["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]
    assert intf["interface_key"] == "101/1/4" and intf["bgp_peers"][0]["interface_key"] == "101/1/4"
    assert intf["svi"] is True and intf["vlan"] == 51 and intf["bgp_peers"][0]["allowed_self_as_count"] == 3


def _context():
    return copy.deepcopy(FX["context"])


def _change(dn, subtree=None, nac="default"):
    sub = subtree if subtree is not None else _subtree(dn)
    return {"kind": "added", "class": "l3extOut", "dn": dn, "subtree": [list(x) for x in sub],
            "foreign_dns": sorted(a["dn"] for c, a in sub if c in prune.PRUNABLE),
            "nac": _context() if nac == "default" else nac}


def test_a_hand_made_bgp_l3out_is_proposed_as_one_create_whole_l3out_call():
    proposal, why = drift.propose(_change(BGP))
    assert why == "" and proposal["tool"] == "create_whole_l3out" and "then" not in proposal
    assert proposal["arguments"]["tenant"] == "sales"
    assert _normal(proposal["arguments"]["l3out"]) == _normal(_nautobot("BGP_L3Out"))
    assert "172.16.1.6" in proposal["may_take_from_approver"]["bgp_password_refs"]


def test_the_proposal_fits_the_mcp_tool_schema():
    schema = pytest.importorskip("mcp_server.schemas.aci_l3out_whole")
    proposal, _ = drift.propose(_change(BGP))
    schema.CreateWholeL3OutRequest.model_validate(proposal["arguments"])


def test_an_ospf_l3out_whose_policy_nautobot_does_not_know_is_refused_and_named():
    # In the lab, OSPF_bcast_pol is known only because OSPF_L3Out names it. Without that L3Out in
    # Nautobot, the policy would be declared as broadcast and overwrite a hand-made one.
    proposal, why = drift.propose(_change(OSPF))
    assert proposal is None and "OSPF interface policy 'OSPF_bcast_pol' is not in Nautobot" in why
    nac = _context()
    nac["apic"]["tenants"][0]["ospf_interface_policies"] = [{"name": "OSPF_bcast_pol", "network_type": "broadcast"}]
    proposal, why = drift.propose(_change(OSPF, nac=nac))
    assert why == "" and proposal["tool"] == "create_whole_l3out" and "may_take_from_approver" not in proposal


def _with(dn, cls, rel, **attrs):
    sub = _subtree(dn)
    for c, a in sub:
        if c == cls and a["dn"] == dn + rel:
            a.update(attrs)
    return sub


@pytest.mark.parametrize("subtree, expected", [
    (_subtree(BGP) + [("eigrpExtP", {"dn": BGP + "/eigrpExtP", "asn": "10"})], "holds eigrpExtP"),
    (_subtree(BGP) + [("l3extLoopBackIfP", {"dn": BGP + "/lnodep-L101/rsnodeL3OutAtt-[topology/pod-1/node-101]/lbp-[1.1.1.1]",
                                            "addr": "1.1.1.1"})], "holds l3extLoopBackIfP"),
    (_with(BGP, "l3extOut", "", enforceRtctrl="export,import"), "enforceRtctrl is 'export,import'"),
    (_with(BGP, "l3extInstP", "/instP-Nexus_ExtNet", prefGrMemb="include"), "prefGrMemb"),
    (_with(BGP, "l3extRsLIfPCustQosPol", "/lnodep-L101/lifp-BGP_L3Out_interfaceProfile/rslIfPCustQosPol",
           tnQosCustomPolName="gold"), "tnQosCustomPolName is 'gold'"),
    (_with(BGP, "bgpPeerP", "/lnodep-L101/lifp-BGP_L3Out_interfaceProfile/rspathL3OutAtt-[topology/pod-1/paths-101/"
                            "pathep-[eth1/4]]/peerP-[172.16.1.6]", ctrl="send-com"), "ctrl is 'send-com'"),
    ([x for x in _subtree(BGP) if x[0] != "bgpLocalAsnP"], "no local AS"),
    ([x for x in _subtree(BGP) if x[0] != "l3extRsEctx"], "no VRF"),
    (_subtree(BGP) + [("ospfExtP", {"dn": BGP + "/ospfExtP", "areaId": "backbone"})], "both BGP and OSPF"),
])
def test_one_part_nautobot_cannot_hold_refuses_the_whole_l3out(subtree, expected):
    proposal, why = drift.propose(_change(BGP, subtree))
    assert proposal is None and expected in why


def test_a_vpc_interface_refuses_the_whole_l3out():
    sub = _subtree(BGP)
    for c, a in sub:
        if c == "l3extRsPathL3OutAtt":
            a["tDn"] = "topology/pod-1/protpaths-101-102/pathep-[vpc-ipg]"
    proposal, why = drift.propose(_change(BGP, sub))
    assert proposal is None and "not a single port" in why


@pytest.mark.parametrize("edit, expected", [
    (lambda t, a: t.update(vrfs=[]), "VRF 'Presales_VRF' is not in Nautobot"),
    (lambda t, a: a.update(access_policies={"l3_domains": []}), "L3 domain 'ExtL3Dom' is not in Nautobot"),
    (lambda t, a: t.update(contracts=[]), "contract 'FileServices_Ct' is not in Nautobot"),
])
def test_a_reference_nautobot_does_not_hold_refuses_and_says_what_comes_first(edit, expected):
    nac = _context()
    edit(nac["apic"]["tenants"][0], nac["apic"])
    proposal, why = drift.propose(_change(BGP, nac=nac))
    assert proposal is None and expected in why


def test_a_missing_match_rule_refuses_an_l3out_that_uses_route_control():
    nac = _context()
    nac["apic"]["tenants"][0]["ospf_interface_policies"] = [{"name": "OSPF_bcast_pol", "network_type": "broadcast"}]
    nac["apic"]["tenants"][0]["match_rules"] = []
    proposal, why = drift.propose(_change(OSPF, nac=nac))
    assert proposal is None and "match rule" in why and "is not in Nautobot" in why


def test_without_the_netascode_document_an_l3out_is_listed_but_not_offered():
    proposal, why = drift.propose(_change(BGP, nac=None))
    assert proposal is None and "without the NetAsCode document" in why


def test_what_the_executor_would_refuse_refuses_the_adoption(monkeypatch):
    real = desired.build
    monkeypatch.setattr(desired, "build", lambda nac: (*real(nac)[:2],
                        ["sales/ByHand: something new"] if any(l3.get("name") == "BGP_L3Out"
                        for t in nac["apic"]["tenants"] for l3 in t.get("l3outs") or []) else []))
    proposal, why = drift.propose(_change(BGP))
    assert proposal is None and why == "the Ansible executor would refuse it: sales/ByHand: something new"


def test_an_l3out_with_a_labelled_object_inside_is_not_hand_made():
    change = _change(BGP)
    change["foreign_dns"] = [d for d in change["foreign_dns"] if "/lnodep-" not in d]
    proposal, why = drift.propose(change)
    assert proposal is None and "carries the platform's label" in why


def test_the_report_lists_one_l3out_and_marks_everything_inside_as_adopted_with_it(capsys):
    sub = _subtree(BGP)
    foreign = [{"class": c, "dn": a["dn"], "annotation": ""} for c, a in sub if c in prune.PRUNABLE]
    report = drift.build_report(declared=["uni/tn-sales/BD-x"], on_apic={"uni/tn-sales/BD-x"}, foreign=foreign,
                                check_lines=[], apic_subtree=lambda dn: sub if dn == BGP else [], nac=_context())
    top = next(e for e in report["changes"] if e["dn"] == BGP)
    assert top["adoptable"] and top["proposal"]["tool"] == "create_whole_l3out"
    inside = [e for e in report["changes"] if e["dn"] != BGP]
    assert len(inside) == len(foreign) - 1 and inside
    assert all(not e["adoptable"] and e["not_adoptable_reason"] == f"adopted together with its L3Out [{top['id']}]"
               for e in inside), "the dead-end subnet offer is gone too"
    assert report["summary"]["adoptable"] == 1
    drift.print_report(report)
    out = capsys.readouterr().out
    assert "adopt: create_whole_l3out" in out and "the approver may supply bgp_password_refs" in out


# ---- BGP peer password references in the executor ----

def _nac_with_peer(**peer):
    nac = copy.deepcopy(_context())
    l3 = copy.deepcopy(FX["nautobot"]["BGP_L3Out"])
    l3["node_profiles"][0]["interface_profiles"][0]["interfaces"][0]["bgp_peers"][0].update(peer)
    nac["apic"]["tenants"][0]["l3outs"] = [l3]
    return nac


def test_a_peer_password_reference_reaches_the_executor_and_the_password_never_does():
    _, d, unsupported = desired.build(_nac_with_peer(password_ref="isp-a-bgp"))
    assert unsupported == []
    (peer,) = d["bgp_peer_set"]
    assert peer["password_ref"] == "isp-a-bgp" and not any("password" in k and k != "password_ref" for k in peer)


def test_a_peer_without_a_reference_carries_no_password_ref_key():
    _, d, unsupported = desired.build(_nac_with_peer())
    assert unsupported == [] and "password_ref" not in d["bgp_peer_set"][0]


def test_a_password_itself_in_the_yaml_is_refused_by_the_executor():
    _, _, unsupported = desired.build(_nac_with_peer(password="s3cret"))
    assert any("password" in u for u in unsupported)


def _tasks():
    return yaml.safe_load((EXECUTOR / "apply.yml").read_text(encoding="utf-8"))[0]["tasks"]


def test_only_one_task_sends_a_peer_password_and_it_logs_nothing():
    senders = [t for t in _tasks() if "bgp_password" in (t.get("cisco.aci.aci_l3out_bgp_peer") or {})]
    (task,) = senders
    assert task["no_log"] is True
    assert task["loop"] == "{{ bgp_peer_before.results | default([]) }}"
    # Sent to a peer that did not exist yet, or when its reference is listed for rotation; never every run.
    assert "item.current" in task["when"] and "bgp_password_rotate" in task["when"]


def test_the_peers_are_read_before_they_are_written_and_the_read_runs_in_the_dry_run():
    names = [t["name"] for t in _tasks()]
    read = names.index("BGP peers that carry a password reference, as they are on the APIC now")
    assert names.index("BGP peer password references are all in Vault") < read < names.index("L3Out BGP peers (add or change)")
    task = _tasks()[read]
    assert task["check_mode"] is False and task["cisco.aci.aci_l3out_bgp_peer"]["state"] == "query"


def test_the_vault_loader_exports_the_peer_passwords_and_leaves_no_temporary_copy():
    text = (ROOT / "platform" / "terraform" / "aci" / "scripts" / "load-vault-creds.sh").read_text(encoding="utf-8")
    assert 'export ACI_BGP_PEER_PASSWORDS="${_bgp_peer_passwords}"' in text
    assert "_bgp_peer_passwords" in text.split("unset ", 1)[1].splitlines()[0]


def test_a_hidden_task_result_is_not_read_as_a_change():
    line = ('changed: [localhost] => (item=None) => {"censored": "the output has been hidden due to the fact that '
            '\'no_log: true\' was specified for this result", "changed": true}')
    assert drift.changed_from_check([line]) == []
    assert "password" in drift.IGNORED_ATTRS


def test_the_report_job_passes_the_netascode_document():
    text = (ROOT / "pipelines" / "includes" / "common.gitlab-ci.yml").read_text(encoding="utf-8")
    assert 'gui-changes.json "${NETASCODE_YAML}"' in text
    assert yaml_delta.PEER_KEYS >= {"password_ref"}


def test_a_static_route_as_the_apic_stores_it_is_adopted():
    # Read live 2026-11-17 from a hand-made L3Out (pipeline 171): fromPfxLen / toPfxLen '0' and a next hop
    # whose preference is 'unspecified' are APIC defaults, not settings.
    node = BGP + "/lnodep-L101/rsnodeL3OutAtt-[topology/pod-1/node-101]"
    route = node + "/rt-[10.59.0.0/16]"
    sub = _subtree(BGP) + [
        ("ipRouteP", {"dn": route, "aggregate": "no", "descr": "", "fromPfxLen": "0", "ip": "10.59.0.0/16", "name": "",
                      "pref": "1", "rtCtrl": "", "toPfxLen": "0", "annotation": ""}),
        ("ipNexthopP", {"dn": route + "/nh-[172.16.59.2]", "descr": "", "name": "", "nhAddr": "172.16.59.2",
                        "pref": "unspecified", "type": "prefix", "annotation": ""})]
    entry, why = drift._l3out_rebuild(BGP, sub)
    assert why == ""
    assert entry["node_profiles"][0]["nodes"][0]["static_routes"] == [
        {"prefix": "10.59.0.0/16", "preference": 1, "next_hops": [{"ip": "172.16.59.2"}]}]
    sub[-2][1]["fromPfxLen"] = "8"
    assert "fromPfxLen is '8'" in drift._l3out_rebuild(BGP, sub)[1]
