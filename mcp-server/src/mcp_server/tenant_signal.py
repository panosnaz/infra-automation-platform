"""After a write to a tenant's VRF, Prefix or VLAN records, mark the Tenant so a pipeline starts.

Nautobot's pipeline webhook fires on Tenant records only, on purpose: IPAM records are also
changed by things outside the platform (SSoT sync, other teams), and a webhook on them would
start pipelines nobody asked for. But the platform stores VRFs as VRF records, bridge-domain
subnets as Prefix records and EPGs as VLAN records, so until 2026-11-18 those tools changed
Nautobot and started nothing: the change waited for someone else's pipeline, whose approver
then saw a change they had not made.

Now the server stamps `last_intent_change` on the tenant right after such a write, and that
one Tenant update fires the webhook: one platform change, one pipeline, routed by the
tenant's name like any other. Changes made outside the platform still start nothing.

Used by main.py (every tool call) and by adopt_gui_change (once for all its steps).
"""
from __future__ import annotations

import logging

from mcp_server.clients.nautobot_lifecycle import DEPLOY_VIA_TENANT

logger = logging.getLogger(__name__)

# The ACI tools whose write lands on a tenant's VRF, Prefix or VLAN record rather than on the
# Tenant. tests/unit/test_tenant_signal.py checks every name is a registered tool with a `tenant`
# field, and that every tool reporting such a write is listed. The EVPN tools are left out while
# EVPN is dormant (ADR-021 section 24): an EVPN run is started only when asked for.
MARKING_TOOLS = frozenset({
    "create_vrf", "update_vrf",
    "create_bridge_domain", "update_bridge_domain",
    "add_bridge_domain_subnet", "remove_bridge_domain_subnet",
    "create_epg", "update_epg",
    "bind_epg_contract", "unbind_epg_contract",
    "bind_epg_domain", "unbind_epg_domain",
    "create_static_path_binding", "unbind_epg_static_path",
    "bind_vzany_contract", "unbind_vzany_contract",
    "delete_tenant_object",  # an EPG, VRF or bridge domain; its other kinds write the Tenant itself
})

DEPLOY_MARKED = (
    "Stored outside the Tenant record (VRF, Prefix or VLAN); the server then marked tenant '{tenant}' "
    "as changed, so Nautobot's tenant webhook starts a pipeline; the APIC changes after the manual "
    "apply approval."
)
MARK_FAILED = (
    "Stored in Nautobot, but marking tenant '{tenant}' as changed failed ({error}), so NO pipeline "
    "starts by itself. Ask the person whether to start one (start_pipeline)."
)


def wrote_tenant(result) -> bool:
    """The write itself updated the Tenant record, so the webhook has already fired."""
    return isinstance(result, dict) and result.get("deploy") == DEPLOY_VIA_TENANT


def needs_mark(tool: str, result) -> bool:
    """A listed tool wrote a VRF, Prefix or VLAN record, and the Tenant was not written."""
    if tool not in MARKING_TOOLS or not isinstance(result, dict) or wrote_tenant(result):
        return False
    return result.get("changed") not in (False, {}, [])  # an update that changed nothing


def mark(nautobot, tenant: str, tool: str) -> str:
    """Stamp the tenant; returns the deploy note to give the caller. Never raises: the write is
    already stored, and what the caller needs to know is whether a pipeline will start."""
    try:
        nautobot.mark_tenant_changed(tenant, tool)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not mark tenant %r changed after %s: %s", tenant, tool, exc)
        return MARK_FAILED.format(tenant=tenant, error=type(exc).__name__ if not str(exc) else str(exc))
    return DEPLOY_MARKED.format(tenant=tenant)
