"""Check a NIP change set against the source of truth, and reset a NIP demo to its starting point.

    nip_demo.py check docs/<name>-NIP.changeset.yaml
    nip_demo.py verify docs/<name>-NIP.changeset.yaml [--pipeline N]
    nip_demo.py reset docs/<name>-NIP.demo-reset.yaml [--dry-run]

check: reads get_fabric_intent / get_tenant_intent once and reports every step of the change
set as Present / Missing / Different / Not checkable / Derived, and each change to an existing
setting as already applied or still to apply; then the subnet clash check (a subnet the NIP writes
that overlaps a subnet another object of the tenant owns). The same comparison the Network Platform Operator
agent makes, done deterministically -- use it to confirm what the agent should report.

verify: after an approved apply, compares the pipeline's APIC read-back (get_apic_readback) with the
change set's verify_on_apic rows: every object of a row exists and carries no fault of its own, and
where the row has `expect`, the values on the APIC are the NIP's. Existence alone is not enough: on
2026-12-03 a graph node was found that existed, without faults, with the wrong template type.

reset: for each step of the reset file, skips it when `done_when` already holds, otherwise makes
its MCP calls and reads it back; stops at the first failure. Then runs the check of the NIP and
compares it with the file's `expected_check`. Writes go through the platform's MCP tools over the
real MCP protocol, the same calls the agent makes; tenant writes start pipelines by themselves.

Connection: MCP_PLATFORM_URL (default the lab VM), key from MCP_PLATFORM_API_KEY or the file
~/.mcp-platform-vm-key. The key is never printed. Run with the mcp-server venv (needs `mcp`).
Exit 0: done (check: printed; verify: every row as the NIP says; reset: start state reached and the check as expected). Exit 1: not.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import yaml

DEFAULT_URL = "http://172.30.46.122:8071/mcp"
_PART = re.compile(r"[^.\[\]]+(?:\[[^\]]+\])?")
_ITEM = re.compile(r"([^\[]+)(?:\[([^=]+)=([^\]]+)\])?$")


# ---- the comparison (pure: unit-tested in tests/unit/test_nip_demo.py) ---------------------
def walk(obj, path: str):
    """The object at `path` (a.b[key=value].c) in a tool reply, or None."""
    if not path:
        return obj
    for part in _PART.findall(path):
        key, fk, fv = _ITEM.match(part).groups()
        if not isinstance(obj, dict) or key not in obj:
            return None
        obj = obj[key]
        if fk:
            obj = next((x for x in obj or [] if isinstance(x, dict) and str(x.get(fk)) == fv), None)
            if obj is None:
                return None
    return obj


def matches(expected, got, same: dict[str, tuple] | None = None) -> bool:
    """Every expected value equal; a list must contain the items listed; [] means empty."""
    same = same or {}
    if isinstance(expected, dict):
        return isinstance(got, dict) and all(matches(v, got.get(k), same) for k, v in expected.items())
    if isinstance(expected, list):
        if not expected:
            return got in ([], None)
        return isinstance(got, list) and all(any(matches(e, g, same) for g in got) for e in expected)
    a, b = str(expected), str(got)
    return a == b or (a in same and same[a] == same.get(b))


def same_value_map(doc: dict) -> dict[str, tuple]:
    return {v: tuple(group) for group in doc.get("same_value") or [] for v in group}


def differences(expected: dict, got, same) -> list[str]:
    got = got if isinstance(got, dict) else {}
    return [f"{k}: NIP {json.dumps(v)} / now {json.dumps(got.get(k))}"
            for k, v in expected.items() if not matches(v, got.get(k), same)]


def holds(check: dict, sources: dict, same) -> bool:
    got = walk(sources[check["source"]], check.get("path", ""))
    if check.get("absent"):
        return got is None
    return got is not None and matches(check["expect"], got, same)


def evaluate(changeset: dict, sources: dict) -> dict:
    """{steps: [{step, what, result, why}], changes: [{id, step, state}], totals}."""
    same = same_value_map(changeset)
    steps, totals = [], {}
    for s in changeset["steps"]:
        why: list[str] = []
        if s.get("derived"):
            result = "Derived"
        elif s["check"].get("readable") is False:
            result = "Not checkable"
        else:
            c = s["check"]
            got = walk(sources[c["source"]], c.get("path", ""))
            if got is None:
                result = "Missing"
            elif matches(c["expect"], got, same):
                result = "Present"
            else:
                result, why = "Different", differences(c["expect"], got, same)
        totals[result] = totals.get(result, 0) + 1
        steps.append({"step": str(s["step"]), "what": s["what"], "result": result, "why": why})
    changes = []
    for c in changeset.get("change_existing") or []:
        ch = c["check"]
        got = walk(sources[ch["source"]], ch["path"])
        if ch.get("absent"):   # an approved removal: done once the object is gone
            done = got is None
        else:
            done = got is not None and matches(ch["expect"], got, same)
        if done:
            state = "already applied"
        elif got is not None and matches(ch["from"], got, same):
            state = "still to apply"
        else:
            state = "object missing or another value"
        changes.append({"id": c["id"], "step": str(c["step"]), "state": state})
    return {"steps": steps, "changes": changes, "totals": totals}


def _planned_subnets(changeset: dict) -> list[tuple[str, str, str]]:
    """(step, owner object, gateway) for every subnet the change set's steps would write."""
    out = []
    for s in changeset.get("steps") or []:
        for call in s.get("write") or []:
            (tool, a), = call.items()
            if tool == "create_bridge_domain" and a.get("gateway_ip"):
                out.append((str(s["step"]), a["name"], a["gateway_ip"]))
            elif tool == "add_bridge_domain_subnet":
                out.append((str(s["step"]), a["bridge_domain"], a["gateway_ip"]))
            elif tool == "create_epg" and a.get("subnet"):
                out.append((str(s["step"]), a["name"], a["subnet"]))
    return out


