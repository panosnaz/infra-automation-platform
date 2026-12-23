"""Report hand-made APIC changes to Ansible-owned objects, each with a proposed Nautobot change.

Usage: drift.py report DESIRED.yaml PRUNE_PLAN.json CHECK_RAW.txt OUT.json [NETASCODE.yaml]

NETASCODE.yaml (the generated document) lets the report check what a hand-made L3Out names (VRF,
domain, contracts, match rules, OSPF policies) and run the executor's own checks on it; without it a
hand-made L3Out is listed but not offered.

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

The audit log alone is not enough (found live 2026-11-13, pipeline 105): after a GUI edit was
adopted and applied, Nautobot went back to the old value, and the old audit record still read
"changed away from Nautobot's value". So the start of the last successful ansible_owner_apply job
on this branch is read from GitLab (PIPELINE_STATUS_TOKEN, read_api, as write_results.py does). A
successful apply leaves every declared setting equal to Nautobot, so a `changed` or `deleted`
difference whose last APIC change is OLDER than that apply can only come from Nautobot. The rule
never makes something hand-made; when the time cannot be read the audit log decides alone. The two
clocks (GitLab's and the APIC's) are compared as they are: a GUI edit made within their skew of
an apply's start can be misjudged.

CHECK_RAW.txt: `ansible-playbook -v apply.yml --check -e aci_output_level=info` with
ANSIBLE_CALLBACK_RESULT_FORMAT=json and ANSIBLE_CALLBACK_FORMAT_PRETTY=false (one JSON per item).

EVIDENCE: live-verified 2026-11-13 for an added BD subnet and a changed EPG description (pipelines
102, 103, 105; Evidence-Matrix.md) and 2026-11-14 for a whole hand-made contract (pipelines 139,
145, 147) and 2026-11-17 for a whole hand-made BGP L3Out (pipelines 174, 175, 178). The other
classes, `deleted`, the L3Out refusals and the last-apply rule are unit-tested only.
A domain binding's immediacy (pre-provision kept, a changed binding re-bound whole; 2026-12-23)
is unit-tested only: a live test needs a hand change on the APIC.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

import yaml

IGNORED_ATTRS = {"annotation", "status", "dn", "rn", "childAction", "password"}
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


def _when(text) -> datetime | None:
    """An ISO time from the APIC or GitLab as an aware datetime (no zone = UTC), or None."""
    try:
        t = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def settled_by_apply(change: dict, records: list[dict] | None, last_apply) -> bool:
    """True when the APIC change the audit log would blame is older than the last successful apply.
    That apply left the object equal to Nautobot, so today's difference comes from Nautobot."""
    limit = _when(last_apply)
    if limit is None or not records or change["kind"] == "added":
        return False
    if change["kind"] == "deleted":
        blamed = [records[0]] if records[0].get("ind") == "deletion" else []
    else:
        blamed = [next((r for r in records if r.get("ind") == "modification"
                        and _was_changed_from(r.get("changeSet"), attr) is not None), None)
                  for attr in change.get("attributes") or {}]
    times = [_when(r.get("created")) if r else None for r in blamed]
    return bool(times) and all(t is not None and t < limit for t in times)


def _get_json(url: str, token: str):
    req = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token})
    with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (the CI's own GitLab)
        return json.loads(resp.read())


def last_owner_apply(env=None, fetch=_get_json, pages: int = 5) -> str | None:
    """started_at of the newest successful ansible_owner_apply job on this branch, or None.
    Best effort: no token, no GitLab or no such job means None, and the audit log decides alone."""
    env = os.environ if env is None else env
    api = env.get("GITLAB_INTERNAL_API_URL") or env.get("CI_API_V4_URL")   # as the Terraform state address does
    project, ref, token = (env.get(k) for k in ("CI_PROJECT_ID", "CI_COMMIT_REF_NAME", "PIPELINE_STATUS_TOKEN"))
    if not all((api, project, ref, token)):
        return None
    try:
        for page in range(1, pages + 1):
            jobs = fetch(f"{api}/projects/{project}/jobs?scope[]=success&per_page=100&page={page}", token)
            if not jobs:
                return None
            for job in jobs:   # GitLab lists the newest first
                if job.get("name") == "ansible_owner_apply" and job.get("ref") == ref and job.get("started_at"):
                    return job["started_at"]
    except Exception:  # noqa: BLE001
        return None
    return None


# ---- the proposed Nautobot change (the reverse of the generator, for the classes a tool covers) ----

_BD_SUBNET = re.compile(r"^uni/tn-([^/]+)/BD-([^/]+)/subnet-\[(.+)\]$")
_EPG = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)$")
_EPG_CONTRACT = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)/rs(cons|prov)-([^/]+)$")
_EPG_DOMAIN = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)/rsdomAtt-\[uni/(phys|vmmp-VMware/dom)-([^/\]]+)\]$")
_EXT_SUBNET = re.compile(r"^uni/tn-([^/]+)/out-([^/]+)/instP-([^/]+)/extsubnet-\[(.+)\]$")
_STATIC_PATH = re.compile(r"^uni/tn-([^/]+)/ap-([^/]+)/epg-([^/]+)/rspathAtt-\[(.+)\]$")
_PORT_PATH = re.compile(r"^topology/pod-(\d+)/paths-(\d+)/pathep-\[eth(\d+)/(\d+)\]$")
_FILTER = re.compile(r"^uni/tn-([^/]+)/flt-([^/]+)$")
_FILTER_ENTRY = re.compile(r"^uni/tn-([^/]+)/flt-([^/]+)/e-([^/]+)$")
_CONTRACT = re.compile(r"^uni/tn-([^/]+)/brc-([^/]+)$")
_SUBJECT = re.compile(r"^uni/tn-([^/]+)/brc-([^/]+)/subj-([^/]+)$")
_BD_SCOPES = {"private", "public", "shared", "public,shared"}
_EXT_SCOPES = {"import-security", "export-rtctrl", "import-rtctrl", "shared-rtctrl", "shared-security"}
# fvRsDomAtt values the platform can store (bind_epg_domain). Resolution immediacy also has
# pre-provision (deploy on the AAEP's ports without waiting for a host); deployment does not.
_RES_IMMEDIACY = {"immediate", "lazy", "pre-provision"}
_INSTR_IMMEDIACY = {"immediate", "lazy"}
_DOMATT_IMMEDIACY = (("resImedcy", "resolution_immediacy", _RES_IMMEDIACY),
                     ("instrImedcy", "deployment_immediacy", _INSTR_IMMEDIACY))


