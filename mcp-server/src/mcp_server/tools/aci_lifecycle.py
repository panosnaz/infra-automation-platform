"""Cisco ACI read / update / delete tools.

Until these existed every ACI tool was a create_*: an agent could add intent
but not look at what was there, change an attribute, or remove anything.

Updates are typed per object (one tool each for VRF, bridge domain and EPG)
because their attributes are flat, known and enumerable -- a generic
"set any field" tool would let a misspelt key through, and Nautobot stores it
without complaint while the generator ignores it.

Deletes are two tools with a typed `kind` rather than one tool per kind: every
delete has the same shape (find by name, refuse while referenced, remove), and
thirty near-identical tools would crowd the catalogue an agent has to choose
from. The refusal is the important part -- see intent_refs.py.

Imported by tools/aci.py, so importing the ACI tools registers these too.
"""
from __future__ import annotations

import json as _json
import re as _re

import yaml

from mcp_server.clients.gitlab import GitLabClient, clean_trace, parse_plan_changes, parse_resource_markers
from mcp_server.clients.nautobot import NautobotClient
from mcp_server.errors import GitLabError
from mcp_server.intent_refs import bare_tenant_name
from mcp_server.clients.nautobot_lifecycle import DEPLOY_NOT_TRIGGERED as _DEPLOY_OBJECT
from mcp_server.not_settable import NOT_SETTABLE
from mcp_server.schemas.aci_lifecycle import (
    AddBridgeDomainSubnetRequest,
    DeleteContractSubjectRequest,
    UpdateContractRequest,
    DeleteFilterEntryRequest,
    RemoveExternalEpgSubnetRequest,
    DeleteFabricObjectRequest,
    DeleteTenantObjectRequest,
    DeleteTenantRequest,
    GetFabricIntentRequest,
    GetApicReadbackRequest,
    GetGeneratedIntentRequest,
    GetPlanChangesRequest,
    GetTenantIntentRequest,
    ListAciTenantsRequest,
    RemoveBridgeDomainSubnetRequest,
    UnbindEpgContractRequest,
    UnbindEpgDomainRequest,
    UpdateBridgeDomainRequest,
    UpdateEpgRequest,
    UpdateVrfRequest,
)
from mcp_server.tools.registry import registry

_LIVE = (
    "2026-10-12, over the real MCP protocol against live Nautobot (48/48 checks, throwaway "
    "tenant lifecycle-test + fabric objects lc-test-*): every write read back independently "
    "via Nautobot REST, every update confirmed in the generator's NetAsCode output, every "
    "refusal confirmed to change nothing, and the real Location's fabric intent byte-identical "
    "afterwards. Not applied to the APIC: no generator or Terraform code changed, and removal "
    "from intent becomes a destroy through the existing pipeline."
)


_LIVE_BD_SUBNET = (
    "2026-10-30, over the real MCP protocol against live Nautobot: every refusal (unknown BD, "
    "overlap in the VRF, network address, absent gateway, last subnet, no-subnet BD) returned its "
    "error with prefixes, VLANs and VRF assignments byte-identical before and after; then "
    "10.0.5.254/24 added to the transit lab's DB_BD, read back via get_tenant_intent, REST and the "
    "generator (one DB_BD, three subnets, VRF and L3Out unchanged), removed, and Nautobot plus "
    "generator output byte-identical to before. The carry-over of BD-level settings is unit-tested "
    "only. Not applied to the APIC: no generator or Terraform code changed, and multi-subnet BDs "
    "were already applied by pipeline 78."
)


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

