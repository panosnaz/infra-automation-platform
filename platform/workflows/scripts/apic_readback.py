"""Read every object the platform deployed back from the APIC, after an apply (2026-11-20).

    apic_readback.py terraform-dns  < `terraform show -json`  > terraform-dns.json
    apic_readback.py read  ansible-desired.yaml terraform-dns.json  apic-readback.json

Why: a document's "Configuration on the APIC" table (the NIPs' Section 8.1) asks what the APIC
actually holds. The AI agent cannot read the APIC: the MCP server has no APIC login, by design.
The pipeline can, so it reads each deployed object here and keeps the result as an artifact,
which the agent then reads through get_apic_readback.

Which objects: every DN in the Terraform state (Terraform's foundation classes; the IDs of the
ACI provider's resources are DNs) plus every object Ansible declares (`executor_objects`). Each is
read on its own with its direct children: settings sub-objects and relations (fvRsBd, fvRsCons
with its `state`, fvRsPathAtt, ...), one level deeper for a settings child that is not a relation
(bgpRRP -> bgpRRNodePEp), and the object's own faults (asked for explicitly: the APIC leaves
them out of `rsp-subtree=children` otherwise). One read per object, instead of a subtree
read of uni/fabric, which this APIC refuses ("result dataset is too big", measured 2026-11-20).

Never written: an SNMP community (its DN is the community string), and any secret value from the
environment, masked as "(hidden)" wherever it would appear. A missing DN list for one owner is a
warning, not a failure: the other owner's objects are still read.

Credentials: TF_VAR_aci_url / _username / _password (load-vault-creds.sh), via apic_backup.Apic.
Exit 0: report written. Exit 1: bad input, or the APIC could not be reached at all.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone

import yaml

from apic_backup import ApicError, _apic_from_env  # noqa: F401  (_apic_from_env replaced in tests)
from mask_secrets import secrets_from_env

SECRET_ENV = ("TF_VAR_aci_password", "TF_VAR_vmm_vcenter_password", "TF_VAR_snmp_community_strings",
              "TF_VAR_local_user_passwords", "APIC_EXPORT_PASSPHRASE", "ACI_BGP_PEER_PASSWORDS")
SECRET_TYPES = ("snmp_community",)          # Terraform types whose DN is a secret
NOISE_ATTRS = {"dn", "status", "modTs", "uid", "childAction", "lcOwn", "userdom", "extMngdBy",
               "monPolDn", "ownerKey", "ownerTag"}
_NOISE_PREFIXES = ("fault", "health", "stats", "tag", "aaaRbac", "event")
_REVERSE_RELATION = re.compile(r"Rt[A-Z]")
_RELATION = re.compile(r"Rs[A-Z]")
_DN = re.compile(r"^(uni|topology)/")
FAULT_ATTRS = ("code", "severity", "descr", "lc")
HIDDEN = "(hidden)"


def is_noise(cls: str) -> bool:
    """Operational or bookkeeping children: faults (reported separately), health, stats, tags,
    and reverse relations (another object pointing here, not a setting of this one)."""
    return cls.startswith(_NOISE_PREFIXES) or bool(_REVERSE_RELATION.search(cls))


def terraform_dns(state: dict) -> list[dict]:
    """{dn, owner, source} for every managed ACI resource in `terraform show -json` output."""
    out, seen = [], set()

    def walk(module: dict):
        for r in module.get("resources") or []:
            dn = str((r.get("values") or {}).get("id") or "")
            if r.get("mode") != "managed" or not _DN.match(dn) or any(t in r.get("type", "") for t in SECRET_TYPES):
                continue
            if dn not in seen:
                seen.add(dn)
                out.append({"dn": dn, "owner": "terraform", "source": r.get("address", "")})
        for child in module.get("child_modules") or []:
            walk(child)

    walk((state.get("values") or {}).get("root_module") or {})
    return out


def _attrs(raw: dict) -> dict:
    return {k: v for k, v in raw.items() if k not in NOISE_ATTRS and v not in ("", None)}


def _split(children: list[dict]):
    """(settings children as (class, attributes, rn), faults) from an APIC children list."""
    kept, faults = [], []
    for child in children or []:
        cls, body = next(iter(child.items()))
        a = body.get("attributes") or {}
        if cls in ("faultInst", "faultDelegate"):
            fault = {k: a[k] for k in FAULT_ATTRS if a.get(k)}
            if cls == "faultDelegate":
                fault["delegated"] = True
            faults.append(fault)
        elif not is_noise(cls):
            kept.append((cls, {"rn": a.get("rn", ""), **_attrs({k: v for k, v in a.items() if k != "rn"})}, a.get("rn", "")))
    return kept, faults


def _read_one(apic, dn: str, separately: set[str]) -> dict:
    # `rsp-subtree-include=faults` is required: without it the APIC leaves faultInst out of the
    # children (measured 2026-12-11 on 6.2(1g): F0749 on a vPC pair, absent from all 199 objects of
    # pipeline 448's read-back). With it, the APIC returns the children and the object's faults.
    rows = apic.get(f"mo/{dn}.json?rsp-subtree=children&rsp-subtree-include=faults")
    if not rows:
        return {"found": False}
    cls, body = next(iter(rows[0].items()))
    kept, faults = _split(body.get("children"))
    children = []
    for child_cls, attrs, rn in kept:
        child_dn = f"{dn}/{rn}"
        if child_dn in separately:
            continue
        entry = {"class": child_cls, "attributes": attrs}
        if not _RELATION.search(child_cls):
            deeper = apic.get(f"mo/{child_dn}.json?rsp-subtree=children")
            if deeper:
                _, deeper_body = next(iter(deeper[0].items()))
                grand, _ = _split(deeper_body.get("children"))
                if grand:
                    entry["children"] = [{"class": c, "attributes": a} for c, a, _ in grand]
        children.append(entry)
    out = {"found": True, "class": cls, "attributes": _attrs(body.get("attributes") or {}), "children": children}
    if faults:
        out["faults"] = faults
    return out


def read_back(apic, entries: list[dict]) -> dict:
    """Read each DN once. An error on one object is recorded (found: None), never fatal."""
    by_dn: dict[str, dict] = {}
    for e in entries:
        if e["dn"] in by_dn:
            by_dn[e["dn"]]["sources"].append(e.get("source", ""))
        else:
            by_dn[e["dn"]] = {"dn": e["dn"], "owner": e["owner"], "sources": [e.get("source", "")]}
    separately = set(by_dn)
    objects = []
    for dn in sorted(by_dn):
        obj = by_dn[dn]
        try:
            obj.update(_read_one(apic, dn, separately))
        except ApicError as exc:
            obj.update({"found": None, "error": str(exc)[:300]})
        objects.append(obj)
    by_owner: dict[str, int] = {}
    for o in objects:
        by_owner[o["owner"]] = by_owner.get(o["owner"], 0) + 1
    summary = {
        "objects": len(objects),
        "found": sum(o["found"] is True for o in objects),
        "missing": sum(o["found"] is False for o in objects),
        "unreadable": sum(o["found"] is None for o in objects),
        "with_faults": sum(bool(o.get("faults")) for o in objects),
        "by_owner": dict(sorted(by_owner.items())),
    }
    return {"version": 1, "summary": summary, "objects": objects}


def dumps(result: dict, secrets: list[str]) -> str:
    text = json.dumps(result, indent=1, ensure_ascii=False)
    for s in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(s, HIDDEN)
    return text


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[1] == "terraform-dns":
        try:
            state = json.loads(sys.stdin.read())
        except ValueError:
            print("ERROR: no Terraform state JSON on stdin", file=sys.stderr)
            return 1
        print(json.dumps(terraform_dns(state), indent=1))
        return 0
    if len(argv) != 5 or argv[1] != "read":
        print(__doc__)
        return 1
    _, _, desired_path, tf_path, out_path = argv
    try:
        declared = yaml.safe_load(open(desired_path, encoding="utf-8"))["executor_objects"] or []
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: cannot read {desired_path}: {type(exc).__name__}", file=sys.stderr)
        return 1
    warning = None
    try:
        tf = json.load(open(tf_path, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        tf, warning = [], (f"{tf_path} is missing or unreadable: only the Ansible-declared objects were read, "
                           "the terraform-owned ones are not in this report")
    entries = tf + [{"dn": dn, "owner": "ansible", "source": "declared"} for dn in declared]
    try:
        result = read_back(_apic_from_env(), entries)
    except ApicError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    result["read_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result["pipeline_id"] = os.environ.get("CI_PIPELINE_ID")
    if warning:
        result["warning"] = warning
    with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(dumps(result, secrets_from_env(list(SECRET_ENV))))
    s = result["summary"]
    print(f"Read back {s['objects']} object(s): {s['found']} found, {s['missing']} missing, "
          f"{s['unreadable']} unreadable, {s['with_faults']} with faults; by owner {s['by_owner']}")
    for o in result["objects"]:
        if o["found"] is not True or o.get("faults"):
            state = {True: "faults", False: "MISSING", None: "UNREADABLE"}[o["found"]]
            print(f"  {state:<10} {o['owner']:<9} {o['dn']}  {[f.get('code') for f in o.get('faults') or []]}")
    if warning:
        print(f"WARNING: {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
