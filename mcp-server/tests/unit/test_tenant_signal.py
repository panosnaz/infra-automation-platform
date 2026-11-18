"""A write to a tenant's VRF, Prefix or VLAN record marks the tenant, so the tenant webhook starts a pipeline.

Until 2026-11-18 those writes changed Nautobot and started nothing (the webhook fires on Tenant
records only, by choice). The change then waited for someone else's pipeline, whose approver saw a
change they had not made.
"""
from __future__ import annotations

import inspect
import re

import pytest

import mcp_server.tools.aci  # noqa: F401  registers the ACI tools
from mcp_server import tenant_signal
from mcp_server.clients.nautobot import INTENT_CHANGE_FIELD, NautobotClient
from mcp_server.clients.nautobot_lifecycle import DEPLOY_NOT_TRIGGERED, DEPLOY_VIA_TENANT
from mcp_server.errors import NautobotError
from mcp_server.tools.registry import ToolSpec, registry

_PREFIX_NOTE = DEPLOY_NOT_TRIGGERED.format(what="Prefix (bridge domain subnet)")


# --- which tools ----------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(tenant_signal.MARKING_TOOLS))
def test_every_listed_tool_is_a_registered_aci_tool_with_a_tenant(name):
    spec = registry.get(name)
    assert spec is not None, f"{name} is not a registered tool"
    assert spec.domain == "cisco_aci"
    assert "tenant" in spec.schema.model_fields, f"{name} names no tenant to mark"


_NOT_TRIGGERED_FOR_TENANT_RECORDS = re.compile(
    r'(?:DEPLOY_NOT_TRIGGERED|_DEPLOY_OBJECT)\.format\(what="(?:VRF|VLAN|Prefix)')


def _source(fn) -> str:
    try:
        return inspect.getsource(fn)
    except (OSError, TypeError):
        return ""


def _client_sources(name: str, seen: set | None = None) -> list[str]:
    """A client method's source and its own self.<helper>() calls' (the vzAny note is in a helper)."""
    seen = set() if seen is None else seen
    if name in seen:
        return []
    seen.add(name)
    src = _source(getattr(NautobotClient, name, None))
    out = [src]
    for helper in set(re.findall(r"self\.([a-z_]+)\(", src)):
        if hasattr(NautobotClient, helper):
            out += _client_sources(helper, seen)
    return out


def _sources_of(spec) -> list[str]:
    handler = _source(spec.handler)
    out = [handler]
    for method in set(re.findall(r"nautobot\.([a-z_]+)\(", handler)):
        out += _client_sources(method)
    return out


def test_every_tool_that_reports_a_vrf_prefix_or_vlan_write_is_listed():
    """The guard against a new tool forgetting the list: if its handler, or a client method it calls,
    says the write is on a VRF, Prefix or VLAN record, the tool must mark its tenant."""
    missing = []
    for spec in registry.catalogue():
        if spec.domain != "cisco_aci" or "tenant" not in spec.schema.model_fields:
            continue
        if any(_NOT_TRIGGERED_FOR_TENANT_RECORDS.search(s) for s in _sources_of(spec)) \
                and spec.name not in tenant_signal.MARKING_TOOLS:
            missing.append(spec.name)
    assert not missing, f"these tools write a VRF, Prefix or VLAN record but do not mark the tenant: {missing}"


def test_the_guard_finds_the_tools_it_should():
    """The scan above is only useful if it sees the notes: it must find most of the list itself."""
    found = set()
    for name in tenant_signal.MARKING_TOOLS:
        if any(_NOT_TRIGGERED_FOR_TENANT_RECORDS.search(s) for s in _sources_of(registry.get(name))):
            found.add(name)
    assert {"update_vrf", "update_epg", "add_bridge_domain_subnet", "remove_bridge_domain_subnet",
            "delete_tenant_object", "bind_vzany_contract", "update_bridge_domain"} <= found, found


def test_tools_that_write_only_the_tenant_or_the_location_are_not_listed():
    assert not {"create_tenant", "create_contract", "create_filter", "create_whole_l3out",
                "create_vlan_pool", "start_pipeline", "adopt_gui_change"} & tenant_signal.MARKING_TOOLS


# --- the rule -------------------------------------------------------------------------