@registry.register(
    name="list_aci_tenants",
    domain="cisco_aci",
    description=(
        "List every Tenant in Nautobot with a summary of its ACI intent: how many VRFs, "
        "bridge domains and EPGs it has, which JSON intent it carries (contracts, L3Outs, "
        "L4-L7, route control, ...) with entry counts, and its last pipeline validation "
        "status. Read-only. Use it to see what exists before creating or deleting anything."
    ),
    schema=ListAciTenantsRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def list_aci_tenants(request: ListAciTenantsRequest, *, nautobot: NautobotClient) -> dict:
    tenants = nautobot.list_aci_tenants()
    return {"count": len(tenants), "tenants": tenants}


@registry.register(
    name="get_tenant_intent",
    domain="cisco_aci",
    description=(
        "Return everything Nautobot holds as intent for one Tenant: VRFs with their "
        "attributes, bridge domains (grouped across their subnets, named exactly as the "
        "generator names them), EPGs by application profile with contracts/domains/paths, "
        "all JSON intent (contracts, filters, L3Outs, route maps, L4-L7, interface "
        "policies), and the last deployment status. Read-only. This is desired state -- "
        "what the APIC SHOULD contain -- not what the APIC currently contains."
    ),
    schema=GetTenantIntentRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def get_tenant_intent(request: GetTenantIntentRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.get_tenant_intent(request.tenant)


@registry.register(
    name="get_fabric_intent",
    domain="cisco_aci",
    description=(
        "Return the fabric-wide ACI intent on a Location: access policies (VLAN pools, "
        "domains, AEPs, policy groups, interface/switch profiles), fabric policies "
        "(NTP/DNS/SNMP, COOP, ISIS, ...), AAA (security domains, local users), and the "
        "fabric nodes registered at that Location. Read-only."
    ),
    schema=GetFabricIntentRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def get_fabric_intent(request: GetFabricIntentRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.get_fabric_intent(request.location)


_GENERATED_PATH = "platform/netascode/aci/tenants.yaml"
_GENERATE_JOB = "generate_nac"


@registry.register(
    name="get_generated_intent",
    domain="cisco_aci",
    description=(
        "Read-only. Return the NetAsCode YAML block for one tenant exactly as a pipeline's "
        "generate_nac job produced it -- the file Terraform actually consumed, which is NOT "
        "always what Nautobot holds (the generator skips, renames and drops things). Compare "
        "with get_tenant_intent to find where an object disappears between Nautobot and "
        "Terraform."
    ),
    schema=GetGeneratedIntentRequest,
    evidence="live-verified",
    evidence_note=(
        "2026-10-17, over the real MCP protocol against the lab GitLab (16/16 checks with "
        "get_pipeline_report): tenant 'sales' from pipeline 60 is identical to the raw "
        "generate_nac artifact; 'ACI:sales' resolves to the generator's bare name; pipeline 59, "
        "whose artifact had expired (1-week retention), fell back to the repository copy with "
        "a warning; an absent tenant reports tenant_present false."
    ),
)
def get_generated_intent(request: GetGeneratedIntentRequest, *, gitlab: GitLabClient) -> dict:
    if request.pipeline_id is None:
        pipeline = gitlab.latest_run_pipeline(domain="aci")
    else:
        pipeline = gitlab.pipeline(request.pipeline_id, domain="aci")
    if pipeline is None:
        return {"found": False, "reason": f"pipeline {request.pipeline_id} not found, or it did not run the ACI pipeline"}

    generate = next((j for j in gitlab.pipeline_jobs(pipeline["id"]) if j["name"] == _GENERATE_JOB), None)
    text, source, warning = None, None, None
    if generate is not None and generate["status"] == "success":
        text = gitlab.job_artifact_file(generate["id"], _GENERATED_PATH)
        source = f"artifact of job {generate['id']} ({_GENERATE_JOB}), the file this pipeline's Terraform consumed"
    if text is None:
        # The committed copy can predate the run: generate_nac commits its output
        # in a separate [skip ci] commit after the pipeline's own sha.
        text = gitlab.repository_file(_GENERATED_PATH, pipeline["ref"])
        source = f"repository file at the head of {pipeline['ref']}"
        warning = f"pipeline {pipeline['id']} has no {_GENERATE_JOB} artifact; this copy may differ from what it applied"
    if text is None:
        return {"found": False, "pipeline_id": pipeline["id"], "reason": f"{_GENERATED_PATH} not found"}

    apic = (yaml.safe_load(text) or {}).get("apic") or {}
    tenants = apic.get("tenants") or []
    wanted = {request.tenant, bare_tenant_name(request.tenant)}
    block = next((t for t in tenants if t.get("name") in wanted), None)
    result = {
        "found": True,
        "pipeline_id": pipeline["id"],
        "source": source,
        "tenants_in_file": [t.get("name") for t in tenants],
        "tenant_present": block is not None,
        "intent": block,
    }
    if warning:
        result["warning"] = warning
    return result


_PLAN_JOB = "terraform_plan"
_APPLY_JOB = "terraform_apply"
_MODULE_PATH = "platform/terraform/aci/main.tf"

# The Ansible half of a plan split by owner (ADR-023): the leaf objects Terraform no longer sees.
_ANSIBLE_PLAN_JOB = "ansible_owner_plan"
_TASK = _re.compile(r"^TASK \[(.*?)\] \*+\s*$")
_RESULT = _re.compile(r"^(changed|failed|fatal): \[[^\]]+\][^(]*(?:\(item=(.*)\))?\s*$")
_RECAP = _re.compile(r"\bok=(\d+)\s+changed=(\d+)\s+unreachable=\d+\s+failed=(\d+)")


def parse_ansible_plan(check_text: str, prune_plan: str | None, gui_changes: str | None) -> dict:
    """What approving would make Ansible do, from the ansible_owner_plan job's artifacts.

    check_text: the dry run (`ansible-playbook --check`), one line per item. `would_write` lists the
    items a task would create or change; it includes an existing object that only gets the owner
    label (those objects are in `label_only`, by DN). `consistent` is false when the parsed list
    does not match Ansible's own recap line: then read the job log.
    """
    task, writes, failed, recap = "", [], [], None
    for line in (check_text or "").splitlines():
        if (m := _TASK.match(line)):
            task = m.group(1)
        elif (m := _RESULT.match(line)):
            (writes if m.group(1) == "changed" else failed).append({"task": task, "item": m.group(2) or ""})
        elif (m := _RECAP.search(line)):
            recap = {"ok": int(m.group(1)), "changed": int(m.group(2)), "failed": int(m.group(3))}
    try:
        plan = _json.loads(prune_plan) if prune_plan else {}
    except ValueError:
        plan = {}
    try:
        report = (_json.loads(gui_changes) if gui_changes else {}).get("summary")
    except (ValueError, AttributeError):
        report = None
    tasks_that_write = len({w["task"] for w in writes})
    return {
        "would_write": writes,
        "failed": failed,
        "recap": recap,
        # Ansible counts tasks, not items: a looped task that changes three items counts once.
        "consistent": recap is not None and recap["changed"] == tasks_that_write,
        "would_delete": plan.get("prune") or [],
        "label_only": plan.get("adopt") or [],
        "hand_made_left_unmanaged": plan.get("foreign") or [],
        "hand_made_changes": report,
    }


def _ansible_half(gitlab: GitLabClient, by_name: dict) -> dict:
    job = by_name.get(_ANSIBLE_PLAN_JOB)
    if job is None:
        return {"found": False, "reason": f"this pipeline has no {_ANSIBLE_PLAN_JOB} job: it is not split by owner, "
                                          "so Terraform's plan is the whole plan"}
    ref = {"id": job["id"], "status": job["status"]}
    if job["status"] != "success":
        return {"found": False, "job": ref,
                "reason": f"{_ANSIBLE_PLAN_JOB} is {job['status']}: the Ansible part of this plan is UNKNOWN, not empty"}
    check = gitlab.job_artifact_file(job["id"], "ansible-check.txt")
    prune = gitlab.job_artifact_file(job["id"], "ansible-prune-plan.json")
    if check is None or prune is None:
        return {"found": False, "job": ref,
                "reason": f"{_ANSIBLE_PLAN_JOB} kept no dry run or prune plan (expired?): the Ansible part of this "
                          "plan is UNKNOWN, not empty"}
    result = {"found": True, "job": ref,
              **parse_ansible_plan(check, prune, gitlab.job_artifact_file(job["id"], "gui-changes.json"))}
    # Setting by setting (plan_diff.py, 2026-11-19). A pipeline from before that, or whose step
    # failed, has no file: the detail is then unknown -- never presented as "nothing changes".
    # The detail is optional: failing to read it must not fail the report. GitLab answered the
    # missing file of a pre-2026-11-19 pipeline with a broken connection, not a 404 (pipeline 226).
    read_error = ""
    try:
        diff = gitlab.job_artifact_file(job["id"], "ansible-diff.json")
    except GitLabError as exc:
        diff, read_error = None, f" (reading it failed: {exc})"
    try:
        result["details"] = (_json.loads(diff) or {}).get("objects") if diff else None
    except (ValueError, AttributeError):
        result["details"] = None
    if result["details"] is None:
        result["details_reason"] = ("this pipeline kept no ansible-diff.json (it predates it, or the step failed)"
                                    f"{read_error}: which settings change is unknown; would_write still lists "
                                    "the objects")
    return result


def _superseded_by(gitlab: GitLabClient, pipeline: dict) -> int | None:
    """The nearest newer pipeline on the same branch whose ACI plan succeeded.

    GitLab's pipeline cancel does not cancel a manual job that is waiting
    (found live 2026-10-18: pipelines 64 and 65 stayed approvable after a
    cancel), so an older pipeline can still be approved after a newer one
    planned -- and approving it would apply an outdated plan."""
    newer = sorted((p for p in gitlab.recent_run_pipelines(domain="aci")
                    if p["id"] > pipeline["id"] and p.get("ref") == pipeline.get("ref")), key=lambda p: p["id"])
    for candidate in newer:
        if any(j["name"] == _PLAN_JOB and j["status"] == "success" for j in gitlab.pipeline_jobs(candidate["id"])):
            return candidate["id"]
    return None


@registry.register(
    name="get_plan_changes",
    domain="cisco_aci",
    description=(
        "Read-only. Before approving a pipeline's terraform_apply: every resource its plan will "
        "create, update, DELETE or REPLACE (from the plan job's log, secrets masked), each with "
        "`attributes`: the settings as `before` -> `after` (an update lists only what changes; a "
        "create lists the settings it gets; a delete only its id and name; `forces_replacement` "
        "marks what causes a replace; `recomputed_after_apply` counts values the provider only "
        "re-reads, which are not changes). Under `ansible`, what the SAME approval makes Ansible do to "
        "the leaf objects Terraform does not manage (EPGs, bindings, subnets, contracts, filters, "
        "L3Outs): `would_write`, `would_delete`, `label_only` (existing objects that only get the "
        "owner label), `hand_made_left_unmanaged`, and `details`: per object its `settings` "
        "before -> after (null `details` = unknown, see `details_reason`; secrets show as "
        "\"(hidden)\"). Settings detail added 2026-11-19. 'No changes' is true only when both halves are empty; "
        "`ansible.found` false means that half is unknown, not empty. Also: anything "
        "Terraform found changed outside it (drift), and for each changed resource the module's "
        "own caveats -- `# EVIDENCE:` notes (not fully proven) and NOT-SETTABLE ids with their "
        "titles -- read from main.tf at the exact commit the pipeline ran. `consistent` is false "
        "when the parsed list does not add up to Terraform's own Plan line: then read the job log. "
        "This tool never approves anything."
    ),
    schema=GetPlanChangesRequest,
    evidence="live-verified",
    evidence_note=(
        "2026-10-18, over the real MCP protocol against the lab GitLab, each result checked "
        "against the plan job's own log: pipeline 63 (116 creates, consistent), 64 (flagged "
        "superseded by 65), 65 (no changes), 70 (1 VRF create, NS-10 caveat) and 73 (1 create + "
        "2 in-place VRF updates, consistent with 'Plan: 1 to add, 2 to change'); the default "
        "selection picked the newest pipeline awaiting approval each time. Read-only: no APIC "
        "apply to run. The Ansible half was checked 2026-11-13 the same way against pipelines "
        "111, 105, 102 (owner-split) and 90 (not split), each matching the job's artifacts. "
        "Settings detail (2026-11-19): the Terraform `attributes` parser was run on real plan output "
        "-- pipeline 220's log (1 VRF create) and a real local plan on a throwaway tenant (1 BD "
        "update, arp_flooding and ip_learning, plus 1 BD delete; consistent) -- but not yet over the "
        "MCP protocol (server not redeployed then); the Ansible `details` are unit-tested only "
        "until a pipeline runs plan_diff.py."
    ),
)
def get_plan_changes(request: GetPlanChangesRequest, *, gitlab: GitLabClient) -> dict:
    pipeline, jobs = None, []
    if request.pipeline_id is not None:
        pipeline = gitlab.pipeline(request.pipeline_id, domain="aci")
        if pipeline is None:
            return {"found": False,
                    "reason": f"pipeline {request.pipeline_id} not found, or it did not run the ACI pipeline"}
        jobs = gitlab.pipeline_jobs(pipeline["id"])
    else:
        candidates = gitlab.recent_run_pipelines(domain="aci")
        for candidate in candidates:
            candidate_jobs = gitlab.pipeline_jobs(candidate["id"])
            if any(j["name"] == _APPLY_JOB and j["status"] == "manual" for j in candidate_jobs):
                pipeline, jobs = candidate, candidate_jobs
                break
        if pipeline is None:
            if not candidates:
                return {"found": False, "reason": "no pipeline has run"}
            pipeline = candidates[0]
            jobs = gitlab.pipeline_jobs(pipeline["id"])

    by_name = {j["name"]: j for j in jobs}  # exact ACI job names -- never evpn_*
    plan_job, apply_job = by_name.get(_PLAN_JOB), by_name.get(_APPLY_JOB)
    result = {
        "found": True,
        "pipeline": {k: pipeline.get(k) for k in ("id", "status", "ref", "sha", "web_url")},
        "plan_job": {k: plan_job[k] for k in ("id", "status")} if plan_job else None,
        "apply_job": {k: apply_job[k] for k in ("id", "status")} if apply_job else None,
        "awaiting_approval": bool(apply_job and apply_job["status"] == "manual"),
        "superseded_by": _superseded_by(gitlab, pipeline),
    }
    result["ansible"] = _ansible_half(gitlab, by_name)
    if plan_job is None or plan_job["status"] != "success":
        result["reason"] = (f"{_PLAN_JOB} {'did not run' if plan_job is None else plan_job['status']} "
                            "-- there is no plan to summarise")
        return result

    result.update(parse_plan_changes(clean_trace(gitlab.job_trace(plan_job["id"]))))

    # The module's caveats as of the commit this pipeline ran, not today's copy.
    module = gitlab.repository_file(_MODULE_PATH, pipeline["sha"])
    if module is None:
        result["markers"] = {}
        result["warning"] = f"{_MODULE_PATH} not readable at {pipeline['sha'][:8]}: caveats unknown, not absent"
    else:
        changed = {c["resource"] for c in result["changes"]}
        markers = {k: v for k, v in parse_resource_markers(module).items() if k in changed}
        for entry in markers.values():
            entry["not_settable"] = [
                {"id": ns, "title": NOT_SETTABLE[ns].title if ns in NOT_SETTABLE else "(no longer in the catalogue)"}
                for ns in entry["not_settable"]
            ]
        result["markers"] = markers
    return result


_READBACK_JOB = "apic_readback"
_READBACK_FILE = "apic-readback.json"
_READBACK_SCAN = 10   # newest pipelines searched when no pipeline_id is given


def _readback_of(gitlab: GitLabClient, pipeline: dict) -> tuple[dict | None, str]:
    """(report, "") or (None, why there is none) for one pipeline."""
    job = next((j for j in gitlab.pipeline_jobs(pipeline["id"]) if j["name"] == _READBACK_JOB), None)
    if job is None:
        return None, (f"pipeline {pipeline['id']} has no {_READBACK_JOB} job: it was not applied (the job runs only "
                      "after an approved apply), or it predates the read-back (2026-11-20)")
    if job["status"] not in ("success", "failed"):
        return None, f"{_READBACK_JOB} of pipeline {pipeline['id']} is {job['status']}: wait for it to finish"
    try:
        text = gitlab.job_artifact_file(job["id"], _READBACK_FILE)
    except GitLabError as exc:
        return None, f"could not read {_READBACK_FILE} of pipeline {pipeline['id']}: {exc}"
    if not text:
        return None, (f"{_READBACK_JOB} of pipeline {pipeline['id']} kept no {_READBACK_FILE} (it could not reach "
                      "the APIC, or the artifact expired): read its job log")
    try:
        return _json.loads(text), ""
    except ValueError:
        return None, f"{_READBACK_FILE} of pipeline {pipeline['id']} is not valid JSON"


@registry.register(
    name="get_apic_readback",
    domain="cisco_aci",
    description=(
        "Read-only. What the APIC actually holds for every object the platform deployed, as the pipeline's "
        "apic_readback job read it from the APIC right after an approved apply: each object's settings "
        "(`attributes`), its relations and settings sub-objects (`children`, e.g. fvRsBd, fvRsCons with "
        "`state` 'formed', fvRsPathAtt with `encap`), its `faults`, and declared objects the APIC does not "
        "have (`found` false). Use it to check a document's 'Configuration on the APIC' table (a NIP's "
        "Section 8.1) row by row, against the APIC itself rather than the source of truth. It is a "
        "snapshot taken at `read_at`, not a live read: say so. It holds only objects the platform deploys; "
        "an APIC default, a system object or a hand-made object is not in it, so report such a row as "
        "'not verifiable from the read-back', never as missing. Filter with `contains` (DN text) per row "
        "or area to keep answers small; `problems_only` lists what is missing, unreadable or faulted."
    ),
    schema=GetApicReadbackRequest,
    evidence="live-verified",
    evidence_note=(
        "Live over the real MCP protocol on the lab VM: 2026-11-23 it returned pipeline 245's read-back "
        "(WebServices_Ct found), and 2026-11-24 the VS Code agent used it on pipeline 279 to check the VRF "
        "route-leaking NIP's Section 8.1. Its answers (contract scope and subjects, EPG relations formed, "
        "static paths unformed with encap vlan-11 / vlan-13, the learned endpoints, BD settings) matched "
        "a direct APIC query made independently the same day. Read-only: nothing to apply or destroy."
    ),
)
def get_apic_readback(request: GetApicReadbackRequest, *, gitlab: GitLabClient) -> dict:
    if request.pipeline_id is not None:
        pipeline = gitlab.pipeline(request.pipeline_id, domain="aci")
        if pipeline is None:
            return {"found": False, "reason": f"pipeline {request.pipeline_id} not found, or it ran no ACI pipeline"}
        report, why = _readback_of(gitlab, pipeline)
    else:
        report, why, pipeline = None, "", None
        for candidate in gitlab.recent_run_pipelines(domain="aci")[:_READBACK_SCAN]:
            report, why = _readback_of(gitlab, candidate)
            if report is not None:
                pipeline = candidate
                break
        if report is None:
            why = (f"none of the newest {_READBACK_SCAN} ACI pipelines has a read-back: the APIC is read back "
                   "only after an approved apply, by pipelines from 2026-11-20 on")
    if report is None:
        return {"found": False, "reason": why}
    objects = report.get("objects") or []
    if request.contains:
        needle = request.contains.lower()
        objects = [o for o in objects if needle in o.get("dn", "").lower()]
    if request.problems_only:
        objects = [o for o in objects if o.get("found") is not True or o.get("faults")]
    shown = objects[: request.limit]
    result = {
        "found": True,
        "pipeline_id": pipeline["id"],
        "web_url": pipeline.get("web_url"),
        "read_at": report.get("read_at"),
        "summary": report.get("summary") or {},
        "matched": len(objects),
        "truncated": len(shown) < len(objects),
        "objects": shown,
    }
    if report.get("warning"):
        result["warning"] = report["warning"]
    if result["truncated"]:
        result["note"] = (f"showing {len(shown)} of {len(objects)}: narrow with `contains` (e.g. one tenant, "
                          "L3Out or pool) or raise `limit`")
    return result


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------

@registry.register(
    name="update_vrf",
    not_settable=("NS-10", "NS-11", "NS-26"),
    domain="cisco_aci",
    description=(
        "Change attributes of an existing VRF: description, data-plane IP learning, "
        "policy-control enforcement direction/mode, the preferred group (vzAny) that makes "
        "EPG / ESG preferred_group_member take effect, and the VRF's BGP timers / OSPF timers / "
        "route tag policies. Only the fields you pass change. To "
        "return an attribute to its ACI default, pass the default value (stated per field) "
        "-- there is no unset."
    ),
    schema=UpdateVrfRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def update_vrf(request: UpdateVrfRequest, *, nautobot: NautobotClient) -> dict:
    result = nautobot.update_vrf(
        tenant=request.tenant, name=request.name, description=request.description,
        ip_data_plane_learning=request.ip_data_plane_learning,
        policy_control_enforcement_direction=request.policy_control_enforcement_direction,
        policy_control_enforcement_mode=request.policy_control_enforcement_mode,
        preferred_group=request.preferred_group,
        bgp_timers_policy=request.bgp_timers_policy,
        ospf_timers_policy=request.ospf_timers_policy,
        route_tag_policy=request.route_tag_policy,
    )
    return {**result, "deploy": _DEPLOY_OBJECT.format(what="VRF")}


@registry.register(
    name="update_bridge_domain",
    not_settable=("NS-09", "NS-10", "NS-11"),
    domain="cisco_aci",
    description=(
        "Change attributes of an existing bridge domain: description, subnet scope "
        "(private/public/shared), the L3Outs it advertises through, MAC, ARP flooding, IP "
        "data-plane learning, host route advertisement, unknown-unicast/multicast/multi-destination "
        "flooding, GARP move detection, PIM. Applied to every subnet of a multi-subnet BD. Only "
        "the fields you pass change; to return to an ACI default pass the default value -- there "
        "is no unset. Changing gateway IPs is not supported here. IP data-plane learning (added "
        "2026-11-18) is live-verified over MCP and in a local apply; a pipeline renders it only "
        "once that day's generator change is in the pipeline's repository."
    ),
    schema=UpdateBridgeDomainRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def update_bridge_domain(request: UpdateBridgeDomainRequest, *, nautobot: NautobotClient) -> dict:
    attrs = request.model_dump(exclude={"tenant", "name", "description", "subnet_scope"})
    result = nautobot.update_bridge_domain(
        tenant=request.tenant, name=request.name, description=request.description,
        subnet_scope=request.subnet_scope, **attrs,
    )
    note = _DEPLOY_OBJECT.format(what="Prefix (bridge domain)")
    if request.subnet_scope in ("public", "public,shared") and request.l3outs == []:
        note += " WARNING: a public subnet with no L3Out is never advertised."
    return {**result, "deploy": note}


@registry.register(
    name="add_bridge_domain_subnet",
    domain="cisco_aci",
    evidence="live-verified",
    evidence_note=_LIVE_BD_SUBNET,
    description=(
        "Add one subnet (pervasive gateway, e.g. '10.0.5.254/24') to an EXISTING bridge domain. "
        "REFUSES, writing nothing, if the bridge domain does not exist in the tenant, and names the "
        "ones that do -- unlike create_bridge_domain, which would make a new BD of that name. The VRF "
        "is the bridge domain's own; a subnet overlapping another BD subnet in that VRF is refused. "
        "Reaches the APIC on the next pipeline run, after the manual apply approval."
    ),
    schema=AddBridgeDomainSubnetRequest,
)
def add_bridge_domain_subnet(request: AddBridgeDomainSubnetRequest, *, nautobot: NautobotClient) -> dict:
    result = nautobot.add_bridge_domain_subnet(
        tenant=request.tenant, bridge_domain=request.bridge_domain, gateway_ip=request.gateway_ip,
        subnet_scope=request.subnet_scope, description=request.description,
    )
    if "public" in request.subnet_scope:
        result["deploy"] = (result.get("deploy") or "") + (
            " NOTE: a public subnet is only advertised through an L3Out the bridge domain is associated "
            "with (update_bridge_domain l3outs=...).")
    return result


@registry.register(
    name="remove_bridge_domain_subnet",
    domain="cisco_aci",
    evidence="live-verified",
    evidence_note=_LIVE_BD_SUBNET,
    description=(
        "Remove one subnet (gateway) from a bridge domain and keep the bridge domain and its other "
        "subnets. Refuses the BD's last subnet (that is delete_tenant_object kind='bridge_domain'). A "
        "BD-level setting stored only on the removed subnet, such as the L3Out association, is moved to "
        "a remaining subnet first and reported as carried_over, so the rest of the BD does not change. "
        "Reaches the APIC on the next pipeline run, after the manual apply approval."
    ),
    schema=RemoveBridgeDomainSubnetRequest,
)
def remove_bridge_domain_subnet(request: RemoveBridgeDomainSubnetRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.remove_bridge_domain_subnet(
        tenant=request.tenant, bridge_domain=request.bridge_domain, gateway_ip=request.gateway_ip,
    )


@registry.register(
    name="update_epg",
    not_settable=("NS-10", "NS-11"),
    domain="cisco_aci",
    description=(
        "Change an existing EPG: move it to another existing bridge domain, change its "
        "description, or set preferred-group membership. Contracts and domains have their "
        "own bind_*/unbind_* tools."
    ),
    schema=UpdateEpgRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def update_epg(request: UpdateEpgRequest, *, nautobot: NautobotClient) -> dict:
    result = nautobot.update_epg(
        tenant=request.tenant, application_profile=request.application_profile, name=request.name,
        bridge_domain=request.bridge_domain, description=request.description,
        preferred_group_member=request.preferred_group_member,
    )
    return {**result, "deploy": _DEPLOY_OBJECT.format(what="VLAN (EPG)")}


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

@registry.register(
    name="delete_tenant_object",
    not_settable=("NS-16",),
    domain="cisco_aci",
    description=(
        "Delete one object inside a Tenant: a VRF, bridge domain, EPG, contract, filter, "
        "L3Out, route map, match rule, VRF route leak, OSPF/ND/DPP/PIM/IGMP/custom-QoS "
        "policy, or an L4-L7 device / service graph / PBR policy / health group / IP SLA "
        "policy. REFUSES while anything still references the object, and names every "
        "reference, because a dangling reference fails the next pipeline. Remove those "
        "first. The APIC object is removed by the next pipeline run, after the manual "
        "apply approval."
    ),
    schema=DeleteTenantObjectRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def delete_tenant_object(request: DeleteTenantObjectRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_tenant_object(
        tenant=request.tenant, kind=request.kind, name=request.name,
        application_profile=request.application_profile, l3out=request.l3out,
    )


@registry.register(
    name="delete_fabric_object",
    not_settable=("NS-16",),
    domain="cisco_aci",
    description=(
        "Delete one fabric-wide access/AAA policy object from a Location: VLAN pool, "
        "physical / L3 / VMM domain, AEP, leaf interface policy group, pod policy group, "
        "leaf interface profile, interface selector, access port profile, leaf profile, "
        "security domain or local user. REFUSES while anything still references it -- "
        "including EPGs, L3Outs and L4-L7 devices in ANY tenant for domains -- and names "
        "each reference. Removes every entry of that name, so it also clears duplicates."
    ),
    schema=DeleteFabricObjectRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def delete_fabric_object(request: DeleteFabricObjectRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_fabric_object(kind=request.kind, name=request.name, location=request.location)


@registry.register(
    name="unbind_epg_contract",
    domain="cisco_aci",
    description="Remove a provided or consumed contract from an EPG. Inverse of bind_epg_contract.",
    schema=UnbindEpgContractRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def unbind_epg_contract(request: UnbindEpgContractRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.unbind_epg_contract(
        tenant=request.tenant, application_profile=request.application_profile,
        epg=request.epg, contract=request.contract, relation=request.relation,
    )


@registry.register(
    name="unbind_epg_domain",
    domain="cisco_aci",
    description="Remove a physical or VMM domain binding from an EPG. Inverse of bind_epg_domain.",
    schema=UnbindEpgDomainRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def unbind_epg_domain(request: UnbindEpgDomainRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.unbind_epg_domain(
        tenant=request.tenant, application_profile=request.application_profile,
        epg=request.epg, domain=request.domain, domain_type=request.domain_type,
    )


@registry.register(
    name="delete_tenant",
    domain="cisco_aci",
    description=(
        "Delete a whole Tenant from Nautobot together with its VRFs, bridge domains and "
        "EPGs. `confirm` must repeat the name. Never deletes the ACI system tenants "
        "(common, infra, mgmt), and refuses a tenant that also owns devices or IP "
        "addresses. The APIC tenant -- and everything in it -- is destroyed by the next "
        "pipeline run once the apply is approved; review that plan."
    ),
    schema=DeleteTenantRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def delete_tenant(request: DeleteTenantRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_tenant(request.name)


# ---------------------------------------------------------------------------
# Remove ONE child (ADR-023, adoption of hand-made deletions; also plain Day-2)
# ---------------------------------------------------------------------------

_LIVE_REMOVE_ONE = (
    "Live 2026-11-13 over the real MCP protocol against the lab Nautobot (tenant sales): a throwaway "
    "filter entry (Web_Fltr), contract subject (FW_Ct) and external subnet (Nexus_ExtNet) were each "
    "added with the existing create tool and removed with this one; the tenant's intent was "
    "byte-identical afterwards. Four refusals wrote nothing (last entry, unknown entry, last "
    "subject, unknown subnet). Nautobot only: none of it was applied to the APIC."
)

@registry.register(
    name="delete_filter_entry",
    domain="cisco_aci",
    description=(
        "Remove ONE entry from an existing Filter; the other entries and the filter stay. Refused "
        "for the filter's last entry (delete the filter with delete_tenant_object kind=filter). "
        "To change an entry, call create_filter_entry with the same entry name: it replaces in place. "
        "Stored on the Tenant, so the tenant webhook starts a pipeline."
    ),
    schema=DeleteFilterEntryRequest,
    evidence="live-verified",
    evidence_note=_LIVE_REMOVE_ONE,
)
def delete_filter_entry(request: DeleteFilterEntryRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_filter_entry(
        tenant=request.tenant, filter_name=request.filter_name, entry_name=request.entry_name)


@registry.register(
    name="delete_contract_subject",
    domain="cisco_aci",
    description=(
        "Remove ONE Subject from an existing Contract; the other subjects, the contract and its "
        "filters stay. Refused for the contract's last subject (delete the contract with "
        "delete_tenant_object kind=contract). To change a subject, call create_contract_subject "
        "with the same name: it replaces in place. Stored on the Tenant, so the tenant webhook "
        "starts a pipeline."
    ),
    schema=DeleteContractSubjectRequest,
    evidence="live-verified",
    evidence_note=_LIVE_REMOVE_ONE,
)
def delete_contract_subject(request: DeleteContractSubjectRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.delete_contract_subject(tenant=request.tenant, contract=request.contract, subject=request.name)


@registry.register(
    name="update_contract",
    domain="cisco_aci",
    description=(
        "Change an existing Contract's scope ('context' = the VRF, 'tenant', 'application-profile', "
        "'global') and/or its description, in place: its subjects and filters stay exactly as they "
        "are. Use this, not create_contract, to change the scope of a contract that has subjects: "
        "create_contract rewrites the contract with one subject. Refused when the contract does not "
        "exist or already has the values given. Stored on the Tenant, so the tenant webhook starts "
        "a pipeline."
    ),
    schema=UpdateContractRequest,
    evidence="live-verified",
    evidence_note=(
        "Live 2026-11-24 on the lab VM: called over the real MCP protocol by the VS Code agent as step C2 "
        "of the VRF route-leaking NIP (WebServices_Ct scope context -> tenant, tenant sales). Nautobot "
        "kept both subjects; pipeline 279 planned only the scope change for the contract, was approved "
        "and applied, and the APIC then held scope tenant with WebServices_Ct-subj and Web_Ports_Subj, "
        "filter relations formed; verify_apic_faults: no new configuration fault. Refusals (unknown "
        "contract, value already set) checked live 2026-11-23 with nothing written."
    ),
)
def update_contract(request: UpdateContractRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.update_contract(tenant=request.tenant, name=request.name, scope=request.scope,
                                    description=request.description)


@registry.register(
    name="remove_external_epg_subnet",
    domain="cisco_aci",
    description=(
        "Remove ONE subnet from an L3Out external EPG; the EPG and its other subnets stay. With "
        "scope import-security that subnet stops classifying traffic into the EPG, so contracts no "
        "longer apply to it. Stored on the Tenant, so the tenant webhook starts a pipeline."
    ),
    schema=RemoveExternalEpgSubnetRequest,
    evidence="live-verified",
    evidence_note=_LIVE_REMOVE_ONE,
)
def remove_external_epg_subnet(request: RemoveExternalEpgSubnetRequest, *, nautobot: NautobotClient) -> dict:
    return nautobot.remove_external_epg_subnet(
        tenant=request.tenant, l3out=request.l3out, external_epg=request.external_epg, ip=request.ip)
