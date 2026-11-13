"""Approved adoption of hand-made APIC changes into Nautobot (ADR-023).

Intent flows one way: Nautobot -> YAML -> APIC. A change someone made in the APIC GUI is therefore
undone by the next approved run, unless a person decides to keep it. These two tools are that
decision, made explicit:

  list_gui_changes   read-only; the report the pipeline's ansible_owner_plan job wrote
                     (platform/ansible/aci/executor/drift.py)
  adopt_gui_change   writes ONE difference into Nautobot, through the existing typed tool the
                     report proposes, after a named person approved it

Nothing is copied silently. The report is a pipeline artifact and is treated as input, not as an
instruction: only the tools listed in ADOPTION_TOOLS can be called, and the proposed arguments
must pass that tool's own schema. A difference no tool can express is reported only.

Imported by tools/aci.py, so importing the ACI tools registers these too.
"""
from __future__ import annotations

import inspect
import json

from pydantic import ValidationError as PydanticValidationError

from mcp_server.clients.gitlab import GitLabClient
from mcp_server.clients.nautobot import NautobotClient
from mcp_server.errors import ValidationError
from mcp_server.schemas.aci_adoption import AdoptGuiChangeRequest, ListGuiChangesRequest
from mcp_server.tools.registry import registry

_PLAN_JOB = "ansible_owner_plan"
_APPLY_JOB = "terraform_apply"
_REPORT = "gui-changes.json"
_LIVE = (
    "Live 2026-11-13 on the shared lab VM, over the real MCP protocol: pipeline 102 reported two deliberate hand-made changes in tenant sales (a BD subnet added, an EPG description changed); list_gui_changes returned both; adopt_gui_change wrote both into Nautobot with a named approver; pipeline 103 then reported 0 differences and its apply changed only the subnet's owner label (faults 25 -> 25); pipeline 105 undid both. Refusals are unit-tested only."
)

# The only tools an adoption may call. Each writes one narrow thing to Nautobot.
ADOPTION_TOOLS = frozenset({
    "add_bridge_domain_subnet", "remove_bridge_domain_subnet",
    "bind_epg_contract", "unbind_epg_contract",
    "bind_epg_domain", "unbind_epg_domain",
    "update_epg", "delete_tenant_object",
    "add_external_epg_subnet", "set_external_epg_subnet_scope",
    "create_static_path_binding", "unbind_epg_static_path",
    "create_filter", "create_filter_entry", "create_contract_subject",
    "create_epg",
})


def _load(gitlab: GitLabClient, pipeline_id: int | None) -> dict:
    """{"found": True, pipeline, report, apply_status, newer} or {"found": False, reason}."""
    pipeline = gitlab.latest_run_pipeline() if pipeline_id is None else gitlab.pipeline(pipeline_id)
    if pipeline is None:
        return {"found": False, "reason": f"pipeline {pipeline_id} not found"}
    jobs = gitlab.pipeline_jobs(pipeline["id"])
    plan = next((j for j in jobs if j["name"] == _PLAN_JOB), None)
    text = gitlab.job_artifact_file(plan["id"], _REPORT) if plan and plan["status"] == "success" else None
    if text is None:
        return {"found": False, "pipeline_id": pipeline["id"],
                "reason": f"pipeline {pipeline['id']} has no {_REPORT} (its {_PLAN_JOB} job did not succeed, "
                          "the artifact expired, or the pipeline predates this report)"}
    apply = next((j["status"] for j in jobs if j["name"] == _APPLY_JOB), None)
    newer = next((p["id"] for p in sorted(gitlab.recent_run_pipelines(), key=lambda p: p["id"])
                  if p["id"] > pipeline["id"] and p.get("ref") == pipeline.get("ref")), None)
    return {"found": True, "pipeline": pipeline, "report": json.loads(text), "apply_status": apply, "newer": newer}


def _blocked(loaded: dict) -> str | None:
    """Why this report must not be adopted from, or None."""
    pid = loaded["pipeline"]["id"]
    if loaded["newer"] is not None:
        return (f"newer pipeline {loaded['newer']} ran on the same branch after pipeline {pid}: "
                "read its report with list_gui_changes")
    if loaded["apply_status"] == "success":
        return (f"pipeline {pid} was already applied, so the APIC no longer matches this report: "
                "start a new pipeline and read its report")
    return None


def _next(result) -> str:
    """What happens after the write. The tool that wrote knows whether its record fires the webhook
    (a subnet or EPG record does not: found live 2026-11-13), so its own note comes first."""
    deploy = result.get("deploy") if isinstance(result, dict) else None
    check = ("The next pipeline's Ansible dry run should show no change for this object, other than the "
             "owner label on an object added by hand.")
    return f"{deploy} {check}" if deploy else f"The change reaches the APIC on the next pipeline run. {check}"


