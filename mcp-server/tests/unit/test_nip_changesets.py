"""The NIP change sets (docs/*-NIP.changeset.yaml) against the NIP documents and the real tools.

A NIP is written twice: the document people approve, and its change set, the same change as
data that the Network Platform Operator agent implements (it does not interpret the prose).
These tests keep the two halves honest:

- every tool call in a change set names a registered MCP tool and passes that tool's real
  request schema, so a typo or a wrong value fails here, not in front of the change owner;
- a change set only creates or updates: no delete or reset call can hide in a step. The one
  exception is an approved removal: a change to an existing object (C item) marked
  `removes: true`, with its own yes/no question and a check that the object is gone afterwards;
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
CHANGESETS = sorted(DOCS.glob("*-NIP*.changeset.yaml"))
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


RESETS = sorted(DOCS.glob("*-NIP*.demo-reset.yaml"))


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


def removal_violations(cs: dict) -> list[str]:
    """Removal calls outside an approved removal (a C item with removes: true and an absent check)."""
    out = []
    for entry in cs.get("steps") or []:
        for call in entry.get("write") or []:
            (tool, _), = call.items()
            if FORBIDDEN.match(tool):
                out.append(f"step {entry.get('step')}: {tool} removes something; a step only adds or changes")
    for entry in cs.get("change_existing") or []:
        removes = entry.get("removes") is True
        for call in entry.get("write") or []:
            (tool, _), = call.items()
            if tool.startswith("reset_"):
                out.append(f"{entry.get('id')}: {tool} is never part of a change set")
            elif FORBIDDEN.match(tool) and not removes:
                out.append(f"{entry.get('id')}: {tool} removes something but the item is not marked removes: true")
        if removes and not (entry.get("check") or {}).get("absent"):
            out.append(f"{entry.get('id')}: a removal must check that the object is absent afterwards")
    return out


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_a_change_set_never_deletes(path):
    assert removal_violations(_load(path)) == []


_REMOVE = {"remove_bridge_domain_subnet": {"tenant": "t", "bridge_domain": "b", "gateway_ip": "10.0.0.254/24"}}


def test_a_removal_hidden_in_a_step_is_refused():
    assert removal_violations({"steps": [{"step": 1, "write": [_REMOVE]}]})


def test_an_unmarked_removal_in_a_change_is_refused():
    cs = {"change_existing": [{"id": "C1", "check": {"absent": True}, "write": [_REMOVE]}]}
    assert removal_violations(cs)


def test_a_marked_removal_needs_an_absent_check():
    cs = {"change_existing": [{"id": "C1", "removes": True, "check": {"expect": {}}, "write": [_REMOVE]}]}
    assert removal_violations(cs)


def test_a_marked_removal_with_an_absent_check_is_allowed():
    cs = {"change_existing": [{"id": "C1", "removes": True, "check": {"absent": True}, "write": [_REMOVE]}]}
    assert removal_violations(cs) == []


def test_a_reset_call_is_never_allowed():
    cs = {"change_existing": [{"id": "C1", "removes": True, "check": {"absent": True},
                               "write": [{"reset_fabric_policy": {}}]}]}
    assert removal_violations(cs)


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
        assert "from" in c["check"] and (c["check"].get("expect") or c["check"].get("absent")), c.get("id")
    for row in cs.get("verify_on_apic") or []:
        assert row.get("row") and row.get("contains"), row
        for exp in row.get("expect") or []:
            assert set(exp) == {"object", "values"} and exp["object"] and exp["values"], (row["row"], exp)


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


# ---- the NIP document's own structure (2026-11-26) ----------------------------------------
# A NIP is a fixed form so that any author -- an engineer or an agent -- produces the same
# document, and any reader finds the same thing in the same place (knowledge/runbooks/NIP-Authoring.md).
REQUIRED_SECTIONS = [
    "## 1  Introduction", "### 1.2  Scope", "### 1.3  Starting point", "## 2  Design overview",
    "## 3  Addressing, naming and parameters", "## 4  Design decisions",
    "### 4.1  Deviations from the reference lab guide", "### 4.2  Design rules",
    "### 4.3  Coexistence with the other labs", "### 4.4  Changes to existing objects",
    "### 4.5  Revision history", "## 5  Implementation rules", "## 6  Implementation procedure",
    "## 7  Deployment (engineer)", "## 8  Verification", "### 8.1  Configuration on the APIC",
    "## 9  Rollback", "## Appendix A", "## Appendix B",
]


def nip_structure_problems(doc: str, cs: dict) -> list[str]:
    out = [f"missing section: {h}" for h in REQUIRED_SECTIONS if h not in doc]
    sec41 = doc.split("### 4.1", 1)[-1].split("### 4.2", 1)[0]
    defined_d = set(re.findall(r"^\| (D\d+) \|", sec41, re.M))
    # "its decision D10" names another NIP's decision (a cross-reference), not one of this NIP's.
    cited_d = set(re.findall(r"(?<!its decision )\b(D\d+)\b", doc))
    out += [f"decision {d} is cited but not defined in Section 4.1" for d in sorted(cited_d - defined_d)]
    sec44 = doc.split("### 4.4", 1)[-1].split("### 4.5", 1)[0]
    doc_c = set(re.findall(r"^\| (C\d+) \|", sec44, re.M))
    cs_c = {c["id"] for c in cs.get("change_existing") or []}
    out += [f"{c} is in Section 4.4 but not in the change set" for c in sorted(doc_c - cs_c)]
    out += [f"{c} is in the change set but not in Section 4.4" for c in sorted(cs_c - doc_c)]
    for c in cs.get("change_existing") or []:
        row = next((line for line in sec44.splitlines() if line.startswith(f"| {c['id']} |")), "")
        if c.get("removes") and "Removed" not in row:
            out.append(f"{c['id']} removes something; Section 4.4 must say Removed")
    return out


# Written before the fixed form; brought to it at their next version. Only the decision check
# applies to them meanwhile. Never add a new NIP here.
EARLIER_FORM = {
    "Enable-Transit-Routing-NIP": "Section 4 ordered 4.2 coexistence / 4.3 rules and revisions; "
                                  "its one change to an existing object uses the decision id D10",
}


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_the_nip_document_has_the_fixed_form(path):
    cs = _load(path)
    doc = (DOCS.parent / cs["nip_document"]).read_text(encoding="utf-8")
    problems = nip_structure_problems(doc, cs)
    if cs["nip"] in EARLIER_FORM:
        problems = [p for p in problems if p.startswith("decision ")]
    assert problems == []


def test_the_structure_check_finds_an_undefined_decision_and_a_missing_change():
    cs = {"change_existing": [{"id": "C1", "removes": True}, {"id": "C2"}]}
    doc = "\n".join(REQUIRED_SECTIONS) + "\n### 4.1\n| D1 | a |\n### 4.2\nsee D7\n### 4.4\n| C1 | x | y | Present | gone |\n### 4.5\n"
    problems = nip_structure_problems(doc, cs)
    assert any("D7" in p for p in problems)
    assert any("C2 is in the change set" in p for p in problems)
    assert any("C1 removes" in p for p in problems)


# --- The fabric's standard CDP / LLDP policies (change-owner rule, 2026-11-30) -------------------
#
# Enable_CDP and Enable_LLDP are the ONE CDP and the ONE LLDP policy every lab, project and NIP
# selects -- the PBR NIPs and any future one as much as the transit and VRF labs that created them.
# A NIP creates them only if missing (a shared step), never with other settings, never under
# another name, and no demo reset deletes them. See knowledge/runbooks/NIP-Authoring.md.

STANDARD_IFPOL = {
    "create_cdp_interface_policy": ("cdp_policy", "Enable_CDP", {"admin_state": "enabled"}),
    "create_lldp_interface_policy": ("lldp_policy", "Enable_LLDP", {"receive_state": "enabled", "transmit_state": "enabled"}),
}


def _standard_ifpol_problems(cs: dict) -> list[str]:
    from mcp_server import apic_builtins

    allowed = {"cdp_policy": {"Enable_CDP", *apic_builtins.CDP}, "lldp_policy": {"Enable_LLDP", *apic_builtins.LLDP}}
    problems = []
    for entry in (cs.get("steps") or []) + (cs.get("change_existing") or []):
        for call in entry.get("write") or []:
            (tool, args), = call.items()
            if tool in STANDARD_IFPOL:
                _, name, settings = STANDARD_IFPOL[tool]
                if args.get("name") != name:
                    problems.append(f"step {entry.get('step')}: {tool} '{args.get('name')}' -- use the standard {name}")
                elif any(args.get(k, v) != v for k, v in settings.items()):
                    problems.append(f"step {entry.get('step')}: {name} with other settings than the standard {settings}")
                if not entry.get("shared"):
                    problems.append(f"step {entry.get('step')}: {name} is shared by every lab -- mark the step shared: true")
            for key, names in allowed.items():
                if args.get(key) not in (None, "") and args[key] not in names:
                    problems.append(f"step {entry.get('step')}: {tool} selects {key} '{args[key]}' -- use "
                                    f"{'Enable_CDP' if key == 'cdp_policy' else 'Enable_LLDP'} or an APIC built-in")
    return problems


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_every_nip_uses_the_standard_cdp_and_lldp_policies(path):
    assert _standard_ifpol_problems(_load(path)) == []


@pytest.mark.parametrize("path", RESETS, ids=lambda p: p.name)
def test_no_demo_reset_deletes_the_standard_cdp_or_lldp_policy(path):
    for step in _load(path)["steps"]:
        for call in step["write"]:
            (tool, args), = call.items()
            assert not (tool == "delete_fabric_object" and args.get("name") in ("Enable_CDP", "Enable_LLDP")), \
                f"{path.name}: '{step['what']}' deletes {args.get('name')}, which every lab shares"


def test_the_standard_policy_check_finds_a_private_name_and_a_missing_shared_flag():
    cs = {"steps": [
        {"step": 1, "write": [{"create_cdp_interface_policy": {"name": "PBR_CDP", "admin_state": "enabled"}}], "shared": True},
        {"step": 2, "write": [{"create_lldp_interface_policy": {"name": "Enable_LLDP"}}]},
        {"step": 3, "write": [{"create_pc_vpc_policy_group": {"name": "G", "bundle_type": "vpc", "cdp_policy": "My_CDP",
                                                              "lldp_policy": "system-lldp-enabled"}}]},
    ]}
    problems = " | ".join(_standard_ifpol_problems(cs))
    assert "use the standard Enable_CDP" in problems
    assert "step 2: Enable_LLDP is shared by every lab" in problems
    assert "selects cdp_policy 'My_CDP'" in problems
    assert "system-lldp-enabled" not in problems


@pytest.mark.parametrize("path", CHANGESETS, ids=lambda p: p.name)
def test_a_service_graph_row_checks_the_nodes_values_not_only_that_it_exists(path):
    """2026-12-03: FW_SGT's node N1 existed, without faults, with funcTemplateType OTHER instead of
    FW_ROUTED; the row only looked for the object, so nobody noticed until the GUI showed an empty field."""
    cs = _load(path)
    graphs = [args for _, tool, args in _calls(cs) if tool == "create_service_graph"]
    for g in graphs:
        wanted = {"FW_ROUTED": "FW_ROUTED", "FW_TRANS": "FW_TRANS"}[g["template_type"]]
        values = [e["values"] for row in cs["verify_on_apic"] for e in row.get("expect") or []
                  if e["object"] == f"AbsNode-{g['node_name']}"]
        assert values and values[0].get("funcTemplateType") == wanted, f"{g['name']}: node type not verified"


def test_every_step_a_change_set_note_names_exists_and_is_the_right_one():
    """The notes' step numbers must follow a renumbering (they had not, 2026-11-30)."""
    for path in CHANGESETS:
        cs = _load(path)
        by_tool = {tool: step for step, tool, _ in _calls(cs) if tool == "create_pbr_contract"}
        if not by_tool:
            continue
        for s in cs["steps"]:
            m = re.search(r"[Ww]ritten by step (\d+) \(create_pbr_contract", s.get("note") or "")
            if m:
                assert int(m.group(1)) == by_tool["create_pbr_contract"], (path.name, s["step"])


def test_the_physical_firewall_nip_writes_no_virtual_asav():
    """2026-12-03: the physical variant still wrote the guide's "ASAv" descriptions to the APIC."""
    cs = _load(DOCS / "Configure-PBR-NIP-FW_Physical.changeset.yaml")
    assert [(step, tool) for step, tool, args in _calls(cs) if "asav" in str(args).lower()] == []
