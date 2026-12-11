"""apic_readback.py: after an apply, read every object the platform deployed back from the APIC.

The read-back is what lets the AI agent check a document's "Configuration on the APIC" table
(the NIPs' Section 8.1) against the APIC itself, without the MCP server ever holding an APIC
login: the pipeline reads, writes apic-readback.json, and the agent reads that artifact.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platform" / "workflows" / "scripts"))

import apic_readback as rb  # noqa: E402

# --- the Terraform half of the DN list --------------------------------------------------

_STATE = {"values": {"root_module": {
    "resources": [
        {"address": 'aci_tenant.this["sales"]', "mode": "managed", "type": "aci_tenant",
         "values": {"id": "uni/tn-sales", "name": "sales"}},
        {"address": "data.aci_tenant.common", "mode": "data", "type": "aci_tenant", "values": {"id": "uni/tn-common"}},
        {"address": 'aci_snmp_community.this["ref1"]', "mode": "managed", "type": "aci_snmp_community",
         "values": {"id": "uni/fabric/snmppol-default/community-s3cretString"}},
        {"address": "terraform_data.x", "mode": "managed", "type": "terraform_data", "values": {"id": "abc-123"}},
    ],
    "child_modules": [{"resources": [
        {"address": "module.m.aci_rest_managed.rr", "mode": "managed", "type": "aci_rest_managed",
         "values": {"id": "uni/fabric/bgpInstP-default"}},
        {"address": "module.m.aci_fabric_node_member.n", "mode": "managed", "type": "aci_fabric_node_member",
         "values": {"id": "uni/controller/nodeidentpol/nodep-TEP-1-101"}},
    ]}],
}}}


def test_terraform_dns_lists_managed_aci_objects_from_the_state():
    dns = rb.terraform_dns(_STATE)
    assert {d["dn"] for d in dns} == {"uni/tn-sales", "uni/fabric/bgpInstP-default",
                                      "uni/controller/nodeidentpol/nodep-TEP-1-101"}
    assert all(d["owner"] == "terraform" and d["source"] for d in dns)


def test_terraform_dns_never_lists_an_snmp_community():
    """Its DN contains the community string, a secret."""
    assert not any("community" in d["dn"] for d in rb.terraform_dns(_STATE))


def test_terraform_dns_skips_data_sources_and_non_dn_ids():
    sources = {d["source"] for d in rb.terraform_dns(_STATE)}
    assert "data.aci_tenant.common" not in sources and "terraform_data.x" not in sources


# --- building the read-back ----------------------------------------------------------------

def _mo(cls, attrs, children=()):
    return {cls: {"attributes": attrs, "children": list(children)}}


_EPG = _mo("fvAEPg", {"dn": "uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG", "name": "Web_EPG", "annotation":
                      "orchestrator:ansible", "status": "", "modTs": "2026-11-20T13:00:00", "uid": "15374",
                      "childAction": "", "descr": "", "pcEnfPref": "unenforced"}, [
    _mo("fvRsBd", {"rn": "rsbd", "tnFvBDName": "Presales_BD", "state": "formed", "modTs": "x"}),
    _mo("fvRsCons", {"rn": "rscons-WebServices_Ct", "tnVzBrCPName": "WebServices_Ct", "state": "formed"}),
    _mo("fvRsPathAtt", {"rn": "rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/5]]", "encap": "vlan-11"}),
    _mo("faultInst", {"rn": "fault-F0467", "code": "F0467", "severity": "minor", "descr": "Configuration failed",
                      "lc": "raised", "dn": "ignored"}),
    _mo("healthInst", {"rn": "health", "cur": "100"}),
    _mo("fvRtProv", {"rn": "rtprov-x"}),
    _mo("tagAnnotation", {"rn": "annotationKey-x"}),
])


class FakeApic:
    def __init__(self, objects, fail=()):
        self.objects, self.fail, self.calls = objects, set(fail), []

    def get(self, path):
        self.calls.append(path)
        dn = path[len("mo/"):].split(".json")[0]
        if dn in self.fail:
            raise rb.ApicError(f"APIC rejected GET {path}: boom")
        return [self.objects[dn]] if dn in self.objects else []


def test_an_object_is_read_with_its_settings_relations_and_faults():
    apic = FakeApic({"uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG": _EPG})
    (o,) = rb.read_back(apic, [{"dn": "uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG", "owner": "ansible",
                                "source": "declared"}])["objects"]
    assert o["found"] is True and o["class"] == "fvAEPg"
    assert o["attributes"] == {"name": "Web_EPG", "annotation": "orchestrator:ansible", "pcEnfPref": "unenforced"}
    assert {c["class"]: c["attributes"] for c in o["children"]} == {
        "fvRsBd": {"rn": "rsbd", "tnFvBDName": "Presales_BD", "state": "formed"},
        "fvRsCons": {"rn": "rscons-WebServices_Ct", "tnVzBrCPName": "WebServices_Ct", "state": "formed"},
        "fvRsPathAtt": {"rn": "rspathAtt-[topology/pod-1/paths-101/pathep-[eth1/5]]", "encap": "vlan-11"},
    }
    assert o["faults"] == [{"code": "F0467", "severity": "minor", "descr": "Configuration failed", "lc": "raised"}]


class ApicHidingFaults(FakeApic):
    """The real APIC (6.2(1g), measured 2026-12-11): `rsp-subtree=children` leaves out faultInst
    children; they come back only with `rsp-subtree-include=faults`."""

    def get(self, path):
        rows = super().get(path)
        if "rsp-subtree-include=faults" in path:
            return rows
        return [{cls: {**body, "children": [c for c in body.get("children", [])
                                             if next(iter(c)) not in ("faultInst", "faultDelegate")]}}
                for row in rows for cls, body in row.items()]


def test_the_object_is_read_with_its_faults_included_explicitly():
    # Pipeline 448 (2026-12-11): F0749 on Leaf201-202_vPC was raised, yet the read-back of all 199
    # objects carried no fault at all, so `nip_demo.py verify` reported "no faults" for that object.
    apic = ApicHidingFaults({"uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG": _EPG})
    (o,) = rb.read_back(apic, [{"dn": "uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG", "owner": "ansible",
                                "source": "declared"}])["objects"]
    assert [f["code"] for f in o.get("faults", [])] == ["F0467"]
    assert {c["class"] for c in o["children"]} == {"fvRsBd", "fvRsCons", "fvRsPathAtt"}


def test_a_declared_object_the_apic_does_not_have_is_reported_missing():
    result = rb.read_back(FakeApic({}), [{"dn": "uni/tn-sales/BD-Gone_BD", "owner": "terraform", "source": "a"}])
    assert result["objects"][0]["found"] is False
    assert result["summary"]["missing"] == 1 and result["summary"]["found"] == 0


def test_an_apic_error_on_one_object_is_recorded_not_fatal():
    apic = FakeApic({"uni/tn-sales": _mo("fvTenant", {"dn": "uni/tn-sales", "name": "sales"})},
                    fail={"uni/tn-sales/BD-X"})
    result = rb.read_back(apic, [{"dn": "uni/tn-sales/BD-X", "owner": "terraform", "source": "a"},
                                 {"dn": "uni/tn-sales", "owner": "terraform", "source": "b"}])
    by_dn = {o["dn"]: o for o in result["objects"]}
    assert by_dn["uni/tn-sales/BD-X"]["found"] is None and "boom" in by_dn["uni/tn-sales/BD-X"]["error"]
    assert by_dn["uni/tn-sales"]["found"] is True
    assert result["summary"]["unreadable"] == 1


def test_each_object_is_read_once_even_when_both_lists_name_it():
    apic = FakeApic({"uni/tn-sales": _mo("fvTenant", {"dn": "uni/tn-sales", "name": "sales"})})
    result = rb.read_back(apic, [{"dn": "uni/tn-sales", "owner": "terraform", "source": "a"},
                                 {"dn": "uni/tn-sales", "owner": "ansible", "source": "declared"}])
    assert len(result["objects"]) == 1 and len(apic.calls) == 1


def test_a_child_that_is_read_on_its_own_is_not_repeated_under_its_parent():
    bd = _mo("fvBD", {"dn": "uni/tn-sales/BD-Presales_BD", "name": "Presales_BD"}, [
        _mo("fvSubnet", {"rn": "subnet-[10.0.1.254/24]", "ip": "10.0.1.254/24"}),
        _mo("fvRsCtx", {"rn": "rsctx", "tnFvCtxName": "Presales_VRF"})])
    subnet = _mo("fvSubnet", {"dn": "uni/tn-sales/BD-Presales_BD/subnet-[10.0.1.254/24]", "ip": "10.0.1.254/24"})
    apic = FakeApic({"uni/tn-sales/BD-Presales_BD": bd, "uni/tn-sales/BD-Presales_BD/subnet-[10.0.1.254/24]": subnet})
    result = rb.read_back(apic, [{"dn": "uni/tn-sales/BD-Presales_BD", "owner": "terraform", "source": "a"},
                                 {"dn": "uni/tn-sales/BD-Presales_BD/subnet-[10.0.1.254/24]", "owner": "ansible",
                                  "source": "declared"}])
    bd_out = next(o for o in result["objects"] if o["class"] == "fvBD")
    assert [c["class"] for c in bd_out["children"]] == ["fvRsCtx"]


def test_a_settings_child_of_a_child_is_read_one_level_deeper():
    """The BGP route reflector's node (bgpRRNodePEp) sits under bgpRRP, not under the policy."""
    pol = _mo("bgpInstPol", {"dn": "uni/fabric/bgpInstP-default", "name": "default"}, [
        _mo("bgpRRP", {"rn": "rr"}), _mo("bgpAsP", {"rn": "as", "asn": "65001"})])
    rr = _mo("bgpRRP", {"dn": "uni/fabric/bgpInstP-default/rr"}, [
        _mo("bgpRRNodePEp", {"rn": "node-1001", "id": "1001", "podId": "1"})])
    apic = FakeApic({"uni/fabric/bgpInstP-default": pol, "uni/fabric/bgpInstP-default/rr": rr})
    (o,) = rb.read_back(apic, [{"dn": "uni/fabric/bgpInstP-default", "owner": "terraform", "source": "a"}])["objects"]
    rrp = next(c for c in o["children"] if c["class"] == "bgpRRP")
    assert rrp["children"] == [{"class": "bgpRRNodePEp", "attributes": {"rn": "node-1001", "id": "1001", "podId": "1"}}]


