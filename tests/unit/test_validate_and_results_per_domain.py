"""validate_nac.py and write_results.py, per domain.

Found 2026-11-17 (pipeline 152): both scripts only knew ACI's YAML. evpn_validate_nac
failed on every run ("missing the top-level 'apic' key"), and evpn_write_results read
`apic.tenants` from the EVPN file, so it never wrote a result, and it would have read
ACI's pyats_verify had it found any. Also: a run whose approval gate nobody approved
recorded every tenant as "failed"; it now records "not_applied".
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))
import validate_nac  # noqa: E402
import write_results  # noqa: E402

EVPN_FILE = ROOT / "platform" / "netascode" / "evpn" / "fabric.yaml"
ACI_FILE = ROOT / "platform" / "netascode" / "aci" / "tenants.yaml"


def _evpn() -> dict:
    return copy.deepcopy(yaml.safe_load(EVPN_FILE.read_text(encoding="utf-8")))


def _run(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "argv", ["validate_nac.py", *map(str, argv)])
    code = validate_nac.main()
    out = capsys.readouterr()
    return code, out.out, out.err


# --- validate_nac -----------------------------------------------------------------------

def test_the_committed_evpn_file_validates_as_evpn(monkeypatch, capsys):
    code, out, _ = _run(monkeypatch, capsys, EVPN_FILE, "vxlan_evpn")
    assert code == 0
    assert "4 device(s)" in out


def test_the_evpn_file_still_fails_the_aci_check(monkeypatch, capsys):
    """What pipeline 152 ran: the ACI check on the EVPN file. Still a failure, by design."""
    code, _, err = _run(monkeypatch, capsys, EVPN_FILE)
    assert code == 1
    assert "missing the top-level 'apic' key" in err


def test_the_aci_file_validates_as_aci_by_default_and_by_name(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, ACI_FILE)[0] == 0
    assert _run(monkeypatch, capsys, ACI_FILE, "cisco_aci")[0] == 0


def test_the_aci_file_is_not_an_evpn_file(monkeypatch, capsys):
    code, _, err = _run(monkeypatch, capsys, ACI_FILE, "vxlan_evpn")
    assert code == 1
    assert "missing the top-level 'fabric' key" in err


def test_an_unknown_domain_is_a_usage_error(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, ACI_FILE, "fortinet")[0] == 2


def test_validate_knows_exactly_the_domains_the_pipelines_name():
    names = set()
    for path in ("pipelines/aci.gitlab-ci.yml", "pipelines/evpn.gitlab-ci.yml"):
        names |= set(__import__("re").findall(r'POLICY_DOMAIN: "(\w+)"', (ROOT / path).read_text(encoding="utf-8")))
    assert names == set(validate_nac.CHECKS) == set(write_results.DOMAINS)


def _break(mutate) -> list[str]:
    data = _evpn()
    mutate(data["fabric"])
    return validate_nac.check_evpn(data)[0]


@pytest.mark.parametrize("mutate, expected", [
    (lambda f: f.update(devices=[]), "has no devices"),
    (lambda f: f.pop("devices"), "has no devices"),
    (lambda f: f["devices"][0].pop("name"), "missing 'name'"),
    (lambda f: f["devices"].append(dict(f["devices"][0])), "appears twice"),
    (lambda f: f["devices"][0].pop("bgp_asn"), "bgp_asn None is not an AS number"),
    (lambda f: f["devices"][0].update(bgp_asn="65001"), "is not an AS number"),
    (lambda f: f["devices"][0].update(bgp_asn=True), "is not an AS number"),
    (lambda f: f["devices"][0].update(role="router"), "role 'router' is not one of"),
    (lambda f: f["devices"][0]["bgp_peers"][0].update(peer_ip="10.1.1.300"), "is not an IP address"),
    (lambda f: f["devices"][0]["bgp_peers"][0].update(remote_asn=0), "remote_asn 0 is not an AS number"),
    (lambda f: f.update(tenants="t1"), "'fabric.tenants' is not a list"),
    (lambda f: f.update(tenants=[{"vrfs": []}]), "a tenant entry is missing 'name'"),
    (lambda f: f.update(tenants=[{"name": "t1", "vrfs": [{"name": "v1", "l3_vni": 0}]}]), "is not between 1 and"),
    (lambda f: f.update(tenants=[{"name": "t1", "bridge_domains": [{"name": "bd1", "vlan_id": 4095}]}]),
     "vlan_id 4095 is not between 1 and 4094"),
    (lambda f: f.update(tenants=[{"name": "t1", "vrfs": [{"name": "v1", "l3_vni": 50001}],
                                  "bridge_domains": [{"name": "bd1", "vlan_id": 10, "l2_vni": 50001}]}]),
     "VNI 50001 is already used by tenant t1 VRF v1"),
])
def test_each_broken_evpn_file_is_refused_with_its_reason(mutate, expected):
    problems = _break(mutate)
    assert any(expected in p for p in problems), problems


def test_a_full_evpn_file_with_tenants_validates():
    data = _evpn()
    data["fabric"]["tenants"] = [{"name": "t1", "vrfs": [{"name": "v1", "l3_vni": 50001}],
                                  "bridge_domains": [{"name": "bd1", "vlan_id": 10, "l2_vni": 10010,
                                                      "vrf": "v1", "gateway_ip": "10.0.10.1/24"}]}]
    assert validate_nac.check_evpn(data)[0] == []


def test_every_evpn_problem_is_reported_not_only_the_first():
    data = _evpn()
    data["fabric"]["devices"][0]["role"] = "router"
    data["fabric"]["devices"][1]["bgp_asn"] = -1
    assert len(validate_nac.check_evpn(data)[0]) == 2


# --- write_results: the status --------------------------------------------------------

ACI = write_results.DOMAINS["cisco_aci"]
EVPN = write_results.DOMAINS["vxlan_evpn"]


def _jobs(**status) -> list[dict]:
    return [{"name": name, "status": s} for name, s in status.items()]


@pytest.mark.parametrize("jobs, expected", [
    (_jobs(terraform_apply="success", pyats_verify="success"), "stable"),
    (_jobs(terraform_apply="success", pyats_verify="failed"), "failed"),
    (_jobs(terraform_apply="failed", pyats_verify="skipped"), "failed"),
    (_jobs(terraform_apply="success", ansible_owner_apply="failed", pyats_verify="skipped"), "failed"),
    (_jobs(validate_nac="failed", terraform_apply="skipped", pyats_verify="skipped"), "failed"),
    # nobody approved: nothing was applied (pipeline 152 recorded these as failed)
    (_jobs(terraform_apply="canceled", pyats_verify="skipped"), "not_applied"),
    (_jobs(terraform_apply="manual", pyats_verify="canceled"), "not_applied"),
    (None, "unknown"),
    (_jobs(generate_nac="success"), "unknown"),
])
def test_the_aci_result(jobs, expected):
    assert write_results.result_status(jobs, ACI["verify_job"], ACI["gate_job"]) == expected


def test_the_evpn_result_reads_evpn_jobs_not_acis():
    jobs = _jobs(pyats_verify="success", terraform_apply="success",
                 evpn_terraform_apply="canceled", evpn_pyats_verify="skipped")
    assert write_results.result_status(jobs, EVPN["verify_job"], EVPN["gate_job"]) == "not_applied"
    jobs = _jobs(evpn_terraform_apply="success", evpn_pyats_verify="success")
    assert write_results.result_status(jobs, EVPN["verify_job"], EVPN["gate_job"]) == "stable"


def test_the_gate_and_verify_jobs_exist_in_each_domains_pipeline():
    for domain, path in (("cisco_aci", "pipelines/aci.gitlab-ci.yml"), ("vxlan_evpn", "pipelines/evpn.gitlab-ci.yml")):
        jobs = yaml.load((ROOT / path).read_text(encoding="utf-8"), Loader=_RefLoader)
        assert write_results.DOMAINS[domain]["verify_job"] in jobs
        gate = jobs[write_results.DOMAINS[domain]["gate_job"]]
        assert gate.get("when") == "manual" or ".terraform_apply" in str(gate.get("extends"))


class _RefLoader(yaml.SafeLoader):
    pass


_RefLoader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))


# --- write_results: which tenants ------------------------------------------------------

class _FakeNautobot:
    def __init__(self, names):
        self.names = set(names)
        self.patched: list[str] = []
        self.looked_up: list[str] = []

    def __call__(self, method, path, body=None):
        if method == "GET":
            name = __import__("urllib.parse").parse.unquote(path.split("name=", 1)[1])
            self.looked_up.append(name)
            return {"results": [{"id": name, "name": name}] if name in self.names else []}
        self.patched.append(path.split("/")[-2])
        assert set(body["custom_fields"]) == {"last_pipeline_id", "last_pipeline_url", "last_validated_at",
                                              "validation_status"}
        return {}


def _write(monkeypatch, tmp_path, fake, data, *domain) -> None:
    f = tmp_path / "intent.yaml"
    f.write_text(yaml.safe_dump(data), encoding="utf-8")
    monkeypatch.setattr(write_results, "_nautobot_api", fake)
    monkeypatch.setattr(write_results, "_pipeline_jobs", lambda: _jobs(evpn_terraform_apply="success",
                                                                       evpn_pyats_verify="success"))
    monkeypatch.setattr(sys, "argv", ["write_results.py", str(f), *domain])
    assert write_results.main() == 0


def test_evpn_writes_to_its_evpn_tenants(monkeypatch, tmp_path):
    fake = _FakeNautobot({"EVPN:dc1", "ACI:dc1"})
    _write(monkeypatch, tmp_path, fake, {"fabric": {"devices": [], "tenants": [{"name": "dc1"}]}}, "vxlan_evpn")
    assert fake.patched == ["EVPN:dc1"]


def test_evpn_never_falls_back_to_a_bare_name_which_could_be_an_aci_tenant(monkeypatch, tmp_path):
    fake = _FakeNautobot({"dc1"})
    _write(monkeypatch, tmp_path, fake, {"fabric": {"tenants": [{"name": "dc1"}]}}, "vxlan_evpn")
    assert fake.patched == [] and fake.looked_up == ["EVPN:dc1"]


def test_aci_keeps_its_prefix_then_bare_name_lookup(monkeypatch, tmp_path):
    fake = _FakeNautobot({"ACI:sales", "web"})
    _write(monkeypatch, tmp_path, fake, {"apic": {"tenants": [{"name": "sales"}, {"name": "web"}]}})
    assert fake.patched == ["ACI:sales", "web"]


def test_an_evpn_file_written_as_aci_writes_nothing(monkeypatch, tmp_path):
    """The old behaviour of evpn_write_results: it read `apic.tenants` from the EVPN file."""
    fake = _FakeNautobot({"EVPN:dc1"})
    _write(monkeypatch, tmp_path, fake, {"fabric": {"tenants": [{"name": "dc1"}]}})
    assert fake.patched == []


# --- write_results: an older pipeline never overwrites a newer one's result (2026-12-03) --------
#
# Every Nautobot write starts a pipeline. Cancelling the older ones' gates after the newest was
# applied made each record `not_applied` over the newest's `stable`.

_DECLINED = dict(pyats_verify="skipped", terraform_apply="canceled")


def _write_as(monkeypatch, tmp_path, pipeline_id, recorded, jobs, exists=True) -> list[dict]:
    """Run write_results as pipeline `pipeline_id` on a tenant whose fields are `recorded`; the writes made."""
    written, f = [], tmp_path / "intent.yaml"
    f.write_text(yaml.safe_dump({"apic": {"tenants": [{"name": "sales"}]}}), encoding="utf-8")

    def api(method, path, body=None):
        if method == "GET":
            return {"results": [{"id": "t1", "name": "ACI:sales", "custom_fields": recorded}]}
        written.append(body["custom_fields"])
        return {}

    monkeypatch.setenv("CI_PIPELINE_ID", str(pipeline_id))
    monkeypatch.setattr(write_results, "_nautobot_api", api)
    monkeypatch.setattr(write_results, "_pipeline_jobs", lambda: _jobs(**jobs))
    monkeypatch.setattr(write_results, "_pipeline_exists", lambda pid: exists)
    monkeypatch.setattr(sys, "argv", ["write_results.py", str(f)])
    assert write_results.main() == 0
    return written


@pytest.mark.parametrize("jobs", [_DECLINED, dict(pyats_verify="skipped", terraform_apply="failed")],
                         ids=["declined", "stopped-as-superseded"])
def test_an_older_pipeline_leaves_a_newer_result_alone(monkeypatch, tmp_path, capsys, jobs):
    assert _write_as(monkeypatch, tmp_path, 366, {"last_pipeline_id": 370, "validation_status": "stable"}, jobs) == []
    assert "370" in capsys.readouterr().out


@pytest.mark.parametrize("recorded", [{"last_pipeline_id": 358}, {"last_pipeline_id": 366}, {"last_pipeline_id": None}, {}, None],
                         ids=["older", "itself", "none", "no-field", "no-fields"])
def test_a_result_is_written_when_no_newer_one_is_recorded(monkeypatch, tmp_path, recorded):
    written = _write_as(monkeypatch, tmp_path, 366, recorded, _DECLINED)
    assert [(w["last_pipeline_id"], w["validation_status"]) for w in written] == [(366, "not_applied")]


def test_an_applied_and_verified_run_is_always_recorded(monkeypatch, tmp_path):
    """370 was being applied while a newer pipeline was declined: what is on the APIC is 370's."""
    written = _write_as(monkeypatch, tmp_path, 370, {"last_pipeline_id": 375, "validation_status": "not_applied"},
                        dict(pyats_verify="success", terraform_apply="success"))
    assert [w["validation_status"] for w in written] == ["stable"]


