"""The scheduled dry run (ADR-023): plans only, never applies, and goes red when anything differs."""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))
import check_plan_replace as cpr  # noqa: E402
import scheduled_check as sc  # noqa: E402

CLEAN_PLAN = {"create": 0, "update": 0, "delete": 0, "replace": 0, "changes": [], "drift": [], "drift_informational": []}
CLEAN_PRUNE = {"prune": [], "foreign": [], "adopt": []}
CLEAN_GUI = {"version": 1, "changes": [], "summary": {"total": 0, "hand_made": 0, "adoptable": 0}}


def _findings(plan=CLEAN_PLAN, prune=CLEAN_PRUNE, gui=CLEAN_GUI):
    return sc.findings(plan, prune, gui)


def test_nothing_differs_means_no_finding():
    assert _findings() == []


def test_each_kind_of_difference_is_a_finding_in_plain_words():
    plan = {**CLEAN_PLAN, "update": 1, "changes": [{"address": 'aci_vrf.this["sales/V"]', "action": "update"}],
            "drift": ['aci_bridge_domain.this["sales/B"]']}
    prune = {"prune": [{"class": "fvSubnet", "dn": "uni/tn-sales/BD-B/subnet-[10.0.0.1/24]"}],
             "foreign": [{"class": "fvAEPg", "dn": "uni/tn-sales/ap-A/epg-Hand"}],
             "adopt": [{"class": "fvSubnet", "dn": "uni/tn-sales/BD-B/subnet-[10.0.1.1/24]"}]}
    gui = {"changes": [
        {"kind": "changed", "dn": "uni/tn-sales/ap-A/epg-E", "changed_side": "apic", "description": "descr differs"},
        {"kind": "changed", "dn": "uni/tn-sales/ap-A/epg-F", "changed_side": "nautobot", "description": "pending"}],
        "summary": {"total": 2, "hand_made": 1, "adoptable": 1}}
    text = "\n".join(_findings(plan, prune, gui))
    for expected in ('aci_vrf.this["sales/V"]', "changed outside Terraform", "epg-Hand", "made by hand",
                     "epg-E", "not applied yet", "epg-F", "would be DELETED", "subnet-[10.0.0.1/24]", "owner label"):
        assert expected in text, expected


def test_a_missing_or_unreadable_input_is_a_finding_never_a_pass(tmp_path):
    good = tmp_path / "ok.json"
    good.write_text(json.dumps(CLEAN_PLAN))
    out = io.StringIO()
    with redirect_stdout(out):
        code = sc.main(["x", str(good), str(tmp_path / "missing.json"), str(good)])
    assert code == 1 and "could not be read" in out.getvalue()


def test_exit_code_is_red_only_when_something_differs(tmp_path):
    files = []
    for name, body in (("p", CLEAN_PLAN), ("r", CLEAN_PRUNE), ("g", CLEAN_GUI)):
        f = tmp_path / f"{name}.json"
        f.write_text(json.dumps(body))
        files.append(str(f))
    out = io.StringIO()
    with redirect_stdout(out):
        assert sc.main(["x", *files]) == 0
    assert "matches Nautobot" in out.getvalue()
    Path(files[1]).write_text(json.dumps({**CLEAN_PRUNE, "foreign": [{"class": "fvAEPg", "dn": "uni/tn-s/ap-A/epg-H"}]}))
    with redirect_stdout(io.StringIO()):
        assert sc.main(["x", *files]) == 1


# ---- the plan summary the check reads: addresses and actions only ----


def test_plan_summary_holds_addresses_and_actions_and_no_values(tmp_path):
    plan = {"format_version": "1.2", "variables": {"aci_password": {"value": "S3CRET"}},
            "resource_changes": [
                {"address": "a.create", "change": {"actions": ["create"], "after": {"password": "S3CRET"}}},
                {"address": "a.update", "change": {"actions": ["update"]}},
                {"address": "a.delete", "change": {"actions": ["delete"]}},
                {"address": "a.replace", "change": {"actions": ["delete", "create"]}},
                {"address": "a.same", "change": {"actions": ["no-op"]}},
                {"address": "a.read", "change": {"actions": ["read"]}}],
            "resource_drift": [{"address": "a.drifted", "change": {"actions": ["update"], "after": {"x": "S3CRET"}}}]}
    summary = cpr.summarise(plan)
    assert summary == {"create": 1, "update": 1, "delete": 1, "replace": 1,
                       "changes": [{"address": "a.create", "action": "create"}, {"address": "a.update", "action": "update"},
                                   {"address": "a.delete", "action": "delete"}, {"address": "a.replace", "action": "replace"}],
                       "drift": [], "drift_informational": ["a.drifted"]}
    out = tmp_path / "plan-summary.json"
    with redirect_stdout(io.StringIO()):
        code = cpr.main(["x", "--summary", str(out)], stdin=io.StringIO(json.dumps(plan)), env={})
    assert code == 1, "the replace still stops the job"
    assert json.loads(out.read_text()) == summary and "S3CRET" not in out.read_text()


