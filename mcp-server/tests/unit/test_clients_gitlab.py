"""Parsers behind get_pipeline_report -- no GitLab needed.

The fault-check fixture is the real verify_apic_faults trace of pipeline 60
(job 1003, 2026-10-15), timestamps and stream markers included, because the
parser's whole job is coping with that framing. Its point: terraform_apply
reported 116 resources added and APIC still marked the L4-L7 device invalid.
"""
from __future__ import annotations

from mcp_server.clients.gitlab import clean_trace, parse_fault_check, parse_terraform

_FAULT_TRACE = """\
2026-10-15T11:57:38.414020Z 01E FAIL: this deployment introduced 2 new fault(s) under managed tenant(s) ['sales'] + 9 non-tenant object(s):
2026-10-15T11:57:38.414036Z 01E   [minor (soaking)] F0764  uni/tn-sales/lDevVip-FW/fault-F0764
2026-10-15T11:57:38.414036Z 01E       L4-L7 Devices configuration FW for tenant sales is invalid.
2026-10-15T11:57:38.414041Z 01E   [minor (soaking)] F1690  uni/tn-sales/lDevVip-FW/vnsConfIssue-missing-cdev/fault-F1690
2026-10-15T11:57:38.414041Z 01E       Configuration is invalid due to No device found in cluster.
2026-10-15T11:57:38.414041Z 01E
2026-10-15T11:57:38.414042Z 01E Terraform reported success, so these objects exist -- but APIC considers them invalid and will not deploy them. Treat this as a failed deployment, not a warning.
2026-10-15T11:57:40.840378Z 00O ERROR: Job failed: exit code 1
"""


def test_clean_trace_strips_timestamp_stream_marker_and_colour():
    lines = clean_trace("2026-10-15T11:56:33.092548Z 01O \x1b[32mApply complete!\x1b[0m\n")
    assert lines == ["Apply complete!"]


def test_fault_check_reports_every_new_fault_with_its_description():
    result = parse_fault_check(clean_trace(_FAULT_TRACE))

    assert result["status"] == "new_faults"
    assert [f["code"] for f in result["faults"]] == ["F0764", "F1690"]
    first = result["faults"][0]
    assert first == {
        "severity": "minor",
        "lc": "soaking",
        "code": "F0764",
        "dn": "uni/tn-sales/lDevVip-FW/fault-F0764",
        "descr": "L4-L7 Devices configuration FW for tenant sales is invalid.",
    }


def test_fault_check_clean_run():
    lines = ["OK: no new configuration faults under managed tenant(s) ['sales'] + 9 non-tenant object(s) (12 before, 12 now)"]
    result = parse_fault_check(lines)
    assert result["status"] == "clean"
    assert result["faults"] == []
    assert "['sales']" in result["detail"]


def test_fault_check_unreachable_apic_is_unverifiable_not_clean():
    """The script fails closed when it cannot reach APIC; reading that as
    'clean' would turn an unverified fabric into a verified one."""
    result = parse_fault_check(["FAIL (fail-closed): could not reach APIC at https://172.30.46.103: timed out"])
    assert result["status"] == "unverifiable"
    assert "timed out" in result["detail"]


def test_unrecognised_output_is_never_reported_as_clean():
    assert parse_fault_check(["something the script never printed"])["status"] == "unrecognised"


def test_terraform_plan_and_apply_summaries():
    plan = parse_terraform(["Plan: 3 to add, 1 to change, 2 to destroy."])
    assert plan["plan"] == {"add": 3, "change": 1, "destroy": 2}

    apply = parse_terraform(clean_trace(
        "2026-10-15T11:56:33.092548Z 01O Apply complete! Resources: 116 added, 0 changed, 0 destroyed.\n"
    ))
    assert apply["apply"] == {"added": 116, "changed": 0, "destroyed": 0}


def test_terraform_no_changes_is_a_zero_plan():
    result = parse_terraform(["No changes. Your infrastructure matches the configuration."])
    assert result["plan"] == {"add": 0, "change": 0, "destroy": 0}


def test_terraform_errors_are_collected_but_python_exception_names_are_not():
    result = parse_terraform([
        "│ Error: Creation of rest request failed",
        "urllib.error.URLError: <urlopen error timed out>",
        "Error: Invalid reference",
    ])
    assert result["errors"] == ["Creation of rest request failed", "Invalid reference"]


# ---- trigger_pipeline: the trigger URL holds a token and must never leak ----


class _Resp:
    def __init__(self, status=201, body=None):
        self.status_code, self._body = status, body or {"id": 100, "status": "created", "ref": "work",
                                                        "web_url": "http://gl/p/100", "sha": "abc"}

    def json(self):
        return self._body


def _trigger_client():
    from mcp_server.clients.gitlab import GitLabClient
    return GitLabClient("http://gl:8929", "read-token", "1")


_URL = "http://gl:8929/api/v4/projects/1/trigger/pipeline?token=SECRET"


def test_trigger_pipeline_posts_the_ref_and_variables(monkeypatch):
    import mcp_server.clients.gitlab as mod
    sent = {}
    monkeypatch.setattr(mod.requests, "post", lambda url, json, timeout: sent.update(url=url, json=json) or _Resp())
    result = _trigger_client().trigger_pipeline(_URL, "work", {"A": "b"})
    assert sent == {"url": _URL, "json": {"ref": "work", "variables": {"A": "b"}}}
    assert result == {"id": 100, "status": "created", "ref": "work", "web_url": "http://gl/p/100", "sha": "abc"}