def _flags(value: str) -> list[str]:
    return sorted(f for f in (value or "").split(",") if f)


def propose(change: dict) -> tuple[dict | None, str]:
    """({"tool", "arguments"} | None, reason when None). `change["apic"]` holds the object's
    attributes on the APIC for an added object."""
    kind, dn, cls = change["kind"], change["dn"], change["class"]
    apic = change.get("apic") or {}
    children = [tuple(c) for c in change.get("apic_children") or []]   # [(class, attributes)]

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
        if kind == "changed":
            # bind_epg_domain replaces the whole entry, so both values are sent as the APIC holds them.
            if set(change.get("attributes") or {}) - {"resImedcy", "instrImedcy"} or change.get("children"):
                return None, "only a domain binding's immediacy can be adopted"
            if not apic:
                return None, "the binding's current state on the APIC could not be read"
        for attr, arg, allowed in _DOMATT_IMMEDIACY:
            if apic.get(attr) in allowed:
                args[arg] = apic[attr]
        return {"tool": "bind_epg_domain", "arguments": args}, ""

    m = _EPG.match(dn)
    if m and cls == "fvAEPg":
        tenant, ap, epg = m.groups()
        if kind == "deleted":
            return {"tool": "delete_tenant_object",
                    "arguments": {"tenant": tenant, "kind": "epg", "name": epg, "application_profile": ap}}, ""
        if kind == "added":
            # Nautobot stores an EPG as a VLAN record, which needs a VLAN ID; the APIC's EPG has
            # none. The approver supplies it (adopt_gui_change vlan_id=...).
            bd = next((a.get("tnFvBDName") for c, a in children if c == "fvRsBd" and a.get("tnFvBDName")), None)
            if not bd:
                return None, "the EPG has no bridge domain on the APIC, and Nautobot needs one"
            args = {"tenant": tenant, "application_profile": ap, "name": epg, "bridge_domain": bd}
            if apic.get("descr"):
                args["description"] = apic["descr"]
            return {"tool": "create_epg", "arguments": args, "needs_from_approver": {
                "vid": "VLAN ID (1-4094) for the EPG's record in Nautobot; the APIC holds none"}}, ""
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
        return {"tool": "remove_external_epg_subnet", "arguments": base}, ""

    m = _STATIC_PATH.match(dn)
    if m and cls == "fvRsPathAtt":
        tenant, ap, epg, path = m.groups()
        port = _PORT_PATH.match(path)
        if not port:
            return None, ("only a static path on a single port can be adopted; a port-channel or vPC path "
                          "made on the APIC has no adoption mapping yet (the executor deploys them since "
                          "2026-12-11), and the executor does not run FEX paths")
        pod, node, module, portno = (int(x) for x in port.groups())
        base = {"tenant": tenant, "application_profile": ap, "epg": epg, "pod_id": pod, "node_id": node,
                "module": module, "port": portno}
        if kind == "deleted":
            return {"tool": "unbind_epg_static_path", "arguments": base}, ""
        if kind == "added":
            if not apic.get("encap") or apic.get("primaryEncap", "unknown") != "unknown":
                return None, "a static path without an encapsulation, or with a primary encapsulation, has no tool"
            mode = apic.get("mode") or "regular"
            if mode not in ("regular", "native", "untagged"):
                return None, f"static path mode '{mode}' has no Nautobot equivalent"
            return {"tool": "create_static_path_binding",
                    "arguments": {**base, "encap": apic["encap"], "mode": mode}}, ""
        return None, "a changed static path setting has no tool: remove and add the path"

    m = _FILTER_ENTRY.match(dn)
    if m and cls == "vzEntry":
        tenant, flt, name = m.groups()
        if kind == "deleted":
            return {"tool": "delete_filter_entry",
                    "arguments": {"tenant": tenant, "filter_name": flt, "entry_name": name}}, ""
        if kind == "changed" and not apic:
            return None, "the entry's current state on the APIC could not be read"
        # added, or changed: create_filter_entry replaces an entry of the same name in place.
        entry, why = _entry_spec(apic)
        if entry is None:
            return None, why
        return {"tool": "create_filter_entry", "arguments": {"tenant": tenant, "filter_name": flt, "entry": entry}}, ""

    m = _FILTER.match(dn)
    if m and cls == "vzFilter":
        tenant, flt = m.groups()
        if kind == "deleted":
            return {"tool": "delete_tenant_object", "arguments": {"tenant": tenant, "kind": "filter", "name": flt}}, ""
        if kind == "added":
            entries = []
            for c, a in children:
                if c != "vzEntry":
                    continue
                entry, why = _entry_spec(a)
                if entry is None:
                    return None, f"entry {a.get('name')}: {why}"
                entries.append(entry)
            if not entries:
                return None, "the filter has no entries on the APIC, and Nautobot stores a filter with at least one"
            args = {"tenant": tenant, "name": flt, "entries": sorted(entries, key=lambda e: e["name"])}
            if apic.get("descr"):
                args["description"] = apic["descr"]
            return {"tool": "create_filter", "arguments": args}, ""
        return None, "a changed filter setting has no tool"

    m = _SUBJECT.match(dn)
    if m and cls == "vzSubj":
        tenant, contract, subj = m.groups()
        if kind == "deleted":
            return {"tool": "delete_contract_subject",
                    "arguments": {"tenant": tenant, "contract": contract, "name": subj}}, ""
        if kind == "changed" and not apic:
            return None, "the subject's current state on the APIC could not be read"
        # added, or changed: create_contract_subject replaces a subject of the same name in place.
        return _subject_proposal(tenant, contract, subj, apic, children)

    m = _CONTRACT.match(dn)
    if m and cls == "vzBrCP":
        tenant, contract = m.groups()
        if kind == "deleted":
            return {"tool": "delete_tenant_object",
                    "arguments": {"tenant": tenant, "kind": "contract", "name": contract}}, ""
        if kind == "added":
            return _contract_proposal(tenant, contract, change, apic, children)
        return None, "a changed contract setting has no tool"

    m = _L3OUT.match(dn)
    if m and cls == "l3extOut":
        if kind == "added":
            return _l3out_proposal(m.group(1), change)
        if kind == "deleted":
            return None, ("an L3Out deleted by hand is not adopted yet (a bridge domain may still link to it); "
                          "remove it in Nautobot with delete_tenant_object if that is intended")
        return None, "a changed L3Out setting has no tool"

    return None, f"no MCP tool can express this {cls} change yet; enter it in Nautobot by hand"


