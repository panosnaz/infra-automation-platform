"""check_superseded.py: an approval gate of an outdated pipeline must not deploy.

Each Nautobot write starts a pipeline; only the newest carries the whole change. GitLab's
"Prevent outdated deployment jobs" stops an old gate approved AFTER the newest deployed. This
guard also stops one approved BEFORE it (half a NIP deployed) and runs before the backup, the
Ansible prune and Terraform, so an outdated gate changes nothing at all.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))
import check_superseded  # noqa: E402


class _Loader(yaml.SafeLoader):
    """GitLab's !reference tag, read as a plain list."""


_Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))

ENV = {"GITLAB_INTERNAL_API_URL": "http://gl/api/v4", "CI_PROJECT_ID": "1", "CI_PIPELINE_ID": "263",
       "CI_JOB_NAME": "terraform_apply", "PIPELINE_STATUS_TOKEN": "t",
       "CI_PROJECT_URL": "http://gl/root/p"}


class FakeGitLab:
    """Pipelines newest first, as GitLab lists them; jobs per pipeline."""

    def __init__(self, pipelines, jobs, fail=False):
        self.pipelines, self.jobs, self.fail, self.calls = pipelines, jobs, fail, []

    def __call__(self, url, token):
        self.calls.append(url)
        assert token == "t"
        if self.fail:
            raise OSError("connection refused")
        if "/jobs" in url:
            pid = int(url.split("/pipelines/")[1].split("/")[0])
            return [{"name": n, "status": s} for n, s in self.jobs.get(pid, [])] if "page=1" in url else []
        rows = [p for p in self.pipelines
                if ("source=parent_pipeline" in url) == (p["source"] == "parent_pipeline")]
        return rows if "page=1" in url else []


def _p(pid, status="manual", source="parent_pipeline"):
    return {"id": pid, "status": status, "source": source}


GATE = [("generate_nac", "success"), ("terraform_plan", "success"), ("terraform_apply", "manual")]
NO_GATE = [("generate_nac", "success"), ("terraform_plan", "success"), ("scheduled_drift_check", "failed")]


def test_the_newest_pipeline_may_deploy():
    gl = FakeGitLab([_p(279), _p(263)], {279: GATE, 263: GATE})
    assert check_superseded.newer_deploying({**ENV, "CI_PIPELINE_ID": "279"}, gl) == []
    assert check_superseded.main({**ENV, "CI_PIPELINE_ID": "279"}, gl) == 0


def test_an_older_gate_is_stopped_and_names_the_newest(capsys):
    gl = FakeGitLab([_p(279), _p(277, "canceled"), _p(265), _p(263)],
                    {279: GATE, 277: GATE, 265: GATE, 263: GATE})
    assert [p["id"] for p in check_superseded.newer_deploying(ENV, gl)] == [279, 277, 265]
    assert check_superseded.main(ENV, gl) == 1
    out = capsys.readouterr().out
    assert "STOP" in out and "279" in out and "http://gl/root/p/-/pipelines/279" in out
    assert "Nothing was changed" in out and "Approve the newest instead" in out


def test_when_the_newest_already_deployed_there_is_nothing_to_approve(capsys):
    gl = FakeGitLab([_p(279, "success"), _p(263)], {279: GATE, 263: GATE})
    assert check_superseded.main(ENV, gl) == 1
    out = capsys.readouterr().out
    assert "already deployed" in out and "Approve the newest instead" not in out


def test_a_newer_pipeline_without_an_apply_job_does_not_count():
    """The nightly dry run, a push that changed no ACI file, a [skip ci] commit: none can deploy."""
    gl = FakeGitLab([_p(290, "failed"), _p(285, "skipped", "push"), _p(263)],
                    {290: NO_GATE, 285: [], 263: GATE})
    assert check_superseded.newer_deploying(ENV, gl) == []
    assert check_superseded.main(ENV, gl) == 0


def test_a_newer_failed_or_declined_pipeline_still_counts():
    """Safe direction: its copy of Nautobot is newer. Start a fresh pipeline instead."""
    gl = FakeGitLab([_p(279, "failed"), _p(263)], {279: [("terraform_apply", "skipped")], 263: GATE})
    assert [p["id"] for p in check_superseded.newer_deploying(ENV, gl)] == [279]


def test_top_level_pipelines_are_looked_at_too():
    """A pipeline whose own jobs include the gate (not started as a child) also counts."""
    gl = FakeGitLab([_p(300, "manual", "web"), _p(263)], {300: GATE, 263: GATE})
    assert [p["id"] for p in check_superseded.newer_deploying(ENV, gl)] == [300]


def test_only_pipelines_newer_than_this_one_are_opened():
    gl = FakeGitLab([_p(279), _p(263), _p(250), _p(240)], {279: GATE})
    check_superseded.newer_deploying(ENV, gl)
    opened = {u.split("/pipelines/")[1].split("/")[0] for u in gl.calls if "/jobs" in u}
    assert opened == {"279"}


@pytest.mark.parametrize("missing", ["PIPELINE_STATUS_TOKEN", "CI_PIPELINE_ID", "CI_PROJECT_ID"])
def test_without_what_it_needs_it_fails_closed(missing, capsys):
    env = {k: v for k, v in ENV.items() if k != missing}
    assert check_superseded.main(env, FakeGitLab([], {})) == 1
    assert missing in capsys.readouterr().out


def test_gitlab_unreachable_fails_closed(capsys):
    assert check_superseded.main(ENV, FakeGitLab([], {}, fail=True)) == 1
    out = capsys.readouterr().out
    assert "could not read" in out and "Nothing was changed" in out


def test_the_guard_runs_first_in_the_apply_job():
    """Before the backup, the Ansible prune and Terraform: an outdated gate must change nothing."""
    tpl = yaml.load((ROOT / "pipelines" / "includes" / "common.gitlab-ci.yml").read_text(encoding="utf-8"), Loader=_Loader)
    first = tpl[".terraform_apply"]["script"][0]
    assert "check_superseded.py" in first
