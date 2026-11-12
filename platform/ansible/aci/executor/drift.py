"""Report hand-made APIC changes to Ansible-owned objects, each with a proposed Nautobot change.

Usage: drift.py report DESIRED.yaml PRUNE_PLAN.json CHECK_RAW.txt OUT.json

Read-only. It changes nothing on the APIC and never writes to Nautobot. A person approves one
proposal at a time through the MCP tool `adopt_gui_change`, which writes it into Nautobot through
the existing tools; the normal pipeline run follows (ADR-023, "approved adoption").

Three kinds of difference between the APIC and Nautobot:
  added    an object of an Ansible class, inside the customer's scope, that Nautobot does not
           declare and that carries no platform label (the prune plan's FOREIGN list)
  changed  a declared object whose setting differs on the APIC (from the dry run: cisco.aci
           returns what it would send, and the object as it is now)
  deleted  a declared object that is not on the APIC

A difference does not say which side changed: `changed` and `deleted` also appear when Nautobot
was edited and the run has not applied it yet. The APIC's audit log (aaaModLR) decides:
  changed  is hand-made only when, for every differing setting, the newest audit record that
           touches it changed it AWAY from Nautobot's value (Old = Nautobot's value)
  deleted  is hand-made only when the newest audit record of the object is a deletion
Anything the audit log cannot confirm is listed but not offered for adoption (fail closed).

CHECK_RAW.txt: `ansible-playbook -v apply.yml --check -e aci_output_level=info` with
ANSIBLE_CALLBACK_RESULT_FORMAT=json and ANSIBLE_CALLBACK_FORMAT_PRETTY=false (one JSON per item).

EVIDENCE: unit-tested; see Evidence-Matrix.md for what was run live.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys

import yaml

IGNORED_ATTRS = {"annotation", "status", "dn", "rn", "childAction"}
RESULT_LINE = re.compile(r"(ok|changed|failed|fatal): \[[^\]]+\].*? => (\{.*\})\s*$")

# ---- reading the dry run ----


def _own_diffs(sent: dict, previous: dict) -> dict:
    """{attr: {"apic": value now, "nautobot": value the run would write}} for one object."""
    cls, body = next(iter(sent.items()))
    now = (previous.get(cls) or {}).get("attributes") or {}
    return {a: {"apic": now.get(a, ""), "nautobot": v}
            for a, v in (body.get("attributes") or {}).items() if a not in IGNORED_ATTRS}


def _child_classes(sent: dict) -> list[str]:
    """Classes of children the run would write with real settings (not only a label)."""
    _, body = next(iter(sent.items()))
    out = []
    for child in body.get("children") or []:
        for ccls, cbody in child.items():
            if any(a not in IGNORED_ATTRS for a in (cbody.get("attributes") or {})) or cbody.get("children"):
                out.append(ccls)
    return sorted(set(out))


def changed_from_check(lines) -> list[dict]:
    """Declared objects that exist on the APIC with a different setting. One entry per object."""
    out = []
    for line in lines:
        m = RESULT_LINE.match(line)
        if not m:
            continue
        try:
            r = json.loads(m.group(2))
        except ValueError:
            continue
        sent, previous = r.get("sent"), r.get("previous")
        if not r.get("changed") or not isinstance(sent, dict) or not sent or not previous:
            continue  # unchanged, or the object is not there (that is "deleted", found by DN)
        cls = next(iter(sent))
        attrs = _own_diffs(sent, previous[0])
        children = _child_classes(sent)
        if not attrs and not children:
            continue  # label only: adoption stamp, not a difference
        dn = ((previous[0].get(cls) or {}).get("attributes") or {}).get("dn", "")
        out.append({"kind": "changed", "class": cls, "dn": dn, "attributes": attrs,
                    "children": children, "item": r.get("item")})
    return out


# ---- which side changed ----


def _canon(item) -> str:
    return json.dumps(item, sort_keys=True, default=str)


def _was_changed_from(change_set: str, attr: str):
    """The Old value of `attr` in one modification record's changeSet, or None when not in it.
    Format (APIC 6.x, read live 2026-11-12): "descr (Old: a, New: b), prio (Old: x, New: y)"."""
    m = re.search(r"(?:^|, )" + re.escape(attr) + r" \(Old: (.*?), New: (.*?)\)(?=, [A-Za-z]\w* \(Old: |$)",
                  change_set or "")
    return m.group(1) if m else None


def attribute(change: dict, records: list[dict] | None) -> str:
    """'apic' (hand-made), 'nautobot' (intent not applied yet) or 'unknown'.
    `records`: the object's audit records (aaaModLR), newest first: [{"ind", "changeSet", ...}]."""
    if change["kind"] == "added":
        return "apic"
    if records is None:
        return "unknown"
    if change["kind"] == "deleted":
        if not records:
            return "nautobot"          # never existed: Nautobot declares something new
        return "apic" if records[0].get("ind") == "deletion" else "unknown"
    if not change.get("attributes"):
        return "unknown"               # only a child differs; the child's history is not read
    for attr, diff in change["attributes"].items():
        old = next((o for o in (_was_changed_from(r.get("changeSet"), attr) for r in records
                                if r.get("ind") == "modification") if o is not None), None)
        if old is None:
            return "nautobot"          # never changed on the APIC: Nautobot's value was never there
        if old != str(diff["nautobot"]):
            return "unknown"
    return "apic"