def test_a_recorded_pipeline_this_gitlab_does_not_have_does_not_count(monkeypatch, tmp_path):
    """A rebuilt GitLab starts its numbering again: an old, higher number must not hide new results."""
    written = _write_as(monkeypatch, tmp_path, 3, {"last_pipeline_id": 370}, _DECLINED, exists=False)
    assert [w["last_pipeline_id"] for w in written] == [3]


def test_only_a_clear_404_means_the_pipeline_does_not_exist(monkeypatch):
    import urllib.error
    for k, v in (("CI_API_V4_URL", "http://gitlab/api/v4"), ("CI_PROJECT_ID", "1"), ("PIPELINE_STATUS_TOKEN", "t")):
        monkeypatch.setenv(k, v)

    def raising(code):
        def call(req):
            assert req.full_url == "http://gitlab/api/v4/projects/1/pipelines/370"
            raise urllib.error.HTTPError(req.full_url, code, "x", None, None)
        return call

    for code, expected in ((404, False), (401, True), (500, True)):
        monkeypatch.setattr(write_results, "_open_with_retries", raising(code))
        assert write_results._pipeline_exists(370) is expected, code
    monkeypatch.delenv("PIPELINE_STATUS_TOKEN")
    assert write_results._pipeline_exists(370) is True