# ---- wiring: a scheduled pipeline plans and reports; it can never apply ----


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))


def _load(name):
    return yaml.load((ROOT / "pipelines" / name).read_text(encoding="utf-8"), Loader=_Loader)


ACI, EVPN, COMMON = _load("aci.gitlab-ci.yml"), _load("evpn.gitlab-ci.yml"), _load("includes/common.gitlab-ci.yml")
SKIP = [".skip_on_schedule", "rules"]
PLANNING = {"generate_nac", "validate_nac", "policy_check", "owner_split", "terraform_plan", "ansible_owner_plan"}


def _jobs(doc):
    return {k: v for k, v in doc.items() if isinstance(v, dict) and not k.startswith(".")
            and k not in ("variables", "include", "workflow", "default")}



# ---- drift the plan would revert vs. values the APIC filled in (2026-11-24) ----
# Scheduled pipeline 256, the first nightly run after a full apply on a factory-reset APIC, went red on
# 8 drifted addresses while the plan said "No changes": bridge-domain pc_tag / segment / scope (IDs the
# APIC assigns after creation), relations the APIC or the Ansible owner fills in, and null read back as [].


def _drift(address, actions=("update",)):
    return {"address": address, "change": {"actions": list(actions), "after": {"pc_tag": "32771"}}}


def test_drift_the_plan_leaves_alone_is_informational():
    plan = {"format_version": "1.2",
            "resource_changes": [{"address": 'aci_bridge_domain.this["sales/B"]', "change": {"actions": ["no-op"]}}],
            "resource_drift": [_drift('aci_bridge_domain.this["sales/B"]')]}
    summary = cpr.summarise(plan)
    assert summary["drift"] == [] and summary["drift_informational"] == ['aci_bridge_domain.this["sales/B"]']


def test_drift_the_plan_reverts_or_recreates_still_counts():
    plan = {"format_version": "1.2",
            "resource_changes": [{"address": "a.edited", "change": {"actions": ["update"]}},
                                 {"address": "a.deleted_by_hand", "change": {"actions": ["create"]}}],
            "resource_drift": [_drift("a.edited"), _drift("a.deleted_by_hand", ("delete",))]}
    summary = cpr.summarise(plan)
    assert summary["drift"] == ["a.edited", "a.deleted_by_hand"] and summary["drift_informational"] == []


def test_informational_drift_alone_keeps_the_scheduled_check_green(tmp_path):
    files = []
    plan = {**CLEAN_PLAN, "drift_informational": ['aci_bridge_domain.this["sales/B"]']}
    for name, body in (("p", plan), ("r", CLEAN_PRUNE), ("g", CLEAN_GUI)):
        f = tmp_path / f"{name}.json"
        f.write_text(json.dumps(body))
        files.append(str(f))
    out = io.StringIO()
    with redirect_stdout(out):
        assert sc.main(["x", *files]) == 0
    assert "matches Nautobot" in out.getvalue() and 'aci_bridge_domain.this["sales/B"]' in out.getvalue()
    assert _findings(plan) == []


def test_the_skip_rule_keeps_a_job_out_of_scheduled_pipelines_only():
    # Both sources: a domain runs as a child pipeline, whose own source is "parent_pipeline".
    assert COMMON[".skip_on_schedule"]["rules"] == [
        {"if": '$CI_PIPELINE_SOURCE != "schedule" && $UPSTREAM_PIPELINE_SOURCE != "schedule"'}], (
        "no `when` in the rule: the job keeps its own (manual, always, on_success)")


def test_no_job_that_changes_anything_exists_in_a_scheduled_pipeline():
    jobs = _jobs(ACI)
    for name, job in jobs.items():
        if name in PLANNING:
            assert "rules" not in job, f"{name} must run on a schedule"
        elif name == "scheduled_drift_check":
            assert job["rules"] == [
                {"if": '$CI_PIPELINE_SOURCE == "schedule" || $UPSTREAM_PIPELINE_SOURCE == "schedule"'}]
        else:
            assert job.get("rules") == SKIP, f"{name} would run (or wait at a gate) in a scheduled pipeline"
    assert {"terraform_apply", "ansible_owner_apply", "ansible_configure", "write_results"} <= set(jobs)


def test_the_scheduled_run_is_for_aci_only():
    for name, job in _jobs(EVPN).items():
        assert job.get("rules") == SKIP, f"{name} would run in the ACI scheduled dry run"


def test_the_check_reads_both_plans_from_this_pipeline():
    job = _jobs(ACI)["scheduled_drift_check"]
    assert set(job["needs"]) == {"terraform_plan", "ansible_owner_plan", "generate_nac"}
    assert any("scheduled_check.py" in line for line in COMMON[".scheduled_drift_check"]["script"])
    paths = COMMON[".terraform_plan"]["artifacts"]["paths"]
    assert "${TERRAFORM_DIR}/plan-summary.json" in paths
    line = next(l for l in COMMON[".terraform_plan"]["script"] if isinstance(l, str) and "check_plan_replace.py" in l)
    assert "--summary plan-summary.json" in line
