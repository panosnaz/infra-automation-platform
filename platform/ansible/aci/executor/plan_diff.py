"""What the Ansible half of a plan would change, setting by setting (2026-11-19).

Usage: plan_diff.py RAW_CHECK_OUTPUT OUT.json

RAW_CHECK_OUTPUT is the dry run ansible_owner_plan writes to /tmp (`ansible-playbook -v --check`
with one JSON result per object, aci_output_level=info). ansible-check.txt, the file the approver
reads, drops that JSON, so it says only "changed: <item>". This keeps, for every object the run
would create or change, its class, its DN (or, for a new object, its item), and each setting as
it is on the APIC now and as the run would write it. get_plan_changes returns it under
ansible.details, so the person approving sees before -> after, not only "changed".

Never written: attributes that carry no setting (annotation, status, dn, rn, childAction), and
any attribute or item field whose name suggests a secret: its value is replaced by "(hidden)".
A write that only adds the owner label is not a change of setting and is left out (the prune plan
lists it as ADOPT).

Changes nothing on the APIC; reads one local file.
EVIDENCE: unit-tested (tests/unit/test_plan_diff.py); not yet run by a real pipeline.
"""
from __future__ import annotations

import json
import re
import sys

from drift import IGNORED_ATTRS, RESULT_LINE

SECRET_NAME = re.compile(r"(?i)pwd|passw|secret|community|token|key$")
ITEM_FIELDS = 8


def _safe(name: str, value):
    return "(hidden)" if SECRET_NAME.search(name) else value


def _item_label(item) -> str:
    """A short, secret-free description of the loop item: `tenant=sales, epg=Web_EPG`."""
    if isinstance(item, dict):
        parts = [f"{k}={_safe(k, v)}" for k, v in item.items()
                 if isinstance(v, (str, int, float, bool)) and v != ""][:ITEM_FIELDS]
        return ", ".join(parts)
    return "" if item is None else str(item)[:200]


def _children(body: dict) -> list[dict]:
    """Children the run would write with real settings, by class, with those settings."""
    out = []
    for child in body.get("children") or []:
        for cls, cbody in child.items():
            attrs = {a: _safe(a, v) for a, v in (cbody.get("attributes") or {}).items() if a not in IGNORED_ATTRS}
            if attrs or cbody.get("children"):
                out.append({"class": cls, "settings": attrs})
    return out


def details_from_check(lines) -> list[dict]:
    """One entry per object the dry run would create or change a setting of."""
    out = []
    for line in lines:
        m = RESULT_LINE.match(line)
        if not m:
            continue
        try:
            r = json.loads(m.group(2))
        except ValueError:
            continue
        sent = r.get("sent")
        if not r.get("changed") or not isinstance(sent, dict) or not sent:
            continue
        cls, body = next(iter(sent.items()))
        previous = r.get("previous") or []
        now = ((previous[0].get(cls) or {}).get("attributes") or {}) if previous else {}
        action = "update" if previous else "create"
        settings = []
        for attr, value in (body.get("attributes") or {}).items():
            if attr in IGNORED_ATTRS:
                continue
            before = now.get(attr) if previous else None
            if previous and before == value:
                continue
            settings.append({"name": attr, "before": _safe(attr, before) if before is not None else None,
                             "after": _safe(attr, value)})
        children = _children(body)
        if action == "update" and not settings and not children:
            continue  # only the owner label: not a change of setting
        out.append({"action": action, "class": cls, "dn": now.get("dn", ""), "item": _item_label(r.get("item")),
                    "settings": settings, "children": children})
    return out


def main(argv) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 1
    try:
        with open(argv[1], encoding="utf-8", errors="replace") as fh:
            details = details_from_check(fh)
    except OSError as exc:
        print(f"ERROR: cannot read {argv[1]}: {exc.strerror}")
        return 1
    with open(argv[2], "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"objects": details}, fh, indent=1)
    creates = sum(d["action"] == "create" for d in details)
    print(f"[ansible-diff] {len(details)} object(s): {creates} to create, {len(details) - creates} to change")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
