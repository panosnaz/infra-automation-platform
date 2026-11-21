"""The NIP change sets (docs/*-NIP.changeset.yaml) against the NIP documents and the real tools.

A NIP is written twice: the document people approve, and its change set, the same change as
data that the Network Platform Operator agent implements (it does not interpret the prose).
These tests keep the two halves honest:

- every tool call in a change set names a registered MCP tool and passes that tool's real
  request schema, so a typo or a wrong value fails here, not in front of the change owner;
- a change set only creates or updates: no delete or reset call can hide in one;
- every implementation step of the NIP's Section 6 is in its change set, and the change set
  states the NIP version it was written from, which must be the document's current version.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

import mcp_server.tools.aci  # noqa: F401  (registers the ACI tools)
from mcp_server.tools.registry import registry

DOCS = Path(__file__).resolve().parents[3] / "docs"
CHANGESETS = sorted(DOCS.glob("*-NIP.changeset.yaml"))
FORBIDDEN = re.compile(r"^(delete_|reset_|unbind_|remove_)")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _calls(cs: dict):
    for kind in ("steps", "change_existing"):
        for entry in cs.get(kind) or []:
            for call in entry.get("write") or []:
                (tool, args), = call.items()
                yield entry.get("step", entry.get("id")), tool, args


def _step_numbers(value) -> set[int]:
    out: set[int] = set()
    for part in str(value).split(","):
        part = part.strip()
        if "-" in part:
            lo, hi = part.split("-")
            out.update(range(int(lo), int(hi) + 1))
        elif part:
            out.add(int(part))
    return out


def test_the_change_sets_are_found():
    assert len(CHANGESETS) >= 2, CHANGESETS


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_every_call_passes_the_real_tool_schema(path):
    for step, tool, args in _calls(_load(path)):
        spec = registry.get(tool)
        assert spec is not None, f"step {step}: no MCP tool named {tool}"
        spec.schema.model_validate(args)


RESETS = sorted(DOCS.glob("*-NIP.demo-reset.yaml"))


@pytest.mark.parametrize("path", RESETS, ids=lambda p: p.name)
def test_every_demo_reset_call_passes_the_real_tool_schema(path):
    """A demo reset may delete (it undoes the demo), but every call must still be a real call."""
    reset = _load(path)
    assert (DOCS.parent / reset["nip_changeset"]).exists()
    for step in reset["steps"]:
        assert step.get("what") and step.get("done_when") and step.get("write"), step
        for call in step["write"]:
            (tool, args), = call.items()
            spec = registry.get(tool)
            assert spec is not None, f"{step['what']}: no MCP tool named {tool}"
            spec.schema.model_validate(args)


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_a_change_set_never_deletes(path):
    for step, tool, _ in _calls(_load(path)):
        assert not FORBIDDEN.match(tool), f"step {step}: {tool} removes something; a change set only adds or changes"


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_every_entry_is_complete(path):
    cs = _load(path)
    assert cs["format"] == 1 and cs["tenant"] and cs["nip"]
    for s in cs["steps"]:
        assert s.get("what"), s
        if s.get("derived"):
            assert not s.get("write"), f"step {s['step']} is derived: nothing may be written for it"
            continue
        assert s.get("write"), f"step {s['step']} has no write"
        check = s["check"]
        if check.get("readable") is False:
            continue
        assert check["source"] in ("fabric", "tenant"), s["step"]
        assert "path" in check and check.get("expect"), s["step"]
    for c in cs.get("change_existing") or []:
        assert c.get("question") and c.get("write"), c.get("id")
        assert "from" in c["check"] and c["check"].get("expect"), c.get("id")
    for row in cs.get("verify_on_apic") or []:
        assert row.get("row") and row.get("contains"), row


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_the_change_set_follows_the_current_nip(path):
    cs = _load(path)
    doc = (DOCS.parent / cs["nip_document"]).read_text(encoding="utf-8")
    version = re.search(r"^\| Version / date \| ([0-9.]+) ", doc, re.M).group(1)
    assert cs["nip_version"] == version, (
        f"{path.name} was written from NIP {cs['nip_version']}, the document is now {version}: "
        "update the change set with the document")

    section6 = doc.split("## 6  Implementation procedure", 1)[1].split("\n## 7 ", 1)[0]
    in_nip = {int(n) for n in re.findall(r"^#### Step (\d+) ", section6, re.M)}
    covered: set[int] = set()
    for entry in (cs.get("steps") or []) + (cs.get("change_existing") or []):
        covered |= _step_numbers(entry["step"])
    assert in_nip, "no steps found in Section 6"
    assert in_nip - covered == set(), f"NIP steps not in {path.name}: {sorted(in_nip - covered)}"
    assert covered - in_nip == set(), f"{path.name} names steps the NIP does not have: {sorted(covered - in_nip)}"
