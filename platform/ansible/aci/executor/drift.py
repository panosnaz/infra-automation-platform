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
145, 147). The other classes, `deleted`, and the last-apply rule are
unit-tested only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone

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
_IMMEDIACY = {"immediate": "immediate", "lazy": "lazy"}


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
            return None, ("only a static path on a single port can be adopted; the Ansible executor does not "
                          "run port-channel, vPC or FEX paths yet")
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

    return None, f"no MCP tool can express this {cls} change yet; enter it in Nautobot by hand"


def _subject_proposal(tenant, contract, subj, apic: dict, children: list) -> tuple[dict | None, str]:
    """One subject as the APIC holds it, as a create_contract_subject call (which replaces in place)."""
    kinds = {c for c, _ in children}
    if kinds & {"vzInTerm", "vzOutTerm"}:
        return None, "a one-way subject (separate in and out filters) has no tool"
    if "vzRsSubjGraphAtt" in kinds:
        return None, "a subject with a service graph is not adopted by this tool"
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
                 apic_attrs=None, history=None, apic_children=None, last_apply=None) -> dict:
    """Pure assembly. `apic_attrs(dn) -> dict`, `apic_children(dn) -> [(class, attributes)]` and
    `history(dn) -> [records newest first] | None` do the APIC reads. `last_apply`: start of the
    last successful apply (ISO text) or None."""
    changes = [{"kind": "added", "class": o["class"], "dn": o["dn"],
                "apic": (apic_attrs(o["dn"]) if apic_attrs else {}) or {},
                "apic_children": [list(c) for c in (apic_children(o["dn"]) if apic_children else [])]}
               for o in foreign]
    added = {c["dn"]: c for c in changes}
    edited = changed_from_check(check_lines)
    for c in edited:
        # An edited entry or subject is adopted by replacing it, which needs all of it as the APIC holds it.
        if c["class"] in ("vzEntry", "vzSubj"):
            c["apic"] = (apic_attrs(c["dn"]) if apic_attrs else {}) or {}
            c["apic_children"] = [list(x) for x in (apic_children(c["dn"]) if apic_children else [])]
    changes += edited
    # Only the top of a missing subtree: its children are gone (or not yet made) with it.
    gone = [dn for dn in declared if dn not in on_apic]
    changes += [{"kind": "deleted", "class": _class_of(dn), "dn": dn} for dn in gone
                if not any(dn != g and dn.startswith(g + "/") for g in gone)]
    out = []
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

    def history(dn):
        try:
            q = (f'/api/node/class/aaaModLR.json?query-target-filter=eq(aaaModLR.affected,"{dn}")'
                 "&order-by=aaaModLR.created|desc&page-size=30")
            return [o["aaaModLR"]["attributes"] for o in call(q)["imdata"]]
        except Exception:  # noqa: BLE001
            return None

    return attrs, history, children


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
    attrs, history, children = _apic_readers(call)
    report = build_report(doc["executor_objects"], on_apic, plan.get("foreign") or [], lines, attrs, history,
                          children, last_apply=last_owner_apply())
    with open(argv[5], "w", encoding="utf-8", newline="\n") as fh:
        json.dump(report, fh, indent=1)
    print_report(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
