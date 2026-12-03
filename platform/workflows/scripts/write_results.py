#!/usr/bin/env python3
"""Execution Framework -- Stage 6 (Verification), Write Results half.

Writes the pipeline's validation outcome back to Nautobot as custom fields
on each verified Tenant object -- closing the loop back to the Source of
Truth (Platform-v2-Reference-Architecture.md §6's "Write Results" stage).

This does not re-validate anything; it only records what the domain's
verification job (pyats_verify for ACI, evpn_pyats_verify for EVPN) in this
same pipeline already found, by querying the jobs' actual status via the GitLab
API -- GitLab exposes no predefined variable for a *sibling* job's status
inside a script, so this queries it directly rather than guessing or requiring
a manually-plumbed-through value.

validation_status is one of:
  stable       the verification job passed
  failed       it failed, or something before it failed
  not_applied  the approval gate was never approved (cancelled, or still
               waiting): nothing was applied, so there is nothing to call failed
  unknown      the job statuses could not be read

An older pipeline never overwrites a newer one's result (2026-12-03): every Nautobot
write starts a pipeline, and the older ones are declined after the newest was applied;
each would otherwise record not_applied over its stable. A run that was applied and
verified (stable) is always recorded: that is what the fabric holds.

Usage:
    python3 write_results.py <path-to-yaml> [cisco_aci|vxlan_evpn]   (default cisco_aci)

Reads NAUTOBOT_URL, NAUTOBOT_TOKEN, and GitLab's predefined CI/CD variables
(CI_API_V4_URL, CI_PROJECT_ID, CI_PIPELINE_ID, CI_JOB_TOKEN, CI_PIPELINE_ID,
CI_PIPELINE_URL) from the environment.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import time
from datetime import datetime, timezone

import yaml

NAUTOBOT_URL = os.environ.get("NAUTOBOT_URL", "http://host.docker.internal:8080").rstrip("/")
NAUTOBOT_TOKEN = os.environ.get("NAUTOBOT_TOKEN", "")


def _open_with_retries(req: urllib.request.Request):
    last_error = None
    for attempt in range(3):
        try:
            return urllib.request.urlopen(req, timeout=15)
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2**attempt)
    raise last_error


def _nautobot_api(method: str, path: str, body: dict | None = None) -> dict:
    url = f"{NAUTOBOT_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Token {NAUTOBOT_TOKEN}",
            "Content-Type": "application/json",
        },
    )
    with _open_with_retries(req) as resp:
        return json.loads(resp.read())


# Per domain: where the YAML lists its tenants, the prefix the tenants carry
# in Nautobot, the verification job and the approval gate. Each domain runs
# in its own child pipeline (root .gitlab-ci.yml), so the jobs read are only
# that domain's.
DOMAINS = {
    "cisco_aci": {"section": "apic", "prefix": "ACI:", "bare_name_fallback": True,
                  "verify_job": "pyats_verify", "gate_job": "terraform_apply"},
    "vxlan_evpn": {"section": "fabric", "prefix": "EVPN:", "bare_name_fallback": False,
                   "verify_job": "evpn_pyats_verify", "gate_job": "evpn_terraform_apply"},
}


def result_status(jobs: list[dict] | None, verify_job: str, gate_job: str) -> str:
    """The run's result, from its own jobs.

    A gate that is cancelled or still waiting ("manual") means nobody approved
    the change: nothing was applied, so the result is not_applied rather than
    failed (until 2026-11-17 an unapproved run marked every tenant failed). A
    gate that was skipped means a job before it failed: that is failed.
    """
    if jobs is None:
        return "unknown"
    status = {j["name"]: j["status"] for j in jobs}
    verify = status.get(verify_job)
    if verify == "success":
        return "stable"
    if verify == "failed":
        return "failed"
    if status.get(gate_job) in ("manual", "canceled"):
        return "not_applied"
    if verify is None and gate_job not in status:
        return "unknown"
    return "failed"


def _pipeline_jobs() -> list[dict] | None:
    """This pipeline's own jobs, or None when they cannot be read.

    Uses PIPELINE_STATUS_TOKEN (a dedicated, read_api-scoped project access
    token) rather than CI_JOB_TOKEN -- confirmed via a live pipeline run that
    this GitLab instance's Pipeline Jobs API returns 404 for JOB-TOKEN auth,
    while the same request succeeds with a PRIVATE-TOKEN. Same least-privilege
    dedicated-token pattern already used for GIT_PUSH_TOKEN (Milestone 2).
    """
    api_url = os.environ.get("CI_API_V4_URL")
    project_id = os.environ.get("CI_PROJECT_ID")
    pipeline_id = os.environ.get("CI_PIPELINE_ID")
    status_token = os.environ.get("PIPELINE_STATUS_TOKEN")

    if not all([api_url, project_id, pipeline_id, status_token]):
        return None

    req = urllib.request.Request(
        f"{api_url}/projects/{project_id}/pipelines/{pipeline_id}/jobs?per_page=100",
        headers={"PRIVATE-TOKEN": status_token},
    )
    try:
        with _open_with_retries(req) as resp:
            return json.loads(resp.read())
    except Exception as exc:  # pragma: no cover -- best-effort, never fatal
        print(f"WARNING: could not query this pipeline's job statuses: {exc}", file=sys.stderr)
        return None


def _pipeline_exists(pipeline_id: int) -> bool:
    """False only when this GitLab clearly has no such pipeline (404): a rebuilt GitLab starts its
    numbering again, and the old, higher number in Nautobot must not hide the new results."""
    api_url, project_id = os.environ.get("CI_API_V4_URL"), os.environ.get("CI_PROJECT_ID")
    status_token = os.environ.get("PIPELINE_STATUS_TOKEN")
    if not all([api_url, project_id, status_token]):
        return True
    req = urllib.request.Request(f"{api_url}/projects/{project_id}/pipelines/{pipeline_id}",
                                 headers={"PRIVATE-TOKEN": status_token})
    try:
        with _open_with_retries(req):
            return True
    except urllib.error.HTTPError as exc:
        return exc.code != 404
    except Exception:  # noqa: BLE001 -- cannot tell: trust the recorded number
        return True


def newer_result(tenant: dict, pipeline_id: int | None, status: str) -> int | None:
    """The newer pipeline whose result the tenant already holds, or None when this run's is to be written."""
    recorded = (tenant.get("custom_fields") or {}).get("last_pipeline_id")
    if status == "stable" or pipeline_id is None or recorded is None or int(recorded) <= pipeline_id:
        return None
    return int(recorded) if _pipeline_exists(int(recorded)) else None


