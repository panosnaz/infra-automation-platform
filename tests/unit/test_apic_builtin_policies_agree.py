"""APIC's built-in interface policy names are listed three times -- the MCP server
(mcp_server/apic_builtins.py), the generator (APIC_BUILTIN_POLICIES) and Terraform
(local.apic_builtin_policies). If they drift, a name one side accepts undeclared is
refused, or rendered as an undeclared resource, by another (2026-11-30).
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from generator.transformer import APIC_BUILTIN_POLICIES

_ROOT = Path(__file__).resolve().parents[2]


def _mcp_lists() -> dict:
    spec = importlib.util.spec_from_file_location(
        "apic_builtins", _ROOT / "mcp-server" / "src" / "mcp_server" / "apic_builtins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BY_KIND


def _terraform_lists() -> dict:
    text = (_ROOT / "platform" / "terraform" / "aci" / "main.tf").read_text(encoding="utf-8")
    block = re.search(r"apic_builtin_policies = \{(.*?)\n  \}", text, re.S).group(1)
    return {k: tuple(re.findall(r'"([^"]+)"', v)) for k, v in re.findall(r"^\s*(\w+)\s*=\s*\[(.*?)\]", block, re.M)}


def test_the_three_lists_agree():
    assert set(APIC_BUILTIN_POLICIES) == {"lacp", "cdp", "lldp"}
    assert {k: tuple(v) for k, v in _mcp_lists().items()} == APIC_BUILTIN_POLICIES
    assert _terraform_lists() == APIC_BUILTIN_POLICIES


def test_system_static_on_is_a_built_in():
    """The name the lab's Server_IPG uses (2026-11-30), read from the lab APIC's lacpLagPol."""
    assert "system-static-on" in APIC_BUILTIN_POLICIES["lacp"]