def _subject_proposal(tenant, contract, subj, apic: dict, children: list) -> tuple[dict | None, str]:
    """One subject as the APIC holds it, as a create_contract_subject call (which replaces in place)."""
    kinds = {c for c, _ in children}
    if kinds & {"vzInTerm", "vzOutTerm"}:
        return None, "a one-way subject (separate in and out filters) has no tool"
    # Since 2026-12-08 create_contract_subject carries the subject's service graph. State it
    # explicitly ('' when the APIC has none): left out, the tool keeps Nautobot's graph, and a graph
    # removed in the GUI would come back with the next apply instead of being adopted.
    graph = next((a.get("tnVnsAbsGraphName") or "" for c, a in children if c == "vzRsSubjGraphAtt"), "")
    if "vzRsSubjGraphAtt" in kinds and not graph:
        return None, "the subject's service graph could not be read by name"
    filters = sorted(a["tnVzFilterName"] for c, a in children if c == "vzRsSubjFiltAtt" and a.get("tnVzFilterName"))
    if not filters:
        return None, "the subject has no filters on the APIC, and Nautobot stores a subject with at least one"
    if apic.get("targetDscp", "unspecified") != "unspecified":
        return None, "a subject with a target DSCP cannot be run by the Ansible executor yet"
    args = {"tenant": tenant, "contract": contract, "name": subj, "filters": filters,
            "apply_both_directions": True, "reverse_filter_ports": apic.get("revFltPorts", "yes") == "yes"}
    if apic.get("prio", "unspecified") != "unspecified":
        args["priority"] = apic["prio"]
    if apic.get("descr"):
        args["description"] = apic["descr"]
    args["service_graph"] = graph
    return {"tool": "create_contract_subject", "arguments": args}, ""


_CONTRACT_SCOPES = ("context", "tenant", "application-profile", "global")


def _contract_proposal(tenant, contract, change: dict, apic: dict, children: list) -> tuple[dict | None, str]:
    """A whole hand-made contract as ordered steps under one approval, or a refusal for the whole of it.

    `change["subjects"]`: its hand-made subjects as the report lists them ({"dn", "apic", "apic_children"});
    `change["known_filters"]`: the filters Nautobot declares for this tenant. Never half a contract: one
    part that cannot be adopted refuses all of it.

    create_contract makes the contract with one subject named "<contract>-subj". So the steps are:
    create_contract; create_contract_subject for every subject the APIC holds (a subject of that
    default name is replaced in place); then delete_contract_subject for the default one, unless
    the APIC holds a subject of that name.
    """
    scope = apic.get("scope") or "context"
    if scope not in _CONTRACT_SCOPES:
        return None, f"contract scope '{scope}' has no Nautobot equivalent"
    other = sorted({c for c, _ in children if c != "vzSubj"})
    if other:
        return None, f"the contract holds {', '.join(other)} on the APIC, which no tool can express"
    listed = {}
    for s in change.get("subjects") or []:
        m = _SUBJECT.match(s["dn"])
        if m:
            listed[m.group(3)] = s
    for name in sorted(a.get("name", "") for c, a in children if c == "vzSubj"):
        if name not in listed:
            return None, (f"subject '{name}' of this contract is not in the report as hand-made (it carries a label, "
                          "or could not be read), so the contract cannot be adopted whole")
    if not listed:
        return None, "the contract has no subject on the APIC, and Nautobot stores a contract with at least one"
    known = set(change.get("known_filters") or [])
    steps = []
    for name in sorted(listed):
        s = listed[name]
        step, why = _subject_proposal(tenant, contract, name, s.get("apic") or {},
                                      [tuple(c) for c in s.get("apic_children") or []])
        if step is None:
            return None, f"subject '{name}': {why}"
        unknown = [f for f in step["arguments"]["filters"] if f not in known]
        if unknown:
            return None, (f"subject '{name}': filter '{unknown[0]}' is not in Nautobot for this tenant; adopt or "
                          "create that filter first, then read the next report")
        steps.append(step)
    args = {"tenant": tenant, "name": contract, "filter_name": steps[0]["arguments"]["filters"][0], "scope": scope}
    if apic.get("descr"):
        args["description"] = apic["descr"]
    default = f"{contract}-subj"
    if default not in listed:
        steps.append({"tool": "delete_contract_subject",
                      "arguments": {"tenant": tenant, "contract": contract, "name": default}})
    return {"tool": "create_contract", "arguments": args, "then": steps}, ""