def _existing_subnets(tenant: dict) -> list[tuple[str, str]]:
    """(owner object, gateway) for every bridge-domain and EPG subnet the tenant holds now."""
    out = [(bd.get("name"), sn.get("gateway_ip")) for bd in tenant.get("bridge_domains") or []
           for sn in bd.get("subnets") or [] if sn.get("gateway_ip")]
    for ap in tenant.get("application_profiles") or []:
        for epg in ap.get("epgs") or []:
            out += [(epg.get("name"), sn.get("ip")) for sn in ((epg.get("subnets") or {}).get("subnets") or []) if sn.get("ip")]
    return out


def subnet_clashes(changeset: dict, sources: dict) -> list[str]:
    """Subnets the NIP writes that overlap a subnet another object of the tenant already owns.
    A subnet on its own object (the NIP already implemented) is not a clash. Covers one tenant:
    route leaking can bring another VRF's subnet in, so every VRF of the tenant is compared."""
    import ipaddress
    found = []
    existing = _existing_subnets(sources.get("tenant") or {})
    for step, owner, gw in _planned_subnets(changeset):
        net = ipaddress.ip_interface(gw).network
        for other, ogw in existing:
            if other != owner and net.overlaps(ipaddress.ip_interface(ogw).network):
                found.append(f"step {step}: {gw} on {owner} overlaps {ogw} on {other}")
    return found


def print_report(report: dict) -> None:
    for s in report["steps"]:
        print(f"  {s['step']:>14}  {s['result']:<14} {s['what'][:90]}")
        for w in s["why"]:
            print(f"  {'':>14}  {'':<14} - {w[:160]}")
    for c in report["changes"]:
        print(f"  change {c['id']} (step {c['step']}): {c['state']}")
    print("  totals:", report["totals"])