def _find_tenant(name: str, prefix: str, bare_name_fallback: bool) -> dict | None:
    # The generator strips the namespace prefix ("ACI:", "EVPN:") when writing
    # NetAsCode YAML -- add it back to find the actual Nautobot object. An ACI
    # tenant authored directly via forward intent, never through SSoT, has no
    # prefix, so ACI falls back to the bare name. EVPN does not: its generator
    # exports only "EVPN:" tenants, and a bare name could be an ACI tenant.
    candidates = [prefix + name] + ([name] if bare_name_fallback else [])
    for candidate in candidates:
        result = _nautobot_api("GET", f"/api/tenancy/tenants/?name={urllib.parse.quote(candidate)}")
        matches = [t for t in result.get("results", []) if t["name"] == candidate]
        if matches:
            return matches[0]
    return None


def main() -> int:
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] not in DOMAINS):
        print(f"Usage: write_results.py <path-to-yaml> [{'|'.join(DOMAINS)}]", file=sys.stderr)
        return 2

    netascode_yaml = sys.argv[1]
    domain = DOMAINS[sys.argv[2] if len(sys.argv) == 3 else "cisco_aci"]
    status = result_status(_pipeline_jobs(), domain["verify_job"], domain["gate_job"])

    with open(netascode_yaml, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    tenant_names = [t["name"] for t in ((data or {}).get(domain["section"]) or {}).get("tenants") or []]

    custom_fields = {
        "last_pipeline_id": int(os.environ["CI_PIPELINE_ID"]) if os.environ.get("CI_PIPELINE_ID") else None,
        "last_pipeline_url": os.environ.get("CI_PIPELINE_URL"),
        "last_validated_at": datetime.now(timezone.utc).isoformat(),
        "validation_status": status,
    }

    updated, missing, kept = [], [], []
    for name in tenant_names:
        tenant = _find_tenant(name, domain["prefix"], domain["bare_name_fallback"])
        if tenant is None:
            missing.append(name)
            continue
        newer = newer_result(tenant, custom_fields["last_pipeline_id"], status)
        if newer is not None:
            kept.append(f"{name} (pipeline {newer})")
            continue
        try:
            _nautobot_api("PATCH", f"/api/tenancy/tenants/{tenant['id']}/", {"custom_fields": custom_fields})
            updated.append(name)
        except urllib.error.HTTPError as exc:
            print(f"WARNING: failed to write results for tenant '{name}': {exc}", file=sys.stderr)

    print(f"Write Results: updated {len(updated)} tenant(s) in Nautobot with status='{status}': {updated}")
    if kept:
        print(f"Left alone, a newer pipeline has already recorded its result: {kept}. This run's: '{status}'")
    if missing:
        print(f"WARNING: {len(missing)} tenant(s) from the YAML were not found in Nautobot: {missing}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
