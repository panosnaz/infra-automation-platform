"""Approved adoption of hand-made APIC changes into Nautobot (ADR-023).

Intent flows one way: Nautobot -> YAML -> APIC. A change someone made in the APIC GUI is therefore
undone by the next approved run, unless a person decides to keep it. These two tools are that
decision, made explicit:

  list_gui_changes   read-only; the report the pipeline's ansible_owner_plan job wrote
                     (platform/ansible/aci/executor/drift.py)
  adopt_gui_change   writes ONE difference into Nautobot, through the existing typed tool the
                     report proposes, after a named person approved it
  start_pipeline     starts the pipeline after a named person said yes; needed because a subnet or
                     EPG write fires no webhook. The run still stops at the manual approval gate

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
from mcp_server import tenant_signal
from mcp_server.errors import ValidationError
from mcp_server.schemas.aci_adoption import AdoptGuiChangeRequest, ListGuiChangesRequest, StartPipelineRequest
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
    "delete_filter_entry", "delete_contract_subject", "remove_external_epg_subnet",
    "create_contract",   # only as the first step of a whole hand-made contract (proposal "then")
    "create_whole_l3out",
})


def _with_password_refs(arguments: dict, refs: dict[str, str]) -> dict:
    """The proposed whole L3Out with each named peer's password reference set. Every address must
    be a peer of this L3Out; a reference is a name, checked by the tool's own schema afterwards."""
    l3out = arguments.get("l3out") if isinstance(arguments.get("l3out"), dict) else {}
    peers = [p for n in l3out.get("node_profiles") or [] for i in n.get("interface_profiles") or []
             for x in i.get("interfaces") or [] for p in x.get("bgp_peers") or []]
    unknown = sorted(set(refs) - {p.get("ip") for p in peers})
    if unknown:
        raise ValidationError(f"bgp_password_refs names {unknown}, which are not BGP peers of this L3Out")
    for p in peers:
        if p.get("ip") in refs:
            p["password_ref"] = refs[p["ip"]]
    return arguments