@pytest.mark.parametrize("tool, result, expected", [
    ("add_bridge_domain_subnet", {"deploy": _PREFIX_NOTE}, True),
    ("create_vrf", {"vrf": {"name": "v"}}, True),                       # a legacy tool with no note
    ("delete_tenant_object", {"kind": "contract", "deploy": DEPLOY_VIA_TENANT}, False),  # wrote the Tenant
    ("update_vrf", {"changed": {}}, False),                              # nothing changed
    ("update_epg", {"changed": False}, False),
    ("update_epg", {"changed": {"description": "x"}}, True),
    ("create_contract", {"deploy": DEPLOY_VIA_TENANT}, False),           # not a listed tool
    ("create_vlan_pool", {"deploy": "Location"}, False),
    ("create_vrf", None, False),
])
def test_when_a_tenant_is_marked(tool, result, expected):
    assert tenant_signal.needs_mark(tool, result) is expected


class _MarkingClient:
    def __init__(self, fail=None):
        self.marks, self.fail = [], fail

    def mark_tenant_changed(self, tenant, tool):
        if self.fail:
            raise self.fail
        self.marks.append((tenant, tool))
        return "stamp"


def test_a_mark_says_a_pipeline_starts_and_a_failed_one_says_ask():
    ok = _MarkingClient()
    note = tenant_signal.mark(ok, "sales", "create_epg")
    assert ok.marks == [("sales", "create_epg")]
    assert "webhook starts a pipeline" in note and "'sales'" in note
    note = tenant_signal.mark(_MarkingClient(fail=NautobotError("Tenant 'x' not found in Nautobot")), "x", "create_epg")
    assert "NO pipeline starts by itself" in note and "start_pipeline" in note and "not found" in note


# --- the dispatcher (main.py) -----------------------------------------------------------

from pydantic import BaseModel  # noqa: E402


class _Req(BaseModel):
    tenant: str


class _Capture:
    def tool(self, name, description):
        def _wrap(fn):
            self.fn = fn
            return fn
        return _wrap


def _dispatch(name, handler, client):
    pytest.importorskip("mcp.server.mcpserver")  # the 2.x SDK: in the server container and the dev venv
    from mcp_server.main import _register_with_mcp
    server = _Capture()
    _register_with_mcp(server, ToolSpec(name=name, domain="cisco_aci", description="x", schema=_Req,
                                        handler=handler), {"nautobot": client})
    return server.fn


def test_the_dispatcher_marks_the_tenant_once_after_a_listed_write():
    client = _MarkingClient()
    fn = _dispatch("add_bridge_domain_subnet", lambda request, nautobot: {"deploy": _PREFIX_NOTE}, client)
    result = fn(tenant="sales")
    assert client.marks == [("sales", "add_bridge_domain_subnet")]
    assert "webhook starts a pipeline" in result["deploy"]


def test_the_dispatcher_does_not_mark_after_a_failed_write():
    client = _MarkingClient()

    def handler(request, nautobot):
        raise NautobotError("Bridge domain 'x' not found")
    fn = _dispatch("add_bridge_domain_subnet", handler, client)
    from mcp.server.mcpserver.exceptions import ToolError
    with pytest.raises(ToolError):
        fn(tenant="sales")
    assert client.marks == []


def test_the_dispatcher_does_not_mark_when_the_tenant_itself_was_written():
    client = _MarkingClient()
    fn = _dispatch("delete_tenant_object", lambda request, nautobot: {"deploy": DEPLOY_VIA_TENANT}, client)
    assert fn(tenant="sales")["deploy"] == DEPLOY_VIA_TENANT
    assert client.marks == [], "a second Tenant update would start a second pipeline"


def test_the_dispatcher_leaves_unlisted_tools_alone():
    client = _MarkingClient()
    _dispatch("create_contract", lambda request, nautobot: {"ok": True}, client)(tenant="sales")
    assert client.marks == []


# --- the client ---------------------------------------------------------------------------

class _Tenant:
    def __init__(self):
        self.updates = []

    def update(self, data):
        self.updates.append(data)
        return True


class _Api:
    def __init__(self, tenants):
        tenancy = type("T", (), {})()
        tenancy.tenants = type("E", (), {"get": staticmethod(lambda name: tenants.get(name))})()
        self.tenancy = tenancy


def test_the_client_sends_only_the_mark_field_with_a_new_stamp():
    tenant = _Tenant()
    client = NautobotClient.__new__(NautobotClient)
    client._api = _Api({"sales": tenant})
    stamp = client.mark_tenant_changed("sales", "create_epg")
    assert tenant.updates == [{"custom_fields": {INTENT_CHANGE_FIELD: stamp}}]
    assert stamp.endswith(" create_epg") and stamp[:4].isdigit()


def test_the_client_refuses_an_unknown_tenant():
    client = NautobotClient.__new__(NautobotClient)
    client._api = _Api({})
    with pytest.raises(NautobotError, match="not found"):
        client.mark_tenant_changed("nobody", "create_epg")
