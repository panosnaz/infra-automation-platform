"""Stop a Terraform plan that would delete and re-create (REPLACE) an object nobody asked to replace.

Usage: terraform show -json tfplan | check_plan_replace.py [--allow ADDRESS[,ADDRESS...]] [--summary OUT.json]

Why: in ACI, deleting an object deletes everything under it. A tenant, VRF or bridge domain that
Terraform "must replace" takes its EPGs, subnets and bindings with it, and Terraform re-creates only
what it owns (ADR-023: the leaves are Ansible's). A replace is almost never something a person asked
for: a rename in Nautobot is a delete of one address and a create of another, not a replace. Replaces
come from a provider upgrade, an import, or a state that disagrees with the APIC about an attribute
the provider cannot change in place (measured 2026-11-10: an imported aci_match_rule planned one).

So the plan job fails when the plan holds any replace, and names the addresses. A person who has
read the plan and wants the replace re-runs the pipeline with the CI variable
TF_ALLOW_REPLACE set to those exact addresses (comma-separated). Nothing else is allowed by it.

Plain deletes are not stopped here: removing an object from Nautobot is an ordinary request, and the
plan review lists every delete by name.

--summary writes what the plan would do as addresses and actions only (no values), for the
scheduled dry run's check (scheduled_check.py).

Reads the plan JSON on stdin and prints ONLY resource addresses. The JSON holds provider
credentials and must never be saved or printed (CLAUDE.md, Secrets).

Exit 0: no replace, or every replace is allowed. Exit 1: a replace that is not allowed. Exit 2: unreadable input.
EVIDENCE: run on real Terraform 1.9.8 plans (lab VM, a throwaway local resource: pass / stop /
allowed / wrong address) and in the lab pipeline since 115 (no replace found). It has never yet
stopped a replace of a real APIC object.
"""
from __future__ import annotations

import json
import os
import sys


def replaces(plan: dict) -> list[str]:
    """Addresses the plan deletes and creates in one step, in plan order."""
    out = []
    for rc in plan.get("resource_changes") or []:
        actions = (rc.get("change") or {}).get("actions") or []
        if "delete" in actions and "create" in actions:
            out.append(rc.get("address", "?"))
    return out


def summarise(plan: dict) -> dict:
    """What the plan would do, as addresses and actions only: safe to keep as a job artifact."""
    changes = []
    for rc in plan.get("resource_changes") or []:
        actions = (rc.get("change") or {}).get("actions") or []
        if "delete" in actions and "create" in actions:
            action = "replace"
        elif len(actions) == 1 and actions[0] in ("create", "update", "delete"):
            action = actions[0]
        else:
            continue   # no-op, read
        changes.append({"address": rc.get("address", "?"), "action": action})
    counts = {a: sum(1 for c in changes if c["action"] == a) for a in ("create", "update", "delete", "replace")}
    # Drift the plan acts on (reverts an edit, re-creates a deleted object) is a real difference. Drift on an
    # object the plan leaves alone is a value Terraform does not set: an ID the APIC assigns after creation
    # (a BD's pc_tag / segment / scope), a relation the APIC or the Ansible owner fills in, or null read back
    # as []. Measured 2026-11-24: 8 such addresses turned scheduled pipeline 256 red on a "No changes" plan.
    acted_on = {c["address"] for c in changes}
    drifted = [rd.get("address", "?") for rd in plan.get("resource_drift") or []
               if ((rd.get("change") or {}).get("actions") or ["no-op"]) != ["no-op"]]
    return {**counts, "changes": changes,
            "drift": [a for a in drifted if a in acted_on],
            "drift_informational": [a for a in drifted if a not in acted_on]}


def decide(plan: dict, allowed: set[str]) -> tuple[list[str], list[str]]:
    """(blocked, allowed_and_present)."""
    found = replaces(plan)
    return [a for a in found if a not in allowed], [a for a in found if a in allowed]


def _allowed(argv: list[str], env) -> set[str]:
    raw = env.get("TF_ALLOW_REPLACE", "")
    if "--allow" in argv:
        i = argv.index("--allow")
        raw = argv[i + 1] if i + 1 < len(argv) else ""
    return {a.strip() for a in raw.split(",") if a.strip()}


def main(argv: list[str], stdin=sys.stdin, env=os.environ) -> int:
    try:
        plan = json.load(stdin)
    except ValueError:
        print("[replace-check] could not read the plan JSON; refusing to pass an unread plan", file=sys.stderr)
        return 2
    if not isinstance(plan, dict) or "resource_changes" not in plan and "format_version" not in plan:
        print("[replace-check] input is not a Terraform plan; refusing to pass an unread plan", file=sys.stderr)
        return 2
    if "--summary" in argv and argv.index("--summary") + 1 < len(argv):
        with open(argv[argv.index("--summary") + 1], "w", encoding="utf-8", newline="\n") as fh:
            json.dump(summarise(plan), fh, indent=1)
    blocked, allowed = decide(plan, _allowed(argv, env))
    for address in allowed:
        print(f"[replace-check] REPLACE allowed by TF_ALLOW_REPLACE: {address}")
    if not blocked:
        print(f"[replace-check] OK: no unrequested replace ({len(plan.get('resource_changes') or [])} resource change(s) read)")
        return 0
    print(f"[replace-check] STOP. The plan would DELETE and RE-CREATE {len(blocked)} object(s). In ACI that deletes "
          "everything under each of them:")
    for address in blocked:
        print(f"  {address}")
    print("[replace-check] If, after reading the plan, this is what you want: re-run the pipeline with the CI variable "
          "TF_ALLOW_REPLACE set to exactly these addresses, comma-separated.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