# ---- the proposed Nautobot change (the reverse of the generator, for the classes a tool covers) ----

_BD_SUBNET = re.compile(r"^uni/tn-([^/]+)/BD-([^/]+)/subnet-\[(.+)\]$")
_EPG = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)$")
_EPG_CONTRACT = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)/rs(cons|prov)-([^/]+)$")
_EPG_DOMAIN = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)/rsdomAtt-\[uni/(phys|vmmp-VMware/dom)-([^/\]]+)\]$")
_EXT_SUBNET = re.compile(r"^uni/tn-([^/]+)/out-([^/]+)/instP-([^/]+)/extsubnet-\[(.+)\]$")
_BD_SCOPES = {"private", "public", "shared", "public,shared"}
_EXT_SCOPES = {"import-security", "export-rtctrl", "import-rtctrl", "shared-rtctrl", "shared-security"}
_IMMEDIACY = {"immediate": "immediate", "lazy": "lazy"}


def _flags(value: str) -> list[str]:
    return sorted(f for f in (value or "").split(",") if f)


def propose(change: dict) -> tuple[dict | None, str]:
    """({"tool", "arguments"} | None, reason when None). `change["apic"]` holds the object's
    attributes on the APIC for an added object."""
    kind, dn, cls = change["kind"], change["dn"], change["class"]
    apic = change.get("apic") or {}

    m = _BD_SUBNET.match(dn)
    if m and cls == "fvSubnet":
        tenant, bd, ip = m.groups()
        if kind == "deleted":
            return {"tool": "remove_bridge_domain_subnet",
                    "arguments": {"tenant": tenant, "bridge_domain": bd, "gateway_ip": ip}}, ""
        if kind == "added":
            scope = ",".join(_flags(apic.get("scope") or "private"))
            if scope not in _BD_SCOPES:
                return None, f"subnet scope '{scope}' has no Nautobot equivalent"
            args = {"tenant": tenant, "bridge_domain": bd, "gateway_ip": ip, "subnet_scope": scope}
            if apic.get("descr"):
                args["description"] = apic["descr"]
            return {"tool": "add_bridge_domain_subnet", "arguments": args}, ""
        return None, "a changed bridge-domain subnet setting has no single-subnet tool"

    m = _EPG_CONTRACT.match(dn)
    if m and cls in ("fvRsCons", "fvRsProv"):
        tenant, ap, epg, rel, contract = m.groups()
        if kind in ("added", "deleted"):
            return {"tool": "bind_epg_contract" if kind == "added" else "unbind_epg_contract",
                    "arguments": {"tenant": tenant, "application_profile": ap, "epg": epg, "contract": contract,
                                  "relation": "consumed" if rel == "cons" else "provided"}}, ""
        return None, "a changed contract binding setting (QoS priority) has no tool"

    m = _EPG_DOMAIN.match(dn)
    if m and cls == "fvRsDomAtt":
        tenant, ap, epg, dtype, domain = m.groups()
        args = {"tenant": tenant, "application_profile": ap, "epg": epg, "domain": domain,
                "domain_type": "physical" if dtype == "phys" else "vmm"}
        if kind == "deleted":
            return {"tool": "unbind_epg_domain", "arguments": args}, ""
        if kind == "added":
            for attr, arg in (("resImedcy", "resolution_immediacy"), ("instrImedcy", "deployment_immediacy")):
                if apic.get(attr) in _IMMEDIACY:
                    args[arg] = _IMMEDIACY[apic[attr]]
            return {"tool": "bind_epg_domain", "arguments": args}, ""
        return None, "a changed domain binding setting has no tool"

    m = _EPG.match(dn)
    if m and cls == "fvAEPg":
        tenant, ap, epg = m.groups()
        if kind == "deleted":
            return {"tool": "delete_tenant_object",
                    "arguments": {"tenant": tenant, "kind": "epg", "name": epg, "application_profile": ap}}, ""
        if kind == "added":
            return None, "a new EPG needs a VLAN ID in Nautobot, which the APIC does not hold: create it with create_epg"
        args, left = {}, []
        for attr, diff in (change.get("attributes") or {}).items():
            if attr == "descr" and diff["apic"]:
                args["description"] = diff["apic"]
            elif attr == "prefGrMemb" and diff["apic"] in ("include", "exclude"):
                args["preferred_group_member"] = diff["apic"] == "include"
            else:
                left.append(attr)
        if left or change.get("children") or not args:
            return None, ("no tool can set: " + ", ".join(left + (change.get("children") or []))
                          if left or change.get("children") else "an emptied description cannot be stored")
        return {"tool": "update_epg",
                "arguments": {"tenant": tenant, "application_profile": ap, "name": epg, **args}}, ""

    m = _EXT_SUBNET.match(dn)
    if m and cls == "l3extSubnet":
        tenant, l3out, extepg, ip = m.groups()
        base = {"tenant": tenant, "l3out": l3out, "external_epg": extepg, "ip": ip}
        if kind == "added":
            scope = _flags(apic.get("scope") or "import-security")
            if not set(scope) <= _EXT_SCOPES:
                return None, f"subnet scope {scope} has no Nautobot equivalent"
            args = {**base, "scope": scope}
            if _flags(apic.get("aggregate")):
                args["aggregate"] = _flags(apic["aggregate"])
            return {"tool": "add_external_epg_subnet", "arguments": args}, ""
        if kind == "changed":
            attrs = change.get("attributes") or {}
            if set(attrs) == {"scope"} and not change.get("children"):
                scope = _flags(attrs["scope"]["apic"])
                if scope and set(scope) <= _EXT_SCOPES:
                    return {"tool": "set_external_epg_subnet_scope", "arguments": {**base, "scope": scope}}, ""
            return None, "only the scope of an external subnet can be adopted"
        return None, "removing an external subnet has no tool"

    return None, f"no MCP tool can express this {cls} change yet; enter it in Nautobot by hand"


