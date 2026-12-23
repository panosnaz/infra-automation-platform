"""Error messages must reach the agent.

The MCP SDK (2.x) shows the model only "Error executing tool <name>" for any
exception that is not its own ToolError. main.py raised this project's
MCPServerError, so every refusal and validation message was logged and never
shown -- found 2026-10-12, when the delete tools' refusals (which name what
still references an object) arrived over MCP with no text.

Needs the 2.x SDK, which is installed in the server container; skipped
elsewhere so the suite stays runnable offline.
"""
from __future__ import annotations

import pytest

pytest.importorskip("mcp.server.mcpserver")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from pydantic import BaseModel, field_validator  # noqa: E402

from mcp_server.errors import NautobotError  # noqa: E402
from mcp_server.main import _register_with_mcp  # noqa: E402
from mcp_server.tools.registry import ToolSpec  # noqa: E402


class _Req(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _lower(cls, v):
        if v != v.lower():
            raise ValueError("name must be lowercase")
        return v


class _CapturingServer:
    def tool(self, name, description):
        def _wrap(fn):
            self.fn = fn
            return fn
        return _wrap


def _registered(handler):
    server = _CapturingServer()
    spec = ToolSpec(name="t", domain="d", description="x", schema=_Req, handler=handler)
    _register_with_mcp(server, spec, {})
    return server.fn


def test_a_validation_message_reaches_the_caller():
    fn = _registered(lambda request: {})
    with pytest.raises(ToolError, match="name must be lowercase"):
        fn(name="UPPER")


def test_a_refusal_from_the_client_reaches_the_caller():
    def handler(request):
        raise NautobotError("Refusing to delete contract 'web': still referenced -- EPG 'app' provides it")

    with pytest.raises(ToolError, match="EPG 'app' provides it"):
        _registered(handler)(name="ok")


def test_a_crash_shows_only_its_type_not_its_contents():
    def handler(request):
        raise KeyError("internal-detail-that-must-not-leak")

    with pytest.raises(ToolError) as info:
        _registered(handler)(name="ok")
    assert "KeyError" in str(info.value)
    assert "internal-detail" not in str(info.value)


# --- what the agent is shown: a field's rules survive into the tool's schema -------------

def _real_server_with_every_tool():
    import mcp_server.main  # noqa: F401  (imports every tool module, filling the registry)
    from mcp.server.mcpserver import MCPServer

    from mcp_server.tools.registry import registry

    server = MCPServer(name="schema-probe")
    for spec in registry.catalogue():
        _register_with_mcp(server, spec, {})
    return server, registry


def _listed(server):
    import asyncio

    tools = asyncio.run(server.list_tools())
    return {t.name: (t.input_schema if hasattr(t, "input_schema") else t.inputSchema) for t in tools}


def test_every_aci_tool_with_a_description_shows_the_apic_rule():
    """Until 2026-12-16 a plain `description: str` field lost its rules on the way to the
    SDK (only `.annotation` was passed), so the agent saw the APIC's character rule on the
    optional descriptions and not on the others."""
    from mcp_server.schemas.apic_text import APIC_DESCRIPTION_MAX, APIC_DESCRIPTION_PATTERN

    server, registry = _real_server_with_every_tool()
    listed = _listed(server)
    assert len(listed) == len(registry.catalogue())
    checked = 0
    for spec in registry.catalogue():
        if spec.domain != "cisco_aci" or "description" not in spec.schema.model_fields:
            continue
        prop = listed[spec.name]["properties"]["description"]
        strings = [s for s in prop.get("anyOf", [prop]) if s.get("type") == "string"]
        assert strings and all(s.get("pattern") == APIC_DESCRIPTION_PATTERN for s in strings), spec.name
        assert all(s.get("maxLength") == APIC_DESCRIPTION_MAX for s in strings), spec.name
        checked += 1
    assert checked > 40


def test_every_field_description_reaches_the_agent():
    """Until 2026-12-23 the generated signature carried each field's type, metadata and
    default but not its Field(description=...), so the agent saw no field text at all --
    e.g. that bind_epg_domain's resolution_immediacy accepts 'pre-provision'."""
    server, registry = _real_server_with_every_tool()
    listed = _listed(server)
    checked = 0
    for spec in registry.catalogue():
        props = listed[spec.name].get("properties", {})
        for name, field in spec.schema.model_fields.items():
            if field.description:
                assert props[name].get("description") == field.description, f"{spec.name}.{name}"
                checked += 1
    assert checked > 300
    prop = listed["bind_epg_domain"]["properties"]["resolution_immediacy"]
    assert "pre-provision" in prop["description"]


def test_a_refused_description_reaches_the_agent_with_its_reason():
    import asyncio

    server, _ = _real_server_with_every_tool()
    with pytest.raises(ToolError, match="apostrophe"):
        asyncio.run(server.call_tool("create_tenant", {"name": "t1", "description": "server's pod"}))
    with pytest.raises(ToolError, match="apostrophe"):
        asyncio.run(server.call_tool("update_pbr_policy", {"tenant": "sales", "name": "p", "description": "server's pod"}))