def _load(gitlab: GitLabClient, pipeline_id: int | None) -> dict:
    """{"found": True, pipeline, report, apply_status, newer} or {"found": False, reason}."""
    pipeline = (gitlab.latest_run_pipeline(domain="aci") if pipeline_id is None
                else gitlab.pipeline(pipeline_id, domain="aci"))
    if pipeline is None:
        return {"found": False, "reason": f"pipeline {pipeline_id} not found, or it did not run the ACI pipeline"}
    jobs = gitlab.pipeline_jobs(pipeline["id"])
    plan = next((j for j in jobs if j["name"] == _PLAN_JOB), None)
    text = gitlab.job_artifact_file(plan["id"], _REPORT) if plan and plan["status"] == "success" else None
    if text is None:
        return {"found": False, "pipeline_id": pipeline["id"],
                "reason": f"pipeline {pipeline['id']} has no {_REPORT} (its {_PLAN_JOB} job did not succeed, "
                          "the artifact expired, or the pipeline predates this report)"}
    apply = next((j["status"] for j in jobs if j["name"] == _APPLY_JOB), None)
    newer = next((p["id"] for p in sorted(gitlab.recent_run_pipelines(domain="aci"), key=lambda p: p["id"])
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
    """What happens after the write. The note says whether a pipeline starts by itself: a Tenant
    write fires the webhook; a subnet, EPG or VRF write did not (found live 2026-11-13) until the
    server began marking the tenant after it (tenant_signal.py, 2026-11-18)."""
    deploy = result.get("deploy") if isinstance(result, dict) else None
    check = ("The next pipeline's Ansible dry run should show no change for this object, other than the "
             "owner label on an object added by hand.")
    ask = ("ASK the person whether to start the pipeline now; only after their yes, call start_pipeline with "
           "their name. Never start it on your own.")
    if deploy and "webhook starts a pipeline" in deploy:
        return f"{deploy} {check} Do not start another one."
    return (f"{deploy} {check} {ask}" if deploy
            else f"The change reaches the APIC on the next pipeline run. If no pipeline started by itself: {check} {ask}")


_ACTIVE = frozenset({"created", "pending", "preparing", "running", "waiting_for_resource"})


@registry.register(
    name="start_pipeline",
    domain="cisco_aci",
    description=(
        "Start the ACI pipeline on the platform's branch, the same way Nautobot's webhook does. Use it "
        "when a Nautobot change did not start a pipeline by itself: the tool's reply says so (fabric-wide "
        "policies on the Location, node management addresses, or a tenant mark that failed). Tenant, "
        "VRF, subnet and EPG changes start one by themselves. ALWAYS ask the person first, every time, with a plain question such as 'Shall I "
        "start the pipeline now?', and call this only after they answer yes, passing their name. An "
        "earlier yes, or approval of something else (an adoption, a create), does NOT count. The "
        "pipeline runs its checks and plans and then STOPS at the manual approval gate: this tool "
        "cannot approve or apply anything, a person does that in GitLab. Refused while another "
        "pipeline is still running on the branch."
    ),
    schema=StartPipelineRequest,
    evidence="live-verified",
    evidence_note=(
        "Live 2026-11-13 on the shared lab VM, over the real MCP protocol: after a person's yes it started "
        "pipeline 111 (source 'trigger') on the platform's branch; the run stopped at the manual gate, was "
        "approved by hand and applied one owner label (faults 25 -> 25). The refusals are unit-tested only."
    ),
)
def start_pipeline(request: StartPipelineRequest, *, nautobot: NautobotClient, gitlab: GitLabClient) -> dict:
    trigger = nautobot.pipeline_trigger()
    # Only ACI runs: an EVPN pipeline is a separate pipeline and does not hold this one up.
    busy = next((p for p in gitlab.recent_run_pipelines(domain="aci")
                 if p.get("ref") == trigger["ref"] and p.get("status") in _ACTIVE), None)
    if busy:
        raise ValidationError(f"pipeline {busy['id']} is still {busy['status']} on {trigger['ref']}: wait for it "
                              "to reach the approval gate (or finish), then read its report instead of starting another")
    started = gitlab.trigger_pipeline(trigger["url"], trigger["ref"],
                                      {"TRIGGER_SOURCE": "mcp_start_pipeline", "CONFIRMED_BY": request.confirmed_by})
    return {
        "started": True,
        "pipeline_id": started["id"],
        "ref": started.get("ref") or trigger["ref"],
        "web_url": started.get("web_url"),
        "confirmed_by": request.confirmed_by,
        "next": "The pipeline runs its checks and plans, then stops at the manual approval gate. Nothing reaches "
                "the APIC until a person approves terraform_apply in GitLab, in this run's ACI child pipeline (the "
                "parent only starts it). When the plans are done, "
                "list_gui_changes and get_plan_changes show what this run would do.",
    }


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
        "Nautobot write; for a whole hand-made contract several ordered writes, all checked before "
        "the first is made), nothing else. Refused when the difference is report-only, when the intent "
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
    # One approval may cover several ordered steps (a whole hand-made contract): the proposal's own
    # tool call, then proposal["then"]. EVERY step is checked before the FIRST is written.
    then = proposal.get("then") or []
    raw_steps = [proposal, *(then if isinstance(then, list) else [then])]
    needs = set(proposal.get("needs_from_approver") or {})
    steps = []
    for number, step in enumerate(raw_steps, start=1):
        if not isinstance(step, dict) or not isinstance(step.get("arguments") or {}, dict):
            raise ValidationError(f"step {number} of the proposal is malformed; refusing the whole adoption")
        tool = step.get("tool")
        spec = registry.get(tool) if tool in ADOPTION_TOOLS else None
        if spec is None:
            raise ValidationError(f"'{tool}' is not an adoption tool; refusing to call it from a report")
        arguments = dict(step.get("arguments") or {})
        if number == 1:
            if needs - {"vid"}:
                raise ValidationError("the approver can supply only a VLAN ID; this report asks for "
                                      f"{sorted(needs - {'vid'})}. Refusing")
            if "vid" in needs:
                if request.vlan_id is None:
                    raise ValidationError(
                        f"difference {request.change_id} needs vlan_id: Nautobot stores an EPG as a VLAN "
                        "record and the APIC's EPG has no VLAN ID. Ask the approver for it")
                arguments["vid"] = request.vlan_id
            elif request.vlan_id is not None:
                raise ValidationError(f"difference {request.change_id} takes no vlan_id; leave it out")
            if request.bgp_password_refs:
                if tool != "create_whole_l3out":
                    raise ValidationError(f"difference {request.change_id} takes no bgp_password_refs; leave it out")
                arguments = _with_password_refs(json.loads(json.dumps(arguments)), request.bgp_password_refs)
        try:
            inner = spec.schema.model_validate(arguments, strict=False, extra="forbid")
        except PydanticValidationError as exc:
            raise ValidationError(f"the proposed arguments do not fit {tool}: {exc.errors()[0]['msg']}") from exc
        steps.append((tool, spec, arguments, inner))

    done = []
    for number, (tool, spec, arguments, inner) in enumerate(steps, start=1):
        wanted = set(inspect.signature(spec.handler).parameters) - {"request"}
        deps = {k: v for k, v in {"nautobot": nautobot, "gitlab": gitlab}.items() if k in wanted}
        try:
            result = spec.handler(inner, **deps)
        except Exception as exc:  # noqa: BLE001 - whatever it is, say what was and was not written
            if number == 1:
                raise
            raise ValidationError(
                f"step {number} of {len(steps)} ({tool}) failed: {exc}. ALREADY in Nautobot: "
                f"{', '.join(d['tool'] for d in done)}. NOT written: {', '.join(s[0] for s in steps[number - 1:])}. "
                "Nautobot now holds part of this change: tell the person, and finish or undo it with the "
                "named tools before any pipeline is approved") from exc
        done.append({"tool": tool, "arguments": arguments, "result": result})
    # One adoption, one pipeline: a step that wrote a VRF, Prefix or VLAN record does not fire the
    # tenant webhook, so the tenant is marked once for all steps (tenant_signal.py) -- unless a step
    # wrote the Tenant record itself, whose webhook has already fired: a mark would start a second.
    marking = [d for d in done if tenant_signal.needs_mark(d["tool"], d["result"])]
    # Every adoption tool outside MARKING_TOOLS stores on the Tenant record (contracts, filters,
    # external EPG subnets, whole L3Outs), whether or not its reply says so.
    tenant_written = next((d["result"] for d in done if tenant_signal.wrote_tenant(d["result"])
                           or d["tool"] not in tenant_signal.MARKING_TOOLS), None)
    if marking and tenant_written is None:
        deploy_from = {"deploy": tenant_signal.mark(nautobot, marking[0]["arguments"].get("tenant"), marking[0]["tool"])}
    else:
        deploy_from = tenant_written or done[-1]["result"]
    tool, arguments, result = done[0]["tool"], done[0]["arguments"], done[0]["result"]
    return {
        "adopted": True,
        "change_id": request.change_id,
        "pipeline_id": request.pipeline_id,
        "approved_by": request.approved_by,
        "description": change.get("description"),
        "written_with": tool,
        "arguments": arguments,
        "result": result,
        "steps": done,
        "deploy": deploy_from.get("deploy") if isinstance(deploy_from, dict) else None,
        "next": _next(deploy_from),
    }