# ---- a whole hand-made L3Out (scope: knowledge/architecture/ACI-L3Out-Adoption-Scope.md) ----

_L3OUT = re.compile(r"^uni/tn-([^/]+)/out-([^/]+)$")
_NODE_PATH = re.compile(r"^topology/pod-(\d+)/node-(\d+)$")
_L3_NOISE = {"dn", "annotation", "userdom", "nameAlias", "ownerKey", "ownerTag", "configIssues", "status",
             "childAction", "uid", "lcOwn", "modTs", "extMngdBy", "monPolDn"}
# Per class: the attributes Nautobot holds. A class not listed cannot be adopted.
_L3_MODEL = {
    "l3extOut": {"name", "descr"}, "l3extRsEctx": {"tnFvCtxName"}, "l3extRsL3DomAtt": {"tDn"},
    "bgpExtP": set(), "ospfExtP": {"areaId", "areaType"},
    "l3extInstP": {"name", "descr"}, "l3extSubnet": {"ip", "scope", "aggregate"},
    "fvRsProv": {"tnVzBrCPName"}, "fvRsCons": {"tnVzBrCPName"},
    "l3extRsInstPToProfile": {"direction", "tnRtctrlProfileName"},
    "l3extLNodeP": {"name", "descr"}, "l3extRsNodeL3OutAtt": {"tDn", "rtrId", "rtrIdLoopBack"},
    "ipRouteP": {"ip", "pref", "rtCtrl", "descr"}, "ipNexthopP": {"nhAddr", "pref"},
    "l3extLIfP": {"name", "descr"}, "l3extRsPathL3OutAtt": {"tDn", "addr", "encap", "ifInstT", "mode", "mtu"},
    "bgpPeerP": {"addr", "adminSt", "allowedSelfAsCnt", "ttl", "weight"}, "bgpAsP": {"asn"},
    "bgpLocalAsnP": {"localAsn"}, "ospfIfP": set(), "ospfRsIfPol": {"tnOspfIfPolName"},
    "rtctrlProfile": {"name", "type", "descr"}, "rtctrlCtxP": {"name", "order", "action", "descr"},
    "rtctrlRsCtxPToSubjP": {"tnRtctrlSubjPName"},
    # Relations the APIC creates by itself, with no target: defaults, not settings.
    "l3extRsArpIfPol": set(), "l3extRsNdIfPol": set(), "l3extRsEgressQosDppPol": set(),
    "l3extRsIngressQosDppPol": set(), "l3extRsLIfPCustQosPol": set(), "fvRsCustQosPol": set(),
    "bgpRsPeerPfxPol": set(),
}
# APIC defaults of the attributes Nautobot does not hold: any other value refuses the L3Out. Read live
# 2026-11-17 from the lab's two L3Outs (tests/unit/fixtures/l3out-apic-2026-11-17.json) and, for ipRouteP
# and ipNexthopP, from a hand-made L3Out the same day (pipeline 171 refused it on fromPfxLen '0', which
# the object model had not shown). An empty value always counts as default.
_L3_DEFAULTS = {
    "l3extOut": {"enforceRtctrl": "export", "mplsEnabled": "no", "targetDscp": "unspecified"},
    "l3extInstP": {"floodOnEncap": "disabled", "matchT": "AtleastOne", "pcEnfPref": "unenforced",
                   "prefGrMemb": "exclude", "prio": "unspecified", "targetDscp": "unspecified"},
    "fvRsProv": {"intent": "install", "matchT": "AtleastOne", "prio": "unspecified"},
    "fvRsCons": {"intent": "install", "prio": "unspecified"},
    "l3extLNodeP": {"tag": "yellow-green", "targetDscp": "unspecified"},
    "l3extLIfP": {"prio": "unspecified", "tag": "yellow-green"},
    "l3extRsPathL3OutAtt": {"autostate": "disabled", "encapScope": "local", "ipv6Dad": "enabled",
                            "isMultiPodDirect": "no", "llAddr": "::", "mac": "00:22:BD:F8:19:FF",
                            "targetDscp": "unspecified"},
    "bgpPeerP": {"addrTCtrl": "af-ucast", "connectivityType": "tenant"},
    "bgpLocalAsnP": {"asnPropagate": "none"},
    "ospfExtP": {"areaCost": "1", "areaCtrl": "redistribute,summary", "multipodInternal": "no"},
    "ospfIfP": {"authKeyId": "1", "authType": "none"},
    "rtctrlProfile": {"autoContinue": "no"},
    "ipRouteP": {"aggregate": "no", "fromPfxLen": "0", "toPfxLen": "0"},
    "ipNexthopP": {"type": "prefix"},
}


def _parent(dn: str) -> str:
    return dn[: -len(_last_rn(dn)) - 1]