def verify_row(row: dict, objects: list[dict]) -> list[str]:
    """What is wrong with one verify_on_apic row, given the read-back's objects. [] = as the NIP says."""
    needle = row["contains"].lower()
    found = [o for o in objects if needle in o.get("dn", "").lower()]
    if not found:
        return [f"no object with {row['contains']} in the read-back"]
    problems, reported = [], set()
    for exp in row.get("expect") or []:
        obj = next((o for o in found if o["dn"].endswith("/" + exp["object"])), None)
        if obj is None:
            problems.append(f"{exp['object']}: not in the read-back")
            continue
        if obj.get("found") is not True:
            problems.append(f"{exp['object']}: not on the APIC")
            reported.add(obj["dn"])
            continue
        got = obj.get("attributes") or {}
        problems += [f"{exp['object']}: {k} NIP {json.dumps(v)} / APIC {json.dumps(got.get(k))}"
                     for k, v in exp["values"].items() if str(got.get(k)) != str(v)]
    for o in found:
        if o.get("found") is not True and o["dn"] not in reported:
            problems.append(f"{o['dn']}: not on the APIC")
        # A delegated fault belongs to another object; a TCA is a traffic statistic, not configuration;
        # a cleared fault (lc retaining) is history the APIC keeps for a while, e.g. "configuration is
        # invalid" raised mid-apply while a graph's device was still being built (pipeline 482).
        problems += [f"{o['dn']}: fault {f.get('code')}" for f in o.get("faults") or []
                     if not f.get("delegated") and not str(f.get("descr", "")).startswith("TCA")
                     and f.get("severity") != "cleared"]
    return problems


# ---- MCP over the real protocol ------------------------------------------------------------
class Platform:
    def __init__(self, session):
        self.s = session

    async def call(self, tool: str, args: dict) -> dict:
        res = await self.s.call_tool(tool, args)
        text = " ".join(c.text for c in res.content if hasattr(c, "text"))
        if getattr(res, "is_error", None) or getattr(res, "isError", None):
            raise RuntimeError(f"{tool} refused: {text[:500]}")
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}

    async def sources(self, tenant: str) -> dict:
        return {"fabric": await self.call("get_fabric_intent", {}),
                "tenant": await self.call("get_tenant_intent", {"tenant": tenant})}


def _key() -> str:
    key = os.environ.get("MCP_PLATFORM_API_KEY", "").strip()
    if not key:
        f = Path.home() / ".mcp-platform-vm-key"
        key = f.read_text(encoding="utf-8").strip() if f.exists() else ""
    if not key:
        sys.exit("no MCP key: set MCP_PLATFORM_API_KEY or create ~/.mcp-platform-vm-key")
    return key


async def _with_platform(fn):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    url = os.environ.get("MCP_PLATFORM_URL", DEFAULT_URL)
    async with create_mcp_http_client(headers={"Authorization": f"Bearer {_key()}"}) as hc, \
            streamable_http_client(url, http_client=hc) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(Platform(s))