# ---- the report ----


def describe(change: dict) -> str:
    cls, dn = change["class"], change["dn"]
    if change["kind"] == "added":
        return f"{cls} {dn}: on the APIC, not in Nautobot"
    if change["kind"] == "deleted":
        return f"{cls} {dn}: in Nautobot, not on the APIC"
    parts = [f"{a}: APIC '{d['apic']}', Nautobot '{d['nautobot']}'" for a, d in sorted(change["attributes"].items())]
    parts += [f"child {c} differs" for c in change.get("children") or []]
    return f"{cls} {dn}: " + "; ".join(parts)


def change_id(change: dict) -> str:
    """Stable for the same difference; changes when the APIC value changes."""
    key = _canon([change["kind"], change["dn"], change.get("attributes"), change.get("children"),
                  change.get("apic")])
    return hashlib.sha256(key.encode()).hexdigest()[:10]


def build_report(declared: list[str], on_apic: set[str], foreign: list[dict], check_lines,
                 apic_attrs=None, history=None) -> dict:
    """Pure assembly. `apic_attrs(dn) -> dict` and `history(dn) -> [records newest first] | None`
    do the APIC reads."""
    changes = [{"kind": "added", "class": o["class"], "dn": o["dn"],
                "apic": (apic_attrs(o["dn"]) if apic_attrs else {}) or {}} for o in foreign]
    changes += changed_from_check(check_lines)
    # Only the top of a missing subtree: its children are gone (or not yet made) with it.
    gone = [dn for dn in declared if dn not in on_apic]
    changes += [{"kind": "deleted", "class": _class_of(dn), "dn": dn} for dn in gone
                if not any(dn != g and dn.startswith(g + "/") for g in gone)]
    out = []
    for c in sorted(changes, key=lambda c: (c["dn"], c["kind"])):
        records = history(c["dn"]) if history else None
        side = attribute(c, records)
        proposal, reason = propose(c)
        if side != "apic":
            proposal, reason = None, {
                "nautobot": "Nautobot's value was never on the APIC: this is intent the run has not applied yet",
                "unknown": "the APIC audit log does not show that this was changed by hand",
            }[side]
        entry = {"id": change_id(c), "kind": c["kind"], "class": c["class"], "dn": c["dn"],
                 "changed_side": side, "description": describe(c),
                 "attributes": c.get("attributes") or {}, "adoptable": proposal is not None,
                 "proposal": proposal, "not_adoptable_reason": reason}
        if records and side == "apic":
            r = records[0]
            entry["last_apic_change"] = {"user": r.get("user", ""), "time": r.get("created", ""),
                                         "action": r.get("ind", ""), "detail": r.get("descr", "")}
        out.append(entry)
    return {"version": 1, "changes": out,
            "summary": {"total": len(out),
                        "hand_made": sum(1 for e in out if e["changed_side"] == "apic"),
                        "adoptable": sum(1 for e in out if e["adoptable"])}}


