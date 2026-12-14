"""create_whole_l3out: one whole L3Out written to Nautobot in one call.

The per-part tools (create_bgp_l3out, create_l3out_node_profile, ...) build an L3Out in several
writes, each a Tenant update that fires the webhook and starts a pipeline. This one writes the whole
L3Out at once: one webhook, one pipeline, never half an L3Out. Adoption of a hand-made L3Out uses it
(platform/ansible/aci/executor/drift.py); it also serves to recreate an L3Out from a saved copy.

Imported by tools/aci.py, so importing the ACI tools registers it too.
"""
from __future__ import annotations

from mcp_server.clients.nautobot import NautobotClient
from mcp_server.clients.nautobot_lifecycle import DEPLOY_VIA_TENANT
from mcp_server.schemas.aci_l3out_whole import CreateWholeL3OutRequest
from mcp_server.tools.registry import registry


def _clean(value):
    """The stored shape: no None values and no empty lists (False and 0 are settings and stay)."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items() if v is not None and v != []}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


@registry.register(
    name="create_whole_l3out",
    domain="cisco_aci",
    description=(
        "Create one whole L3Out in Nautobot in a single write: VRF, L3 domain, routing protocol (BGP, OSPF or "
        "none), external EPGs with subnets, contracts and route-control profiles, node profiles with border "
        "leaves and static routes, interface profiles with single-port interfaces and BGP peers, OSPF per "
        "interface profile, and route-control profiles. One write fires the tenant webhook once, so one "
        "pipeline starts. Refused if an L3Out of that name exists, or if any part is something the Ansible "
        "executor cannot run (loopbacks, vPC or floating SVIs, EIGRP, set rules, ...). A BGP peer may carry "
        "password_ref, a Vault reference name -- never the password itself. The VRF, L3 domain, contracts, "
        "OSPF interface policies and match rules it names must already be in Nautobot."
    ),
    schema=CreateWholeL3OutRequest,
    not_settable=("NS-29",),
    evidence="live-verified",
    evidence_note=(
        "Live 2026-11-17 on the lab VM over the real MCP protocol, as the one write of adopt_gui_change: a throwaway L3Out built by hand on the APIC (tenant sales: BGP, one border leaf with a static route, an SVI, one peer with a password, one external EPG providing a contract) was reported by pipeline 174 as one proposal; the call wrote it in one Nautobot write with the peer's password reference; pipeline 175 planned only the owner label on its 11 objects and applied it (faults 26 -> 26, no password sent); removed with delete_tenant_object, pipeline 178 pruned exactly it (faults back to 25). The schema's refusals are unit-tested only."
    ),
)
def create_whole_l3out(request: CreateWholeL3OutRequest, *, nautobot: NautobotClient) -> dict:
    result = nautobot.create_whole_l3out(tenant=request.tenant, l3out=_clean(request.l3out.model_dump()))
    return {**result, "deploy": DEPLOY_VIA_TENANT}
