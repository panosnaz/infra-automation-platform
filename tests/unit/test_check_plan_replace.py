"""The plan job stops a Terraform delete-and-recreate nobody asked for (ADR-023, replace check)."""
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))
import check_plan_replace as cpr  # noqa: E402


def _plan(*changes):
    return {"format_version": "1.2", "resource_changes": [
        {"address": address, "change": {"actions": list(actions)}} for address, actions in changes]}


BD = 'aci_bridge_domain.this["sales/Backup_BD"]'
VRF = 'aci_vrf.this["sales/Presales_VRF"]'


def _run(plan, argv=("x",), env=None):
    out = io.StringIO()
    stdout, sys.stdout = sys.stdout, out
    try:
        code = cpr.main(list(argv), stdin=io.StringIO(plan if isinstance(plan, str) else json.dumps(plan)), env=env or {})
    finally:
        sys.stdout = stdout
    return code, out.getvalue()


def test_a_replace_is_found_in_either_order_and_nothing_else_is():
    plan = _plan((BD, ("delete", "create")), (VRF, ("create", "delete")), ("aci_tenant.this[\"sales\"]", ("update",)),
                 ("aci_vrf.this[\"sales/new\"]", ("create",)), ("aci_vrf.this[\"sales/old\"]", ("delete",)),
                 ("aci_x.y", ("no-op",)))
    assert cpr.replaces(plan) == [BD, VRF]


def test_a_plan_with_a_replace_fails_and_names_the_address():
    code, out = _run(_plan((BD, ("delete", "create"))))
    assert code == 1 and BD in out and "TF_ALLOW_REPLACE" in out


def test_creates_updates_and_plain_deletes_pass():
    code, out = _run(_plan((VRF, ("update",)), ("aci_vrf.this[\"sales/old\"]", ("delete",)), (BD, ("create",))))
    assert code == 0 and "OK" in out


def test_an_empty_plan_passes():
    assert _run({"format_version": "1.2", "resource_changes": []})[0] == 0
    assert _run({"format_version": "1.2"})[0] == 0


def test_only_the_exact_addresses_a_person_named_are_allowed():
    plan = _plan((BD, ("delete", "create")), (VRF, ("delete", "create")))
    assert _run(plan, env={"TF_ALLOW_REPLACE": BD})[0] == 1                      # VRF was not named
    code, out = _run(plan, env={"TF_ALLOW_REPLACE": f"{BD}, {VRF}"})
    assert code == 0 and out.count("REPLACE allowed") == 2
    assert _run(plan, env={"TF_ALLOW_REPLACE": "aci_bridge_domain.this"})[0] == 1  # no prefixes, no wildcards
    assert _run(plan, argv=("x", "--allow", f"{BD},{VRF}"))[0] == 0


def test_an_unreadable_or_foreign_input_never_passes():
    assert _run("not json")[0] == 2
    assert _run("")[0] == 2
    assert _run({"something": "else"})[0] == 2
    assert _run([1, 2])[0] == 2


def test_only_addresses_are_printed_never_values():
    plan = _plan((BD, ("delete", "create")))
    plan["resource_changes"][0]["change"]["after"] = {"password": "S3CRET"}
    plan["variables"] = {"aci_password": {"value": "S3CRET"}}
    assert "S3CRET" not in _run(plan)[1]


# ---- wiring: the check runs on the saved plan, inside the plan job, and the plan JSON is never kept ----

COMMON = (ROOT / "pipelines" / "includes" / "common.gitlab-ci.yml").read_text(encoding="utf-8")


def _job(name):
    m = re.search(rf"(?ms)^{re.escape(name)}:\n(.*?)(?=^\S)", COMMON)
    assert m, name
    return m.group(1)


def test_the_plan_job_runs_the_replace_check_after_planning_without_saving_the_plan_json():
    job = _job(".terraform_plan")
    plan_at, check_at = job.index("terraform plan -input=false"), job.index("check_plan_replace.py")
    assert plan_at < check_at
    line = next(l for l in job.splitlines() if "check_plan_replace.py" in l)
    assert "terraform show -json tfplan |" in line, "the JSON holds the APIC password: pipe it, never write it"
    assert ">" not in line.split("check_plan_replace.py")[0]
    assert "set -o pipefail" in line or "pipefail" in job


def test_the_aci_provider_is_pinned_to_one_exact_version():
    text = (ROOT / "platform" / "terraform" / "aci" / "providers.tf").read_text(encoding="utf-8")
    m = re.search(r'source\s*=\s*"CiscoDevNet/aci"\s*\n(?:\s*#.*\n)*\s*version\s*=\s*"([^"]+)"', text)
    assert m and re.fullmatch(r"\d+\.\d+\.\d+", m.group(1)), (
        "a range lets a provider upgrade arrive unannounced, and upgrades are what make Terraform plan a replace")
