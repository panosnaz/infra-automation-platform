"""The scheduled dry run's verdict: does the APIC still match Nautobot? (ADR-023)

Usage: scheduled_check.py PLAN_SUMMARY.json PRUNE_PLAN.json GUI_CHANGES.json

Runs only in a scheduled pipeline, after the two plan jobs. A scheduled pipeline has no apply job
at all, so this changes nothing: it reads what the plans found and fails the job (a red pipeline)
when anything differs, so that someone looks. It lists:

  Terraform's half   resources the plan would create, change, delete or replace, and resources
                     Terraform found changed outside it that the plan would undo (plan-summary.json:
                     addresses only, written by check_plan_replace.py). Drift on a resource the plan
                     leaves alone (values the APIC or the Ansible owner filled in) is printed for
                     information and does not fail the run.
  Ansible's half     hand-made changes and intent not applied yet (gui-changes.json, drift.py),
                     objects the prune would delete, hand-made objects left unmanaged, and
                     declared objects that still lack the owner label (ansible-prune-plan.json)

A red result is not an error in the platform. It means either someone changed the APIC by hand
(adopt it with list_gui_changes / adopt_gui_change, or let the next approved run undo it) or
Nautobot holds intent that no pipeline has applied yet (start one).

An input that is missing or unreadable is a finding, never a pass.
Exit 0: nothing differs. Exit 1: something differs or could not be read.
EVIDENCE: live-verified 2026-11-13 on the lab VM (scheduled pipelines 118 green, 120 red on one
hand-made subnet); the other kinds of finding are unit-tested only. Informational drift (2026-11-24):
unit-tested, and replayed on the VM on scheduled pipeline 256's real plan and Ansible files: its 8
drifted addresses (plan "No changes") listed for information, its one real difference still red.
"""
from __future__ import annotations

import json
import sys

_SIDE = {"apic": "made by hand on the APIC", "nautobot": "Nautobot intent not applied yet",
         "unknown": "side unknown (the audit log cannot tell)"}


def findings(plan: dict, prune: dict, gui: dict) -> list[str]:
    out = []
    for c in plan.get("changes") or []:
        out.append(f"Terraform would {c['action'].upper() if c['action'] in ('delete', 'replace') else c['action']}: "
                   f"{c['address']}")
    for address in plan.get("drift") or []:
        out.append(f"changed outside Terraform since its last apply, and the plan would undo it: {address}")
    for c in gui.get("changes") or []:
        dn, text = c.get("dn") or "?", c.get("description") or ""
        out.append(f"{c.get('kind', 'differs')} ({_SIDE.get(c.get('changed_side'), 'side unknown')}): "
                   f"{text if dn in text else (dn + (': ' + text if text else ''))}")
    listed = {c.get("dn") for c in gui.get("changes") or []}
    for o in prune.get("foreign") or []:
        if o["dn"] not in listed:
            out.append(f"added (made by hand on the APIC, left unmanaged): {o['class']} {o['dn']}")
    for o in prune.get("prune") or []:
        out.append(f"no longer in Nautobot, would be DELETED by the next approved run: {o['class']} {o['dn']}")
    for o in prune.get("adopt") or []:
        out.append(f"declared in Nautobot and present, but still without the platform's owner label: {o['class']} {o['dn']}")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__)
        return 1
    loaded, unread = [], []
    for path in argv[1:]:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            loaded.append(data)
        except (OSError, ValueError) as exc:
            loaded.append({})
            unread.append(f"{path} could not be read ({type(exc).__name__}): that half of the check is UNKNOWN")
    found = unread + findings(*loaded)
    informational = loaded[0].get("drift_informational") or []
    if informational:
        print(f"[scheduled-check] For information, not a difference: {len(informational)} object(s) whose values the APIC "
              "or the Ansible owner filled in after Terraform wrote them (IDs the APIC assigns, default relations); "
              "the plan changes nothing on them:")
        for address in informational:
            print(f"  {address}")
    if not found:
        print("[scheduled-check] OK: the APIC matches Nautobot. Both plans are empty and nothing was made by hand.")
        return 0
    print(f"[scheduled-check] {len(found)} difference(s) between the APIC and Nautobot. Nothing was changed by this run.")
    for line in found:
        print(f"  {line}")
    print("[scheduled-check] Made by hand: keep it with list_gui_changes / adopt_gui_change, or let the next approved "
          "run undo it. Not applied yet: start a pipeline and approve it.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
