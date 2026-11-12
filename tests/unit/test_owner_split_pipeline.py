"""The owner-split jobs (ADR-023): wired into the ACI pipeline on 2026-11-12.

Terraform plans only its part of the YAML. These tests keep the pieces that make that safe:
the plan stops if the state still holds an Ansible-owned object, the prune runs after the backup
and before Terraform, and only the reviewed prune plan is applied.
"""
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMMON = REPO / "pipelines" / "includes" / "common.gitlab-ci.yml"
ACTIVE = [REPO / ".gitlab-ci.yml", REPO / "pipelines" / "aci.gitlab-ci.yml", REPO / "pipelines" / "evpn.gitlab-ci.yml"]
TEMPLATES = (".owner_split", ".ansible_owner_plan", ".ansible_owner_prune", ".ansible_owner_apply")
WIRED = True


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))


def _common():
    return yaml.load(COMMON.read_text(encoding="utf-8"), Loader=_Loader)


def test_templates_exist():
    doc = _common()
    for t in TEMPLATES:
        assert t in doc, t


def _aci():
    return yaml.load((REPO / "pipelines" / "aci.gitlab-ci.yml").read_text(encoding="utf-8"), Loader=_Loader)


def _flat(script):
    out = []
    for line in script:
        out += _flat(line) if isinstance(line, list) else [line]
    return out


def test_templates_are_wired():
    aci = _aci()
    assert WIRED
    for job, template in (("owner_split", ".owner_split"), ("ansible_owner_plan", ".ansible_owner_plan"),
                          ("ansible_owner_apply", ".ansible_owner_apply")):
        assert aci[job]["extends"] == template


def test_terraform_reads_only_its_part_in_plan_and_apply():
    aci = _aci()
    for job in ("terraform_plan", "terraform_apply"):
        assert aci[job]["variables"]["TF_VAR_netascode_yaml_file"].endswith("/terraform-part.yaml")
        assert "owner_split" in aci[job]["needs"]
    # the approval job must hold the prune plan the reviewer read
    assert "ansible_owner_plan" in aci["terraform_apply"]["needs"]
    assert "terraform_apply" in aci["ansible_owner_apply"]["needs"]


def test_plan_stops_when_the_state_still_holds_an_ansible_owned_object():
    script = _flat(_common()[".terraform_plan"]["script"])
    guard = next(i for i, line in enumerate(script) if "ownership.py" in line)
    stop = next(i for i, line in enumerate(script) if "owner-left.txt" in line and "exit 1" in line)
    plan = next(i for i, line in enumerate(script) if "terraform plan" in line)
    assert guard < stop < plan


def test_prune_runs_after_the_backup_and_before_terraform_apply():
    raw = _common()[".terraform_apply"]["script"]
    script = [line if isinstance(line, str) else "REF:" + ",".join(map(str, line)) for line in raw]
    backup = next(i for i, line in enumerate(script) if "apic_backup.py" in line)
    prune = next(i for i, line in enumerate(script) if line == "REF:.ansible_owner_prune,script")
    apply = next(i for i, line in enumerate(script) if "terraform apply" in line)
    assert backup < prune < apply


def test_fault_check_waits_for_ansible():
    needs = [n["job"] if isinstance(n, dict) else n for n in _aci()["verify_apic_faults"]["needs"]]
    assert "ansible_owner_apply" in needs


def test_plan_template_is_read_only():
    script = "\n".join(_common()[".ansible_owner_plan"]["script"])
    assert "--check" in script and "prune.py plan" in script
    assert "prune.py apply" not in script
    assert "\nansible-playbook apply.yml -e" not in "\n" + script  # no run without --check
    assert all("--check" in line for line in script.splitlines() if "ansible-playbook" in line)


def test_plan_job_publishes_the_gui_change_report_but_not_the_raw_dry_run():
    """The report is what list_gui_changes reads. The raw dry run holds whole APIC objects and is
    not published; a failed report must not hide a failed dry run, nor fail a good one."""
    job = _common()[".ansible_owner_plan"]
    script = job["script"]
    report = next(line for line in script if "drift.py report" in line)
    assert "gui-changes.json" in report and "|| echo" in report
    assert {"gui-changes.json", "gui-changes.txt", "ansible-check.txt"} <= set(job["artifacts"]["paths"])
    assert not any("raw" in path for path in job["artifacts"]["paths"])
    assert script[-1] == "test ! -e /tmp/ansible-check-failed"
    raw_to_tmp = next(line for line in script if "ansible-playbook" in line)
    assert "> /tmp/ansible-check-raw.txt" in raw_to_tmp and "aci_output_level=info" in raw_to_tmp


def test_prune_applies_only_the_reviewed_plan_file():
    script = "\n".join(_common()[".ansible_owner_prune"]["script"])
    assert "prune.py\" apply" in script and "ansible-prune-plan.json" in script
    assert "prune.py plan" not in script  # never re-decides after the approval


def test_ansible_jobs_share_terraforms_lock_and_pin_the_collection():
    doc = _common()
    for t in (".ansible_owner_plan", ".ansible_owner_apply"):
        assert doc[t]["resource_group"] == doc[".terraform_apply"]["resource_group"]
        assert any("cisco.aci:==3.0.0" in line for line in doc[t]["before_script"])


def test_split_publishes_both_parts_and_no_template_publishes_a_plan_file():
    doc = _common()
    assert set(doc[".owner_split"]["artifacts"]["paths"]) == {"ansible-desired.yaml", "terraform-part.yaml"}
    for t in TEMPLATES:
        for path in (doc[t].get("artifacts") or {}).get("paths", []):
            assert "tfplan" not in path