def test_trigger_pipeline_refuses_a_url_that_is_not_this_projects_trigger(monkeypatch):
    import pytest
    import mcp_server.clients.gitlab as mod
    from mcp_server.errors import GitLabError
    monkeypatch.setattr(mod.requests, "post", lambda *a, **k: 1 / 0)
    for url in ("http://evil.example/api/v4/projects/1/trigger/pipeline?token=SECRET",
                "http://gl:8929/api/v4/projects/2/trigger/pipeline?token=SECRET",
                "http://gl:8929/api/v4/projects/1/pipeline?token=SECRET",
                "http://gl:8929/api/v4/projects/1/trigger/pipeline"):
        with pytest.raises(GitLabError) as exc:
            _trigger_client().trigger_pipeline(url, "work", {})
        assert "SECRET" not in str(exc.value)


def test_trigger_pipeline_errors_never_show_the_token(monkeypatch):
    import pytest
    import mcp_server.clients.gitlab as mod
    from mcp_server.errors import GitLabError

    def boom(url, json, timeout):
        raise RuntimeError(f"connection to {url} failed")

    for post in (boom, lambda url, json, timeout: _Resp(status=404, body={"message": f"bad {url}"})):
        monkeypatch.setattr(mod.requests, "post", post)
        with pytest.raises(GitLabError) as exc:
            _trigger_client().trigger_pipeline(_URL, "work", {})
        assert "SECRET" not in str(exc.value)


# --- one child pipeline per domain (2026-11-17) ---------------------------------------
#
# Every run is now a parent that holds only trigger jobs ("aci", "evpn"); the jobs, the
# approval gate and the meaningful status are in the child. GitLab 17's pipeline list
# leaves children out, and a parent stays "running" while its child waits at the gate.

class _Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeGitLabApi:
    """Pipelines, newest first:
    105  [skip ci] commit, skipped
    104  parent of 107 (evpn, failed) and 106 (aci, manual)
    101  parent of 102 (aci, success)
    90   a pipeline from before the split, holding both domains' jobs
    Children are not in the listing, as in GitLab 17.2."""

    PIPELINES = {105: "skipped", 104: "running", 101: "success", 90: "failed",
                 107: "failed", 106: "manual", 102: "success"}
    LISTED = [105, 104, 101, 90]
    CHILDREN = {104: [("evpn", 107), ("aci", 106)], 101: [("aci", 102)]}
    JOBS = {106: ["generate_nac", "terraform_apply"], 107: ["evpn_validate_nac"], 102: ["generate_nac"],
            90: ["generate_nac", "evpn_generate_nac"]}

    def __init__(self):
        self.projects = _Obj(get=lambda _id: self._project())

    def _pipeline(self, pid):
        return _Obj(id=pid, status=self.PIPELINES[pid], web_url=f"u/{pid}", ref="work", sha=f"s{pid}")

    def _project(self):
        api = self

        def get(pid, lazy=False):
            p = api._pipeline(pid)
            p.bridges = _Obj(list=lambda get_all=True: [
                _Obj(name=dom, downstream_pipeline={"id": c, "status": api.PIPELINES[c], "web_url": f"u/{c}",
                                                    "ref": "work", "sha": f"s{c}"})
                for dom, c in api.CHILDREN.get(pid, [])])
            p.jobs = _Obj(list=lambda get_all=True: [
                _Obj(id=pid * 10 + i, name=n, stage="s", status="success", web_url="j")
                for i, n in enumerate(api.JOBS.get(pid, []))])
            return p

        return _Obj(pipelines=_Obj(
            list=lambda **kw: [self._pipeline(p) for p in self.LISTED][:kw.get("per_page", 20)], get=get))


def _split_client():
    from mcp_server.clients.gitlab import GitLabClient
    client = GitLabClient("http://gl:8929", "read-token", "1")
    client._gl = _FakeGitLabApi()
    return client


def test_runs_are_the_child_pipelines_and_pre_split_pipelines_newest_first():
    runs = _split_client().recent_run_pipelines()
    assert [(r["id"], r["domain"], r["status"]) for r in runs] == [
        (107, "evpn", "failed"), (106, "aci", "manual"), (102, "aci", "success"), (90, None, "failed")]
    assert runs[1]["parent_id"] == 104


def test_aci_runs_leave_out_evpn_children_but_keep_pre_split_pipelines():
    assert [r["id"] for r in _split_client().recent_run_pipelines(domain="aci")] == [106, 102, 90]
    assert [r["id"] for r in _split_client().recent_run_pipelines(domain="evpn")] == [107, 90]


def test_the_latest_aci_run_is_not_a_newer_evpn_run():
    client = _split_client()
    assert client.latest_run_pipeline()["id"] == 107
    latest = client.latest_run_pipeline(domain="aci")
    assert (latest["id"], latest["status"]) == (106, "manual"), "the child's status, not the parent's 'running'"


def test_a_parent_id_resolves_to_its_domains_child():
    client = _split_client()
    assert client.pipeline(104, domain="aci")["id"] == 106
    assert client.pipeline(104, domain="evpn")["id"] == 107
    assert client.pipeline(101, domain="evpn") is None, "this run started no EVPN pipeline"
    assert client.pipeline(104)["id"] == 104
    assert client.pipeline(106, domain="aci")["id"] == 106, "a child id is its own run"
    assert client.pipeline(90, domain="aci")["id"] == 90, "a pre-split pipeline is its own run"


def test_a_parents_jobs_are_its_childrens_jobs():
    client = _split_client()
    assert {j["name"] for j in client.pipeline_jobs(104)} == {"generate_nac", "terraform_apply", "evpn_validate_nac"}
    assert {j["name"] for j in client.pipeline_jobs(106)} == {"generate_nac", "terraform_apply"}
    assert {j["name"] for j in client.pipeline_jobs(90)} == {"generate_nac", "evpn_generate_nac"}