def _l3out_rebuild(l3dn: str, subtree: list) -> tuple[dict | None, str]:
    """The L3Out as one aci_l3outs entry (the shape Nautobot stores), or None and why not.
    `subtree`: [(class, attributes)] of the L3Out and everything under it, config-only."""
    objs = [(c, a) for c, a in subtree if a.get("dn")]
    rel = lambda dn: dn[len(l3dn):] or "/"   # noqa: E731
    for cls, a in objs:
        if cls not in _L3_MODEL:
            return None, f"the L3Out holds {cls} at {rel(a['dn'])}, which Nautobot cannot hold"
        for k, v in a.items():
            default = _L3_DEFAULTS.get(cls, {}).get(k)
            if k in _L3_NOISE or k in _L3_MODEL[cls] or v in ("", None) or v == default:
                continue
            return None, (f"{cls} at {rel(a['dn'])}: {k} is '{v}', a setting Nautobot cannot hold "
                          f"(adoptable only at the APIC default '{default or ''}')")
    used = set()

    def under(parent, cls):
        found = sorted((a for c, a in objs if c == cls and _parent(a["dn"]) == parent), key=lambda a: a["dn"])
        used.update(a["dn"] for a in found)
        return found

    top = next((a for c, a in objs if c == "l3extOut" and a["dn"] == l3dn), None)
    if top is None:
        return None, "the L3Out could not be read from the APIC"
    used.add(l3dn)
    out = {"name": top["name"]}
    ctx = under(l3dn, "l3extRsEctx")
    if not ctx or not ctx[0].get("tnFvCtxName"):
        return None, "the L3Out has no VRF on the APIC, and Nautobot needs one"
    out["vrf"] = ctx[0]["tnFvCtxName"]
    dom = under(l3dn, "l3extRsL3DomAtt")
    if dom:
        m = re.match(r"^uni/l3dom-([^/]+)$", dom[0].get("tDn", ""))
        if not m:
            return None, f"the L3Out's domain '{dom[0].get('tDn')}' is not an L3 domain"
        out["domain"] = m.group(1)
    bgp, ospf = under(l3dn, "bgpExtP"), under(l3dn, "ospfExtP")
    if bgp and ospf:
        return None, "the L3Out runs both BGP and OSPF, and Nautobot holds one routing protocol per L3Out"
    if bgp or ospf:
        out["protocol"] = "bgp" if bgp else "ospf"
    if top.get("descr"):
        out["description"] = top["descr"]

    epgs = []
    for e in under(l3dn, "l3extInstP"):
        epg = {"name": e["name"], **({"description": e["descr"]} if e.get("descr") else {})}
        subnets = []
        for s in under(e["dn"], "l3extSubnet"):
            scope = _flags(s.get("scope")) or ["import-security"]
            if not set(scope) <= _EXT_SCOPES:
                return None, f"external subnet {s['ip']}: scope {scope} has no Nautobot equivalent"
            if "shared-security" in scope and "import-security" not in scope:
                return None, (f"external subnet {s['ip']}: shared-security without import-security, which Nautobot "
                              "would change (it always adds import-security)")
            subnets.append({"ip": s["ip"], "scope": scope, **({"aggregate": _flags(s["aggregate"])}
                                                              if _flags(s.get("aggregate")) else {})})
        under(e["dn"], "fvRsCustQosPol")
        for key, cls in (("provided_contracts", "fvRsProv"), ("consumed_contracts", "fvRsCons")):
            names = [r["tnVzBrCPName"] for r in under(e["dn"], cls)]
            if names:
                epg[key] = names
        rps = [{"name": r["tnRtctrlProfileName"], "direction": r["direction"]}
               for r in under(e["dn"], "l3extRsInstPToProfile")]
        epgs.append({**epg, **({"subnets": subnets} if subnets else {}), **({"route_control_profiles": rps} if rps else {})})

    nps, ospf_ifs = [], []
    for np_ in under(l3dn, "l3extLNodeP"):
        nodes = []
        for n in under(np_["dn"], "l3extRsNodeL3OutAtt"):
            m = _NODE_PATH.match(n.get("tDn", ""))
            if not m:
                return None, f"border leaf '{n.get('tDn')}' is not a single node"
            routes = []
            for r in under(n["dn"], "ipRouteP"):
                # A next hop's preference is often "unspecified": then Nautobot holds none and the executor
                # sends none, leaving the APIC's value as it is.
                hops = [{"ip": h["nhAddr"], **({"preference": int(h["pref"])} if str(h.get("pref", "")).isdigit() else {})}
                        for h in under(r["dn"], "ipNexthopP")]
                routes.append({"prefix": r["ip"], "preference": int(r.get("pref") or 1),
                               **({"bfd": True} if "bfd" in _flags(r.get("rtCtrl")) else {}),
                               **({"description": r["descr"]} if r.get("descr") else {}),
                               **({"next_hops": hops} if hops else {})})
            nodes.append({"pod_id": int(m.group(1)), "node_id": int(m.group(2)), "router_id": n.get("rtrId", ""),
                          "router_id_as_loopback": n.get("rtrIdLoopBack") == "yes",
                          **({"static_routes": routes} if routes else {})})
        ifps = []
        for ifp in under(np_["dn"], "l3extLIfP"):
            for cls in ("l3extRsArpIfPol", "l3extRsNdIfPol", "l3extRsEgressQosDppPol", "l3extRsIngressQosDppPol",
                        "l3extRsLIfPCustQosPol"):
                under(ifp["dn"], cls)
            interfaces = []
            for p in under(ifp["dn"], "l3extRsPathL3OutAtt"):
                port = _PORT_PATH.match(p.get("tDn", ""))
                if not port:
                    return None, (f"interface '{p.get('tDn')}' is not a single port; the Ansible executor does not run "
                                  "port-channel or vPC L3Out interfaces yet")
                pod, node, module, portno = (int(x) for x in port.groups())
                kind = p.get("ifInstT") or "l3-port"
                vlan = p.get("encap", "")[5:] if p.get("encap", "").startswith("vlan-") else None
                if kind not in ("ext-svi", "sub-interface", "l3-port") or (kind != "l3-port") != (vlan is not None):
                    return None, f"interface eth{module}/{portno} on node {node}: type '{kind}' with encapsulation '{p.get('encap')}'"
                intf = {"node_id": node, "module": module, "port": portno, "pod_id": pod, "svi": kind == "ext-svi",
                        "mode": p.get("mode") or "regular", "mtu": p.get("mtu") or "inherit",
                        "interface_key": f"{node}/{module}/{portno}"}
                if p.get("addr") and p["addr"] != "0.0.0.0":
                    intf["ip"] = p["addr"]
                if vlan is not None:
                    intf["vlan"] = int(vlan)
                peers = []
                for b in under(p["dn"], "bgpPeerP"):
                    remote, local = under(b["dn"], "bgpAsP"), under(b["dn"], "bgpLocalAsnP")
                    under(b["dn"], "bgpRsPeerPfxPol")
                    if not remote or not local:
                        return None, f"BGP peer {b['addr']}: no {'remote' if not remote else 'local'} AS, and Nautobot needs both"
                    peers.append({"ip": b["addr"], "remote_as": int(remote[0]["asn"]), "local_as": int(local[0]["localAsn"]),
                                  "admin_state": b.get("adminSt", "enabled") == "enabled", "ttl": int(b.get("ttl") or 1),
                                  "weight": int(b.get("weight") or 0),
                                  "allowed_self_as_count": int(b.get("allowedSelfAsCnt") or 0),
                                  "interface_key": intf["interface_key"]})
                if peers:
                    intf["bgp_peers"] = peers
                interfaces.append(intf)
            for o in under(ifp["dn"], "ospfIfP"):
                pol = under(o["dn"], "ospfRsIfPol")
                ospf_ifs.append({"name": "ospf", "interface_key": f"{np_['name']}/{ifp['name']}",
                                 **({"policy": pol[0]["tnOspfIfPolName"]} if pol and pol[0].get("tnOspfIfPolName") else {})})
            ifps.append({"name": ifp["name"], **({"description": ifp["descr"]} if ifp.get("descr") else {}),
                         **({"interfaces": interfaces} if interfaces else {})})
        nps.append({"name": np_["name"], **({"description": np_["descr"]} if np_.get("descr") else {}),
                    **({"nodes": nodes} if nodes else {}), **({"interface_profiles": ifps} if ifps else {})})

    if ospf_ifs and not ospf:
        return None, "OSPF is configured on an interface profile, but the L3Out does not run OSPF"
    if ospf:
        area = ospf[0].get("areaId") or "backbone"
        area = "0.0.0.0" if area in ("backbone", "0", "0.0.0.0") else area
        area_type = ospf[0].get("areaType") or "regular"
        if not ospf_ifs and (area != "0.0.0.0" or area_type != "regular"):
            return None, "the OSPF area is set, but no interface profile runs OSPF, so Nautobot has nowhere to hold it"
        for o in ospf_ifs:
            o.update({"area": area, "area_type": area_type})

    rcps = []
    for p in under(l3dn, "rtctrlProfile"):
        ctxs = []
        for c in under(p["dn"], "rtctrlCtxP"):
            rules = under(c["dn"], "rtctrlRsCtxPToSubjP")
            if len(rules) > 1:
                return None, f"route-control context {c['name']} matches several rules, and Nautobot holds one"
            ctxs.append({"name": c["name"], "order": int(c.get("order") or 0), "action": c.get("action") or "permit",
                         **({"match_rule": rules[0]["tnRtctrlSubjPName"]} if rules else {}),
                         **({"description": c["descr"]} if c.get("descr") else {})})
        rcps.append({"name": p["name"], "type": p.get("type") or "global",
                     **({"description": p["descr"]} if p.get("descr") else {}), **({"contexts": ctxs} if ctxs else {})})

    left = sorted({a["dn"] for _, a in objs} - used)
    if left:
        cls = next(c for c, a in objs if a["dn"] == left[0])
        return None, f"the L3Out holds {cls} at {rel(left[0])}, where Nautobot has no place for it"
    for key, value in (("external_epgs", epgs), ("node_profiles", nps), ("ospf_interfaces", ospf_ifs),
                       ("route_control_profiles", rcps)):
        if value:
            out[key] = value
    return out, ""