# RN prefix -> class, for a declared DN that is not on the APIC (so the APIC cannot say).
_RN_CLASS = (("subnet-[", "fvSubnet"), ("rsBDToOut-", "fvRsBDToOut"), ("rscons-", "fvRsCons"),
             ("rsprov-", "fvRsProv"), ("rsdomAtt-[", "fvRsDomAtt"), ("rspathAtt-[", "fvRsPathAtt"),
             ("extsubnet-[", "l3extSubnet"), ("instP-", "l3extInstP"), ("epg-", "fvAEPg"), ("ap-", "fvAp"),
             ("flt-", "vzFilter"), ("e-", "vzEntry"), ("brc-", "vzBrCP"), ("subj-", "vzSubj"),
             ("rssubjFiltAtt-", "vzRsSubjFiltAtt"), ("rsSubjGraphAtt", "vzRsSubjGraphAtt"), ("out-", "l3extOut"))


def _last_rn(dn: str) -> str:
    """The last RN of a DN; a '/' inside [...] does not separate RNs."""
    depth = 0
    for i in range(len(dn) - 1, -1, -1):
        ch = dn[i]
        depth += ch == "]"
        depth -= ch == "["
        if ch == "/" and depth == 0:
            return dn[i + 1:]
    return dn


def _class_of(dn: str) -> str:
    rn = _last_rn(dn)
    return next((cls for prefix, cls in _RN_CLASS if rn.startswith(prefix)), "object")


def print_report(report: dict):
    s = report["summary"]
    print(f"APIC differs from Nautobot: {s['total']} | made on the APIC by hand: {s['hand_made']} "
          f"| can be adopted into Nautobot: {s['adoptable']}")
    for e in report["changes"]:
        who = e.get("last_apic_change")
        by = f" (last APIC change: {who['user']} at {who['time']}; {who['detail']})" if who else ""
        print(f"  [{e['id']}] {e['kind'].upper():<8} {e['description']}{by}")
        if e["adoptable"]:
            print(f"      adopt: {e['proposal']['tool']} {json.dumps(e['proposal']['arguments'], sort_keys=True)}")
        else:
            print(f"      not adoptable: {e['not_adoptable_reason']}")
    if s["hand_made"]:
        print("Unless a hand-made change is adopted into Nautobot first, approving this run undoes it "
              "(changed, deleted) or leaves it unmanaged (added).")


# ---- APIC reads (best effort; a failed read never fails the report) ----


def _apic_readers(call):
    def attrs(dn):
        try:
            data = call(f"/api/mo/{dn}.json?rsp-prop-include=config-only")["imdata"]
            return next(iter(data[0].values()))["attributes"] if data else {}
        except Exception:  # noqa: BLE001
            return {}

    def history(dn):
        try:
            q = (f'/api/node/class/aaaModLR.json?query-target-filter=eq(aaaModLR.affected,"{dn}")'
                 "&order-by=aaaModLR.created|desc&page-size=30")
            return [o["aaaModLR"]["attributes"] for o in call(q)["imdata"]]
        except Exception:  # noqa: BLE001
            return None

    return attrs, history


def main(argv):
    if len(argv) != 6 or argv[1] != "report":
        print(__doc__)
        return 1
    import prune
    doc = yaml.safe_load(open(argv[2], encoding="utf-8"))
    plan = json.load(open(argv[3], encoding="utf-8"))
    lines = open(argv[4], encoding="utf-8", errors="replace").read().splitlines()
    call = prune._session()
    on_apic = set()
    for root in doc["executor_scope"]:
        for o in call(f"/api/mo/{root.rstrip('/')}.json?query-target=subtree&rsp-prop-include=naming-only")["imdata"]:
            on_apic.add(next(iter(o.values()))["attributes"]["dn"])
    attrs, history = _apic_readers(call)
    report = build_report(doc["executor_objects"], on_apic, plan.get("foreign") or [], lines, attrs, history)
    with open(argv[5], "w", encoding="utf-8", newline="\n") as fh:
        json.dump(report, fh, indent=1)
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