@registry.register(
    name="list_gui_changes",
    domain="cisco_aci",
    description=(
        "Read-only. List where the APIC differs from Nautobot for the Ansible-owned objects (EPGs, "
        "bindings, subnets, contracts, filters, L3Outs), from a pipeline's ansible_owner_plan job: "
        "objects added on the APIC by hand, settings changed by hand, objects deleted by hand. Each "
        "entry says which side changed (changed_side 'apic' = made by hand; 'nautobot' = intent not "
        "applied yet), whether it can be adopted into Nautobot, and with which tool call. Unless "
        "adopted, an approved run undoes a hand-made change or delete, and leaves an added object "
        "unmanaged. Show these to the person and let THEM decide; then use adopt_gui_change for each "
        "one they want to keep."
    ),
    schema=ListGuiChangesRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def list_gui_changes(request: ListGuiChangesRequest, *, gitlab: GitLabClient) -> dict:
    loaded = _load(gitlab, request.pipeline_id)
    if not loaded["found"]:
        return loaded
    blocked = _blocked(loaded)
    result = {
        "found": True,
        "pipeline_id": loaded["pipeline"]["id"],
        "summary": loaded["report"].get("summary") or {},
        "changes": loaded["report"].get("changes") or [],
        "can_adopt_from_this_report": blocked is None,
    }
    if blocked:
        result["warning"] = blocked
    return result


@registry.register(
    name="adopt_gui_change",
    domain="cisco_aci",
    description=(
        "Keep ONE hand-made APIC change by writing it into Nautobot, after a person approved it. "
        "Takes the pipeline_id and the id of one difference from list_gui_changes and the name of "
        "the approver; calls exactly the tool and arguments the report proposes (a narrow, typed "
        "Nautobot write), nothing else. Refused when the difference is report-only, when the intent "
        "changed on the Nautobot side, when a newer pipeline exists, or when the pipeline was "
        "already applied. Many of these writes (subnets, EPGs) do NOT start a pipeline by themselves: "
        "read 'next' in the reply. The next pipeline's plan should show no change for this object. "
        "NEVER call this without the person's explicit approval of that "
        "one difference, and never to 'clean up' a report."
    ),
    schema=AdoptGuiChangeRequest,
    evidence="live-verified",
    evidence_note=_LIVE,
)
def adopt_gui_change(request: AdoptGuiChangeRequest, *, nautobot: NautobotClient, gitlab: GitLabClient) -> dict:
    loaded = _load(gitlab, request.pipeline_id)
    if not loaded["found"]:
        raise ValidationError(loaded["reason"])
    blocked = _blocked(loaded)
    if blocked:
        raise ValidationError(blocked)
    change = next((c for c in loaded["report"].get("changes") or [] if c.get("id") == request.change_id), None)
    if change is None:
        raise ValidationError(
            f"no difference with id {request.change_id} in pipeline {request.pipeline_id}'s report; "
            "the APIC value may have changed since. Call list_gui_changes again")
    proposal = change.get("proposal")
    if not change.get("adoptable") or not proposal or change.get("changed_side") != "apic":
        raise ValidationError(
            f"difference {request.change_id} cannot be adopted: "
            f"{change.get('not_adoptable_reason') or 'the report proposes no Nautobot change for it'}")
    tool = proposal.get("tool")
    spec = registry.get(tool) if tool in ADOPTION_TOOLS else None
    if spec is None:
        raise ValidationError(f"'{tool}' is not an adoption tool; refusing to call it from a report")
    arguments = dict(proposal.get("arguments") or {})
    needs = set(proposal.get("needs_from_approver") or {})
    if needs - {"vid"}:
        raise ValidationError("the approver can supply only a VLAN ID; this report asks for "
                              f"{sorted(needs - {'vid'})}. Refusing")
    if "vid" in needs:
        if request.vlan_id is None:
            raise ValidationError(f"difference {request.change_id} needs vlan_id: Nautobot stores an EPG as a VLAN "
                                  "record and the APIC's EPG has no VLAN ID. Ask the approver for it")
        arguments["vid"] = request.vlan_id
    elif request.vlan_id is not None:
        raise ValidationError(f"difference {request.change_id} takes no vlan_id; leave it out")
    try:
        inner = spec.schema.model_validate(arguments, strict=False, extra="forbid")
    except PydanticValidationError as exc:
        raise ValidationError(f"the proposed arguments do not fit {tool}: {exc.errors()[0]['msg']}") from exc

    wanted = set(inspect.signature(spec.handler).parameters) - {"request"}
    deps = {k: v for k, v in {"nautobot": nautobot, "gitlab": gitlab}.items() if k in wanted}
    result = spec.handler(inner, **deps)
    return {
        "adopted": True,
        "change_id": request.change_id,
        "pipeline_id": request.pipeline_id,
        "approved_by": request.approved_by,
        "description": change.get("description"),
        "written_with": tool,
        "arguments": arguments,
        "result": result,
        "next": _next(result),
    }