def _l3out_reference_problem(tenant: str, entry: dict, nac: dict | None) -> str:
    """Why Nautobot could not hold this L3Out as it is, or "". Names what to adopt or create first."""
    if not nac:
        return "the report was run without the NetAsCode document, so the L3Out's references cannot be checked"
    apic = nac.get("apic") or {}
    t = next((x for x in apic.get("tenants") or [] if x.get("name") == tenant), None)
    if t is None:
        return f"tenant {tenant} is not in Nautobot"
    names = lambda key: {x.get("name") for x in t.get(key) or []}   # noqa: E731
    if entry["vrf"] not in names("vrfs"):
        return f"VRF '{entry['vrf']}' is not in Nautobot for this tenant: create or adopt it first"
    domains = {d.get("name") for d in (apic.get("access_policies") or {}).get("l3_domains") or []}
    domains |= {l3.get("domain") for x in apic.get("tenants") or [] for l3 in x.get("l3outs") or []}
    if entry.get("domain") and entry["domain"] not in domains:
        return f"L3 domain '{entry['domain']}' is not in Nautobot: declare it first (Terraform owns L3 domains)"
    contracts = names("contracts")
    for e in entry.get("external_epgs") or []:
        for c in (e.get("provided_contracts") or []) + (e.get("consumed_contracts") or []):
            if c not in contracts:
                return (f"external EPG {e['name']}: contract '{c}' is not in Nautobot for this tenant (a contract of "
                        "tenant common is not adopted yet): adopt or create it first, then read the next report")
    rules = names("match_rules")
    for p in entry.get("route_control_profiles") or []:
        for c in p.get("contexts") or []:
            if c.get("match_rule") and c["match_rule"] not in rules:
                return f"route-control profile {p['name']}: match rule '{c['match_rule']}' is not in Nautobot: create it first"
    # Declared, or named by an L3Out Nautobot already holds (desired.py declares those the same way).
    # Any other policy would be declared as broadcast, overwriting a hand-made policy's own settings.
    policies = names("ospf_interface_policies") | {o.get("policy") for l3 in t.get("l3outs") or []
                                                  for o in l3.get("ospf_interfaces") or []}
    for o in entry.get("ospf_interfaces") or []:
        if o.get("policy") and o["policy"] not in policies:
            return (f"OSPF interface policy '{o['policy']}' is not in Nautobot: create it first with "
                    "create_ospf_interface_policy, with the settings the APIC holds")
    import desired
    before = set(desired.build(nac)[2])
    trial = copy.deepcopy(nac)
    tt = next(x for x in trial["apic"]["tenants"] if x.get("name") == tenant)
    tt.setdefault("l3outs", []).append(copy.deepcopy(entry))
    new = [u for u in desired.build(trial)[2] if u not in before]
    return f"the Ansible executor would refuse it: {new[0]}" if new else ""