def test_secrets_are_masked_wherever_they_appear():
    obj = _mo("fvTenant", {"dn": "uni/tn-sales", "name": "sales", "descr": "pw is hunter2hunter2"})
    result = rb.read_back(FakeApic({"uni/tn-sales": obj}),
                          [{"dn": "uni/tn-sales", "owner": "terraform", "source": "a"}])
    text = rb.dumps(result, secrets=["hunter2hunter2"])
    assert "hunter2hunter2" not in text and "(hidden)" in text


def test_owners_are_counted_and_objects_sorted_by_dn():
    apic = FakeApic({"uni/tn-b": _mo("fvTenant", {"dn": "uni/tn-b"}), "uni/tn-a": _mo("fvTenant", {"dn": "uni/tn-a"})})
    result = rb.read_back(apic, [{"dn": "uni/tn-b", "owner": "terraform", "source": "x"},
                                 {"dn": "uni/tn-a", "owner": "ansible", "source": "declared"}])
    assert [o["dn"] for o in result["objects"]] == ["uni/tn-a", "uni/tn-b"]
    assert result["summary"]["by_owner"] == {"ansible": 1, "terraform": 1}


def test_main_reads_both_lists_and_writes_the_report(tmp_path, monkeypatch, capsys):
    desired = tmp_path / "ansible-desired.yaml"
    desired.write_text("executor_objects:\n  - uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG\n", encoding="utf-8")
    tf = tmp_path / "terraform-dns.json"
    tf.write_text(json.dumps([{"dn": "uni/tn-sales", "owner": "terraform", "source": 'aci_tenant.this["sales"]'}]))
    out = tmp_path / "apic-readback.json"
    apic = FakeApic({"uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG": _EPG,
                     "uni/tn-sales": _mo("fvTenant", {"dn": "uni/tn-sales", "name": "sales"})})
    monkeypatch.setattr(rb, "_apic_from_env", lambda: apic)
    assert rb.main(["apic_readback.py", "read", str(desired), str(tf), str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["summary"]["objects"] == 2 and report["summary"]["missing"] == 0
    assert "2 object(s)" in capsys.readouterr().out


def test_main_still_reports_ansible_objects_when_the_terraform_list_is_missing(tmp_path, monkeypatch):
    desired = tmp_path / "ansible-desired.yaml"
    desired.write_text("executor_objects:\n  - uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG\n", encoding="utf-8")
    out = tmp_path / "apic-readback.json"
    monkeypatch.setattr(rb, "_apic_from_env", lambda: FakeApic({"uni/tn-sales/ap-eCommerce_AP/epg-Web_EPG": _EPG}))
    assert rb.main(["apic_readback.py", "read", str(desired), str(tmp_path / "absent.json"), str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["summary"]["objects"] == 1 and "terraform" in report["warning"]


def test_main_terraform_dns_reads_the_state_from_stdin(monkeypatch, capsys):
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_STATE)))
    assert rb.main(["apic_readback.py", "terraform-dns"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 3


def test_main_terraform_dns_fails_on_empty_input(monkeypatch):
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert rb.main(["apic_readback.py", "terraform-dns"]) == 1


@pytest.mark.parametrize("cls,noise", [("faultInst", True), ("faultDelegate", True), ("healthInst", True),
                                       ("fvRtBd", True), ("infraRtAttEntP", True), ("tagAnnotation", True),
                                       ("aaaRbacAnnotation", True), ("fvRsBd", False), ("bgpAsP", False),
                                       ("fvnsEncapBlk", False), ("infraPortBlk", False)])
def test_noise_classes(cls, noise):
    assert rb.is_noise(cls) is noise


# --- pipeline wiring ------------------------------------------------------------------------

def _pipeline():
    import yaml

    class _Loader(yaml.SafeLoader):
        pass
    _Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))
    repo = Path(__file__).resolve().parents[2]
    load = lambda p: yaml.load((repo / p).read_text(encoding="utf-8"), Loader=_Loader)  # noqa: E731
    return load("pipelines/includes/common.gitlab-ci.yml"), load("pipelines/aci.gitlab-ci.yml")


def test_the_apply_job_lists_the_terraform_dns_after_the_apply_and_never_fails_on_it():
    common, _ = _pipeline()
    script = [s for s in common[".terraform_apply"]["script"] if isinstance(s, str)]
    apply = next(i for i, s in enumerate(script) if "terraform apply" in s)
    dns = next(i for i, s in enumerate(script) if "apic_readback.py" in s)
    assert apply < dns and "|| echo" in script[dns]
    assert "terraform-dns.json" in common[".terraform_apply"]["artifacts"]["paths"]


def test_the_readback_runs_after_both_writers_and_publishes_its_report():
    common, aci = _pipeline()
    needs = {n["job"] if isinstance(n, dict) else n for n in aci["apic_readback"]["needs"]}
    assert {"terraform_apply", "ansible_owner_apply", "owner_split"} <= needs
    assert common[".apic_readback"]["allow_failure"] is True
    assert "apic-readback.json" in common[".apic_readback"]["artifacts"]["paths"]