def _load(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


async def run_check(p: Platform, changeset: dict) -> dict:
    sources = await p.sources(changeset["tenant"])
    report = evaluate(changeset, sources)
    print(f"NIP check: {changeset['nip']} {changeset['nip_version']} against the source of truth")
    print_report(report)
    clashes = subnet_clashes(changeset, sources)
    print("  subnet clash check:", "none" if not clashes else "")
    for line in clashes:
        print(f"    CLASH {line}")
    return report


async def run_verify(p: Platform, changeset: dict, pipeline: int | None) -> int:
    bad = 0
    for i, row in enumerate(changeset.get("verify_on_apic") or []):
        args = {"contains": row["contains"], "limit": 200, **({"pipeline_id": pipeline} if pipeline else {})}
        rb = await p.call("get_apic_readback", args)
        if not rb.get("found"):
            print(f"No read-back: {rb.get('reason')}")
            return 1
        pipeline = rb["pipeline_id"]     # every row from the same read-back
        if i == 0:
            print(f"NIP verify: {changeset['nip']} {changeset['nip_version']} against the APIC as read back by "
                  f"pipeline {pipeline} at {rb.get('read_at')}")
        problems = (["the read-back was cut short"] if rb.get("truncated") else []) + verify_row(row, rb["objects"])
        values = sum(len(e["values"]) for e in row.get("expect") or [])
        compared = f"exists, no faults{f', {values} values compared' if values else ''}"
        print(f"  WRONG  {row['row']}" if problems else f"  OK     {row['row']}  [{compared}]")
        for line in problems:
            print(f"           - {line}")
        bad += bool(problems)
    print(f"  {bad} row(s) not as the NIP says" if bad else "  every row as the NIP says")
    return 1 if bad else 0


def expected_ok(report: dict, expected: dict) -> list[str]:
    problems = []
    missing = [s["step"] for s in report["steps"] if s["result"] == "Missing"]
    if sorted(missing) != sorted(expected.get("missing_steps") or []):
        problems.append(f"missing steps {missing}, expected {expected.get('missing_steps')}")
    to_ask = [c["id"] for c in report["changes"] if c["state"] == "still to apply"]
    if sorted(to_ask) != sorted(expected.get("changes_to_ask") or []):
        problems.append(f"changes still to apply {to_ask}, expected {expected.get('changes_to_ask')}")
    asked_steps = {c["step"] for c in report["changes"] if c["state"] == "still to apply"}
    other = [s["step"] for s in report["steps"] if s["result"] == "Different" and s["step"] not in asked_steps]
    if other:
        problems.append(f"steps Different for another reason: {other}")
    return problems


async def run_reset(p: Platform, reset: dict, dry_run: bool) -> int:
    changeset = _load(reset["nip_changeset"])
    same = same_value_map(changeset)
    sources = await p.sources(reset["tenant"])
    wrote = 0
    for step in reset["steps"]:
        if holds(step["done_when"], sources, same):
            print(f"  already at the start:  {step['what']}")
            continue
        if dry_run:
            print(f"  would write:           {step['what']}  ({', '.join(next(iter(c)) for c in step['write'])})")
            continue
        for call in step["write"]:
            (tool, args), = call.items()
            await p.call(tool, args)
            wrote += 1
        sources = await p.sources(reset["tenant"])
        if not holds(step["done_when"], sources, same):
            print(f"  FAILED (read back):    {step['what']}")
            return 1
        print(f"  done, read back:       {step['what']}")
    if dry_run:
        return 0
    print(f"\n{wrote} write(s).")
    report = await run_check(p, changeset)
    problems = expected_ok(report, reset.get("expected_check") or {})
    if problems:
        print("NOT at the demo's starting point:", *problems, sep="\n  ")
        return 1
    print("\nAt the demo's starting point.")
    if wrote:
        # show_status names the last pipeline that RECORDED results, not the ones just started.
        print(f"These {wrote} write(s) started pipelines of their own (one per tenant write). When their plans are",
              "ready, FIRST cancel the terraform_apply job of the older ones, THEN approve only the NEWEST one in",
              "GitLab (it removes the demo's objects from the APIC): once the newest has deployed, GitLab treats the",
              "older gates as outdated deployments and refuses to cancel them. The agent's plan report (\"what will",
              "it change on the APIC?\") names the newest one waiting for approval.")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("changeset")
    v = sub.add_parser("verify"); v.add_argument("changeset"); v.add_argument("--pipeline", type=int)
    r = sub.add_parser("reset"); r.add_argument("reset_file"); r.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    import asyncio
    if a.cmd == "check":
        cs = _load(a.changeset)
        asyncio.run(_with_platform(lambda p: run_check(p, cs)))
        return 0
    if a.cmd == "verify":
        cs = _load(a.changeset)
        return asyncio.run(_with_platform(lambda p: run_verify(p, cs, a.pipeline)))
    reset = _load(a.reset_file)
    return asyncio.run(_with_platform(lambda p: run_reset(p, reset, a.dry_run)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
