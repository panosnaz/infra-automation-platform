"""The owner-split job templates (ADR-023) are prepared but must stay unwired until approved.

Wiring them changes who writes which ACI object and needs the one-time state migration in
knowledge/runbooks/ACI-Move-Leaf-Classes-To-Ansible.md. When that is approved and done, change
WIRED below on purpose, in the same commit that wires the jobs.
"""
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
COMMON = REPO / "pipelines" / "includes" / "common.gitlab-ci.yml"
ACTIVE = [REPO / ".gitlab-ci.yml", REPO / "pipelines" / "aci.gitlab-ci.yml", REPO / "pipelines" / "evpn.gitlab-ci.yml"]
TEMPLATES = (".owner_split", ".ansible_owner_plan", ".ansible_owner_prune", ".ansible_owner_apply")
WIRED = False


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))


def _common():
    return yaml.load(COMMON.read_text(encoding="utf-8"), Loader=_Loader)


def test_templates_exist():
    doc = _common()
    for t in TEMPLATES:
        assert t in doc, t


def test_templates_are_not_used_by_any_job_until_approved():
    used = []
    texts = [p.read_text(encoding="utf-8") for p in ACTIVE if p.exists()]
    # inside common: any template or job other than the four themselves
    common = _common()
    texts.append(yaml.safe_dump({k: v for k, v in common.items() if k not in TEMPLATES}))
    for t in TEMPLATES:
        if any(t in text for text in texts):
            used.append(t)
    assert bool(used) == WIRED, used


def test_plan_template_is_read_only():
    script = "\n".join(_common()[".ansible_owner_plan"]["script"])
    assert "--check" in script and "prune.py plan" in script
    assert "prune.py apply" not in script
    assert "\nansible-playbook apply.yml -e" not in "\n" + script  # no run without --check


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
