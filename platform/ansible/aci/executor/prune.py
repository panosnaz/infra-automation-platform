"""Prune and audit for the Ansible-owned ACI classes of one customer.

Usage: prune.py plan  DESIRED.yaml PLAN.json     read the APIC, decide, print; changes nothing
       prune.py apply PLAN.json                  delete exactly what PLAN.json lists under "prune"

The full run of apply.yml never deletes. This does, and only this:
  an object of a prunable class, inside the customer's scope, stamped `orchestrator:ansible`,
  that DESIRED.yaml no longer declares.
The stamp is the memory: Ansible wrote it when it created the object, so nothing else is needed
to know the object is the platform's and was removed from Nautobot.

Never pruned: an object without that stamp (it is reported as FOREIGN: someone made it by hand, or
another tool did); an object outside the scope; anything when DESIRED.yaml declares no object at all
(a failed or partial Nautobot read must never empty a customer: fail closed).

Also reported: declared objects that exist without the stamp (ADOPT: the next apply stamps them).

Credentials: TF_VAR_aci_url / _username / _password (load-vault-creds.sh). Never printed.
Exit 0: ok. Exit 1: bad input or APIC error. Exit 4: refused (fail closed).
EVIDENCE: unit-tested (decision logic); the APIC calls are live-verified only where Evidence-Matrix says so.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import ssl
import sys
import urllib.request

import yaml

STAMP = "orchestrator:ansible"

# Classes the prune may delete and the audit reports. These are the objects apply.yml creates by
# name. Helper children a module creates under them (l3extRsEctx, ospfExtP, fvRsBd, ...) are not
# listed: they live and die with their parent.
PRUNABLE = (
    "fvSubnet", "fvRsBDToOut", "fvAp", "fvAEPg", "fvRsDomAtt", "fvRsPathAtt", "fvRsCons", "fvRsProv",
    "vzFilter", "vzEntry", "vzBrCP", "vzSubj", "vzRsSubjFiltAtt", "vzRsSubjGraphAtt",
    "vzRsAnyToCons", "vzRsAnyToProv", "ospfIfPol", "rtctrlSubjP", "rtctrlMatchRtDest",
    "l3extOut", "l3extInstP", "l3extSubnet", "l3extRsInstPToProfile", "l3extLNodeP",
    "l3extRsNodeL3OutAtt", "ipRouteP", "ipNexthopP", "l3extLIfP", "l3extRsPathL3OutAtt",
    "bgpPeerP", "ospfIfP", "rtctrlProfile", "rtctrlCtxP", "infraHPortS", "infraPortBlk",
    "bfdIfPol", "bfdIfP",   # 2026-12-14
)

# cisco.aci 3.0.0 creates these as part of their parent's task and writes no annotation on them
# (measured 2026-11-10 and 2026-11-11), so they can never carry their own stamp: after the migration
# they even keep Terraform's old one. Their own annotation is ignored; they count as stamped when
# their parent is. Key: class; value: the RN prefix that starts the object's own RN.
STAMP_FROM_PARENT = {"l3extRsInstPToProfile": "/rsinstPToProfile-"}


def _stamped(o: dict, by_dn: dict) -> bool:
    marker = STAMP_FROM_PARENT.get(o["class"])
    if marker:
        parent = by_dn.get(o["dn"].rsplit(marker, 1)[0])
        return bool(parent) and parent.get("annotation") == STAMP
    return o.get("annotation") == STAMP


def decide(declared: list[str], scope: list[str], found: list[dict]) -> dict:
    """Pure decision. `found`: [{"class", "dn", "annotation"}] read from the APIC within scope.

    Returns {"prune": [...], "foreign": [...], "adopt": [...]}; prune is ordered children first and
    holds only the topmost object of each removed subtree (the APIC removes the rest with it).
    Raises ValueError to refuse.
    """
    if not declared:
        raise ValueError("no declared objects: refusing to prune (a customer is never emptied by an empty input)")
    if not scope:
        raise ValueError("empty scope: refusing to prune")
    want = set(declared)
    outside = sorted(d for d in want if not d.startswith(tuple(scope)))
    if outside:
        raise ValueError(f"declared objects outside the customer's scope, e.g. {outside[:3]}")
    prune, foreign, adopt = [], [], []
    by_dn = {o["dn"]: o for o in found}
    for o in found:
        dn, stamped = o["dn"], _stamped(o, by_dn)
        if o["class"] not in PRUNABLE or not dn.startswith(tuple(scope)):
            continue
        if dn in want:
            if not stamped:
                adopt.append(o)
        elif stamped:
            prune.append(o)
        else:
            foreign.append(o)
    gone = {o["dn"] for o in prune}
    top = [o for o in prune if not any(o["dn"] != g and o["dn"].startswith(g + "/") for g in gone)]
    # A hand-made object under something being pruned would be deleted with it: refuse instead.
    doomed = sorted(f["dn"] for f in foreign if any(f["dn"].startswith(o["dn"] + "/") for o in top))
    if doomed:
        raise ValueError("pruning would also delete objects not made by the platform, e.g. "
                         f"{doomed[:3]}: remove or adopt them first")
    top.sort(key=lambda o: (-o["dn"].count("/"), o["dn"]))
    key = lambda o: o["dn"]  # noqa: E731
    return {"prune": top, "foreign": sorted(foreign, key=key), "adopt": sorted(adopt, key=key)}


def _session():
    url, usr, pw = (os.environ["TF_VAR_aci_" + k] for k in ("url", "username", "password"))
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx),
                                     urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(path, body=None, method=None):
        req = urllib.request.Request(url.rstrip("/") + path, method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        return json.load(op.open(req, timeout=60))

    call("/api/aaaLogin.json", {"aaaUser": {"attributes": {"name": usr, "pwd": pw}}})
    return call


def read_scope(call, scope: list[str]) -> list[dict]:
    """Every object of a prunable class under each scope root, with its stamp."""
    found = []
    for root in scope:
        q = (f"/api/mo/{root.rstrip('/')}.json?query-target=subtree"
             f"&target-subtree-class={','.join(PRUNABLE)}&rsp-prop-include=config-only")
        for o in call(q)["imdata"]:
            cls, body = next(iter(o.items()))
            a = body["attributes"]
            found.append({"class": cls, "dn": a["dn"], "annotation": a.get("annotation", "")})
    return found


def _print(plan: dict):
    for title, key in (("PRUNE (stamped by the platform, no longer declared)", "prune"),
                       ("FOREIGN (not made by the platform; reported only, never deleted)", "foreign"),
                       ("ADOPT (declared, exists without the stamp; the next apply stamps it)", "adopt")):
        print(f"{title}: {len(plan[key])}")
        for o in plan[key]:
            print(f"  {o['class']:<22} {o['dn']}")


def main(argv):
    if len(argv) == 4 and argv[1] == "plan":
        try:
            doc = yaml.safe_load(open(argv[2], encoding="utf-8"))
            declared, scope = doc["executor_objects"], doc["executor_scope"]
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: cannot read {argv[2]}: {type(exc).__name__}")
            return 1
        try:
            plan = decide(declared, scope, read_scope(_session(), scope))
        except ValueError as exc:
            print(f"REFUSED: {exc}")
            return 4
        with open(argv[3], "w", encoding="utf-8", newline="\n") as fh:
            json.dump(plan, fh, indent=1)
        _print(plan)
        return 0
    if len(argv) == 3 and argv[1] == "apply":
        plan = json.load(open(argv[2], encoding="utf-8"))
        call = _session()
        for o in plan["prune"]:
            call(f"/api/mo/{o['dn']}.json", method="DELETE")
            print(f"deleted {o['class']} {o['dn']}")
        print(f"Pruned: {len(plan['prune'])}")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