def _l3out_proposal(tenant: str, change: dict) -> tuple[dict | None, str]:
    """A whole hand-made L3Out as ONE create_whole_l3out call, or a refusal for all of it."""
    import prune
    subtree = [tuple(x) for x in change.get("subtree") or []]
    if not subtree:
        return None, "the L3Out's objects could not be read from the APIC"
    foreign = set(change.get("foreign_dns") or [])
    labelled = sorted(a["dn"] for c, a in subtree if c in prune.PRUNABLE and a.get("dn") not in foreign)
    if labelled:
        return None, (f"{labelled[0]} inside this L3Out carries the platform's label, so this is not a hand-made "
                      "L3Out; it is not adopted")
    entry, why = _l3out_rebuild(change["dn"], subtree)
    if entry is None:
        return None, why
    why = _l3out_reference_problem(tenant, entry, change.get("nac"))
    if why:
        return None, why
    proposal = {"tool": "create_whole_l3out", "arguments": {"tenant": tenant, "l3out": entry}}
    peers = [p["ip"] for n in entry.get("node_profiles") or [] for i in n.get("interface_profiles") or []
             for x in i.get("interfaces") or [] for p in x.get("bgp_peers") or []]
    if peers:
        proposal["may_take_from_approver"] = {"bgp_password_refs": (
            f"for peers {', '.join(peers)}: the Vault reference of each peer's password, if it has one. The APIC "
            "never returns a password, so this report cannot see it. Without a reference, a password the peer "
            "has stays on the APIC only.")}
    return proposal, ""


