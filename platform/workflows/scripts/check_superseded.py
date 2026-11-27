"""Stop an approval gate of an outdated pipeline before it changes anything.

Usage (first step of the apply job): check_superseded.py

Why: every Nautobot write starts a pipeline, and each pipeline exports the whole tenant when it
starts, so only the NEWEST carries the complete change (implementing one NIP started eight). An
older gate approved by mistake deploys an older copy of Nautobot: approved before the newest, half
the change; approved after it, it can undo part of it, and its Ansible prune runs before Terraform.

GitLab's "Prevent outdated deployment jobs" (project setting, on in the lab) stops only the second
order: an old deployment job started after a newer one deployed. This guard stops both. It fails
the job when any pipeline newer than this one has a job of this job's name (CI_JOB_NAME,
"terraform_apply"): that pipeline can deploy and holds a newer copy of Nautobot.

What counts as newer and able to deploy, whatever its status (failed, declined, still running):
its copy of Nautobot is newer either way, and the safe answer is a fresh pipeline. A pipeline with
no such job does not count: the nightly dry run, a push that changed no ACI file, a [skip ci]
commit. Pipelines on any branch count, since they all deploy to the same APIC and state.

Reads GitLab with PIPELINE_STATUS_TOKEN (read_api, the token CI jobs already use to read pipeline
status). Missing token, unreachable GitLab or an unreadable answer: fails closed, nothing applied.

Exit 0: no newer pipeline can deploy. Exit 1: superseded, or the check could not be made.
EVIDENCE: unit-tested (tests/unit/test_check_superseded.py) and replayed on the lab VM against the
real pipelines of 2026-11-24 (263 stopped by 279; 279 passes). First live run inside a pipeline: 319 on 2026-11-27
(OK path). The STOP path has not yet run inside a pipeline.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

_NOTHING = "Nothing was changed: no backup, no Ansible prune, no Terraform."


def _get_json(url: str, token: str):
    req = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (the CI's own GitLab)
        return json.loads(resp.read())


def _newer_pipelines(api: str, project: str, mine: int, token: str, fetch, pages: int) -> list[dict]:
    """Every pipeline with an id above ours: top-level ones and child ones (GitLab lists child
    pipelines only when asked for source=parent_pipeline)."""
    found = {}
    for source in ("", "&source=parent_pipeline"):
        for page in range(1, pages + 1):
            rows = fetch(f"{api}/projects/{project}/pipelines?order_by=id&sort=desc&per_page=100"
                         f"{source}&page={page}", token)
            if not isinstance(rows, list):
                raise ValueError("pipeline list is not a list")
            for p in rows:
                if int(p["id"]) > mine:
                    found[int(p["id"])] = p
            if not rows or int(rows[-1]["id"]) <= mine:
                break
    return [found[i] for i in sorted(found, reverse=True)]


def newer_deploying(env, fetch=_get_json, pages: int = 5) -> list[dict]:
    """Pipelines newer than this one that have a job named like this one, newest first.
    Raises KeyError for a missing variable, OSError / ValueError when GitLab cannot be read."""
    api = env.get("GITLAB_INTERNAL_API_URL") or env.get("CI_API_V4_URL")
    for key in ("PIPELINE_STATUS_TOKEN", "CI_PIPELINE_ID", "CI_PROJECT_ID"):
        if not env.get(key):
            raise KeyError(key)
    if not api:
        raise KeyError("GITLAB_INTERNAL_API_URL or CI_API_V4_URL")
    token, project, mine = env["PIPELINE_STATUS_TOKEN"], env["CI_PROJECT_ID"], int(env["CI_PIPELINE_ID"])
    job = env.get("CI_JOB_NAME") or "terraform_apply"
    out = []
    for p in _newer_pipelines(api, project, mine, token, fetch, pages):
        jobs = fetch(f"{api}/projects/{project}/pipelines/{p['id']}/jobs?per_page=100&page=1", token)
        if not isinstance(jobs, list):
            raise ValueError(f"job list of pipeline {p['id']} is not a list")
        if any(j.get("name") == job for j in jobs):
            out.append(p)
    return out


def main(env=None, fetch=_get_json) -> int:
    env = os.environ if env is None else env
    mine = env.get("CI_PIPELINE_ID", "?")
    try:
        newer = newer_deploying(env, fetch)
    except KeyError as exc:
        print(f"[superseded-check] STOP: {exc.args[0]} is not set, so this check cannot tell whether a newer "
              f"pipeline exists. {_NOTHING}")
        return 1
    except Exception as exc:  # noqa: BLE001 -- any failure to read GitLab is a stop, never a pass
        print(f"[superseded-check] STOP: could not read GitLab's pipelines ({type(exc).__name__}), so this check "
              f"cannot tell whether a newer pipeline exists. {_NOTHING} If the token PIPELINE_STATUS_TOKEN has "
              "expired, renew it (Settings > Access tokens) and run this job again.")
        return 1
    if not newer:
        print(f"[superseded-check] OK: pipeline {mine} is the newest that can deploy.")
        return 0
    newest = newer[0]
    url = f"{env.get('CI_PROJECT_URL', '').rstrip('/')}/-/pipelines/{newest['id']}"
    print(f"[superseded-check] STOP. Pipeline {mine} is outdated: {len(newer)} newer pipeline(s) can deploy and hold "
          f"a newer copy of Nautobot: " + ", ".join(f"{p['id']} ({p.get('status', '?')})" for p in newer) + ".")
    print(f"[superseded-check] {_NOTHING}")
    if newest.get("status") == "success":
        print(f"[superseded-check] Pipeline {newest['id']} has already deployed the complete change ({url}): "
              "there is nothing to approve here.")
    else:
        print(f"[superseded-check] Approve the newest instead: pipeline {newest['id']} ({url}). If that one failed "
              "or was declined, start a new pipeline: it exports the whole tenant again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