def _entry_spec(a: dict) -> tuple[dict | None, str]:
    """One vzEntry's APIC attributes as the `entry` argument of create_filter / create_filter_entry.
    Refused when the Ansible executor could not run the result (it would stop every later pipeline)."""
    import yaml_delta
    spec = {"name": a.get("name", ""), "ether_type": a.get("etherT") or "unspecified",
            "ip_protocol": a.get("prot") or "unspecified"}
    for attr, key in (("sFromPort", "source_from_port"), ("sToPort", "source_to_port"),
                      ("dFromPort", "dest_from_port"), ("dToPort", "dest_to_port"),
                      ("arpOpc", "arp_opcode"), ("icmpv4T", "icmpv4_type"), ("icmpv6T", "icmpv6_type"),
                      ("matchDscp", "match_dscp")):
        if a.get(attr) and a[attr] != "unspecified":
            spec[key] = a[attr]
    if _flags(a.get("tcpRules")) and _flags(a["tcpRules"]) != ["unspecified"]:
        spec["tcp_rules"] = _flags(a["tcpRules"])
    for attr, key in (("stateful", "stateful"), ("applyToFrag", "apply_to_fragments")):
        if a.get(attr) == "yes":
            spec[key] = True
    if a.get("descr"):
        spec["description"] = a["descr"]
    unsupported: list[str] = []
    if "match_dscp" in spec:
        unsupported.append("match_dscp (the Ansible executor does not run it yet)")
    yaml_delta._entry_item(unsupported, "entry", spec)
    if not spec["name"] or unsupported:
        return None, "; ".join(unsupported) or "the entry has no name"
    return spec, ""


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
                 apic_attrs=None, history=None, apic_children=None, last_apply=None,
                 apic_subtree=None, nac=None) -> dict:
    """Pure assembly. `apic_attrs(dn) -> dict`, `apic_children(dn) -> [(class, attributes)]`,
    `apic_subtree(dn) -> [(class, attributes)]` and `history(dn) -> [records newest first] | None` do
    the APIC reads. `last_apply`: start of the last successful apply (ISO text) or None. `nac`: the
    generated NetAsCode document, for a hand-made L3Out's references."""
    changes = [{"kind": "added", "class": o["class"], "dn": o["dn"],
                "apic": (apic_attrs(o["dn"]) if apic_attrs else {}) or {},
                "apic_children": [list(c) for c in (apic_children(o["dn"]) if apic_children else [])]}
               for o in foreign]
    added = {c["dn"]: c for c in changes}
    edited = changed_from_check(check_lines)
    for c in edited:
        # An edited entry or subject is adopted by replacing it, which needs all of it as the APIC holds it.
        # A domain binding is re-bound whole (bind_epg_domain replaces the entry): same need.
        if c["class"] in ("vzEntry", "vzSubj", "fvRsDomAtt"):
            c["apic"] = (apic_attrs(c["dn"]) if apic_attrs else {}) or {}
            c["apic_children"] = [list(x) for x in (apic_children(c["dn"]) if apic_children else [])]
    changes += edited
    # Only the top of a missing subtree: its children are gone (or not yet made) with it.
    gone = [dn for dn in declared if dn not in on_apic]
    changes += [{"kind": "deleted", "class": _class_of(dn), "dn": dn} for dn in gone
                if not any(dn != g and dn.startswith(g + "/") for g in gone)]
    out = []
    foreign_dns = sorted(o["dn"] for o in foreign)
    hand_made_l3outs = {c["dn"]: c for c in changes if c["kind"] == "added" and c["class"] == "l3extOut"}
    for c in hand_made_l3outs.values():
        c["subtree"] = [list(x) for x in (apic_subtree(c["dn"]) if apic_subtree else [])]
        c["foreign_dns"], c["nac"] = foreign_dns, nac
    for c in changes:
        m = _CONTRACT.match(c["dn"]) if c["kind"] == "added" and c["class"] == "vzBrCP" else None
        if m:
            c["subjects"] = [x for x in added.values() if x["class"] == "vzSubj" and x["dn"].startswith(c["dn"] + "/subj-")]
            c["known_filters"] = sorted(f.group(2) for f in map(_FILTER.match, declared) if f and f.group(1) == m.group(1))
    for c in sorted(changes, key=lambda c: (c["dn"], c["kind"])):
        records = history(c["dn"]) if history else None
        side = attribute(c, records)
        proposal, reason = propose(c)
        settled = side == "apic" and settled_by_apply(c, records, last_apply)
        if settled:
            side, proposal = "nautobot", None
            reason = ("the APIC was last changed before the last successful apply, which left it equal to "
                      "Nautobot: the difference comes from Nautobot, intent the run has not applied yet")
        elif side != "apic":
            proposal, reason = None, {
                "nautobot": "Nautobot's value was never on the APIC: this is intent the run has not applied yet",
                "unknown": "the APIC audit log does not show that this was changed by hand",
            }[side]
        # A hand-made object inside another hand-made object.
        parent = added.get(c["dn"][: -len(_last_rn(c["dn"])) - 1]) if c["kind"] == "added" else None
        adopt_after = None
        l3 = next((d for d in hand_made_l3outs if c["kind"] == "added" and c["dn"].startswith(d + "/")), None)
        if l3 is not None:
            parent = None
            proposal, reason = None, f"adopted together with its L3Out [{change_id(hand_made_l3outs[l3])}]"
        if parent is not None:
            pid = change_id(parent)
            if parent["class"] in ("vzFilter", "vzSubj"):
                proposal, reason = None, f"adopted together with its {parent['class']} [{pid}]"
            elif parent["class"] == "vzBrCP":
                proposal, reason = None, f"adopted together with its contract [{pid}]"
            else:
                adopt_after = pid   # e.g. a binding of a hand-made EPG: Nautobot needs the EPG first
        entry = {"id": change_id(c), "kind": c["kind"], "class": c["class"], "dn": c["dn"],
                 "changed_side": side, "description": describe(c),
                 "attributes": c.get("attributes") or {}, "adoptable": proposal is not None,
                 "proposal": proposal, "not_adoptable_reason": reason}
        if adopt_after and proposal is not None:
            entry["adopt_after"] = adopt_after
        if records and side == "apic":
            r = records[0]
            entry["last_apic_change"] = {"user": r.get("user", ""), "time": r.get("created", ""),
                                         "action": r.get("ind", ""), "detail": r.get("descr", "")}
        out.append(entry)
    return {"version": 1, "last_apply_at": last_apply if _when(last_apply) else None, "changes": out,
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
            for n, step in enumerate(e["proposal"].get("then") or [], start=2):
                print(f"        then (step {n}): {step['tool']} {json.dumps(step['arguments'], sort_keys=True)}")
            for name, what in (e["proposal"].get("needs_from_approver") or {}).items():
                print(f"      the approver must supply {name}: {what}")
            for name, what in (e["proposal"].get("may_take_from_approver") or {}).items():
                print(f"      the approver may supply {name}: {what}")
            if e.get("adopt_after"):
                print(f"      adopt [{e['adopt_after']}] first")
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

    def children(dn):
        try:
            data = call(f"/api/mo/{dn}.json?query-target=children&rsp-prop-include=config-only")["imdata"]
            return [(cls, body["attributes"]) for o in data for cls, body in o.items()]
        except Exception:  # noqa: BLE001
            return []

    def subtree(dn):
        try:
            data = call(f"/api/mo/{dn}.json?query-target=subtree&rsp-prop-include=config-only")["imdata"]
            return [(cls, body["attributes"]) for o in data for cls, body in o.items()]
        except Exception:  # noqa: BLE001
            return []

    def history(dn):
        try:
            q = (f'/api/node/class/aaaModLR.json?query-target-filter=eq(aaaModLR.affected,"{dn}")'
                 "&order-by=aaaModLR.created|desc&page-size=30")
            return [o["aaaModLR"]["attributes"] for o in call(q)["imdata"]]
        except Exception:  # noqa: BLE001
            return None

    return attrs, history, children, subtree


def main(argv):
    if len(argv) not in (6, 7) or argv[1] != "report":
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
    attrs, history, children, subtree = _apic_readers(call)
    nac = yaml.safe_load(open(argv[6], encoding="utf-8")) if len(argv) == 7 else None
    report = build_report(doc["executor_objects"], on_apic, plan.get("foreign") or [], lines, attrs, history,
                          children, last_apply=last_owner_apply(), apic_subtree=subtree, nac=nac)
    with open(argv[5], "w", encoding="utf-8", newline="\n") as fh:
        json.dump(report, fh, indent=1)
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
