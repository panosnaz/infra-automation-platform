"""Thin python-gitlab wrapper -- read-only. The MCP Server queries pipeline
status here (Platform-v2-Reference-Architecture.md §7.7); it never triggers
pipelines itself -- that is a native Nautobot webhook (see the webhook
created against tenancy.tenant in Nautobot, not this client).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import gitlab
import requests

from mcp_server.errors import GitLabError

# ANSI colour codes and GitLab's per-line "<timestamp> 01O " / "01E " prefix.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_TRACE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z \d{2}[OE][+ ]?")

# Lines printed by platform/workflows/scripts/check_apic_faults.py --compare.
_FAULT_OK_RE = re.compile(r"^OK: no new configuration faults under (?P<scope>.+)$")
_FAULT_FAIL_RE = re.compile(r"^FAIL: this deployment introduced (?P<count>\d+) new fault")
_FAULT_LINE_RE = re.compile(
    r"^\s*\[(?P<severity>\w+)(?: \((?P<lc>[\w-]+)\))?\] (?P<code>F\d+)\s+(?P<dn>\S+)$"
)
_FAULT_UNREACHABLE_RE = re.compile(r"^FAIL \(fail-closed\): (?P<reason>.+)$")

_TERRAFORM_PLAN_RE = re.compile(r"Plan: (\d+) to add, (\d+) to change, (\d+) to destroy")
_TERRAFORM_APPLY_RE = re.compile(r"Apply complete! Resources: (\d+) added, (\d+) changed, (\d+) destroyed")
_TERRAFORM_NO_CHANGES = "No changes. Your infrastructure matches the configuration."
_TERRAFORM_ERROR_RE = re.compile(r"^(?:│\s*)?Error: (.+)$")

_MAX_ERRORS = 10


def clean_trace(trace: str) -> list[str]:
    """Job trace as plain lines: ANSI colour and the timestamp prefix removed."""
    lines = []
    for raw in trace.splitlines():
        line = _TRACE_PREFIX_RE.sub("", _ANSI_RE.sub("", raw))
        lines.append(line.rstrip())
    return lines


def parse_fault_check(lines: list[str]) -> dict:
    """Interpret check_apic_faults.py --compare output.

    Returns a status of "clean", "new_faults" or "unverifiable", never a guess:
    output it does not recognise is reported as "unrecognised" so a format
    change in the script shows up instead of reading as clean.
    """
    faults: list[dict] = []
    pending: dict | None = None
    status = "unrecognised"
    detail = ""
    for line in lines:
        if m := _FAULT_OK_RE.match(line):
            status, detail = "clean", m.group("scope")
        elif m := _FAULT_UNREACHABLE_RE.match(line):
            status, detail = "unverifiable", m.group("reason")
        elif _FAULT_FAIL_RE.match(line):
            status = "new_faults"
        elif m := _FAULT_LINE_RE.match(line):
            pending = {k: v for k, v in m.groupdict().items() if v is not None}
            faults.append(pending)
        elif pending is not None and line.startswith("      ") and line.strip():
            pending["descr"] = line.strip()
            pending = None
    return {"status": status, "detail": detail, "faults": faults}


def parse_terraform(lines: list[str]) -> dict:
    """Pull the plan or apply summary, and any errors, out of a Terraform job trace."""
    text = "\n".join(lines)
    result: dict = {}
    if m := _TERRAFORM_PLAN_RE.search(text):
        result["plan"] = dict(zip(("add", "change", "destroy"), map(int, m.groups())))
    elif _TERRAFORM_NO_CHANGES in text:
        result["plan"] = {"add": 0, "change": 0, "destroy": 0}
    if m := _TERRAFORM_APPLY_RE.search(text):
        result["apply"] = dict(zip(("added", "changed", "destroyed"), map(int, m.groups())))
    errors = []
    for line in lines:
        if (m := _TERRAFORM_ERROR_RE.match(line)) and len(errors) < _MAX_ERRORS:
            errors.append(m.group(1).strip())
    if errors:
        result["errors"] = errors
    return result


# --- plan content (get_plan_changes, 2026-10-18) -----------------------------------

_PLAN_ACTIONS_START = "Terraform will perform the following actions:"
_RESOURCE_LINE_RE = re.compile(
    r"^\s*# (?P<address>\S+) (?P<verb>will be created|will be updated in-place|will be destroyed|"
    r"must be replaced|will be read during apply|has changed|has been deleted)$"
)
_ACTIONS = {
    "will be created": "create", "will be updated in-place": "update", "will be destroyed": "delete",
    "must be replaced": "replace", "will be read during apply": "read",
}
_DRIFT = {"has changed": "changed", "has been deleted": "deleted"}
_ADDRESS_RE = re.compile(r'^(?P<resource>[a-z0-9_]+\.[A-Za-z0-9_-]+)(?:\[(?P<key>.+)\])?$')


def _split_address(address: str) -> dict:
    m = _ADDRESS_RE.match(address)
    resource = m.group("resource") if m else address.split("[", 1)[0]
    key = (m.group("key") if m else None) or ""
    return {"resource": resource, "type": resource.split(".", 1)[0], "key": key.strip('"')}


# --- attribute values inside one resource block (2026-11-19) ------------------------
# A resource block as Terraform prints it in a plan:
#   ~ resource "aci_bridge_domain" "this" {
#       ~ arp_flooding = "no" -> "yes"
#         id           = "uni/tn-sales/BD-x"            (unchanged: no marker, not reported)
#       + relation_x   = {                               (object value: its fields become relation_x.<field>)
#           + name = ""
#         }
#       ~ l3outs       = [                               (list value: its items, each with its marker)
#           - "uni/tn-sales/out-a",
#           + "uni/tn-sales/out-b",
#         ]
#         # (12 unchanged attributes hidden)
#     }
_BLOCK_START_RE = re.compile(r'^(?:[-+~<=/]+ )?(?:resource|data) "[^"]+" "[^"]+" \{$')
_ATTR_RE = re.compile(r"^(?P<mark>-/\+|\+/-|[-+~])?\s*(?P<name>[A-Za-z0-9_\-\"\[\]. ]+?)\s+=\s+(?P<value>.*)$")
# An object or list value that continues on the next lines: `name = {`, `name {` (a block),
# `name = [`, or a bare `{` (an object inside a list).
_OPEN_RE = re.compile(r"^(?P<mark>-/\+|\+/-|[-+~])?\s*(?P<name>[A-Za-z0-9_\-\"\.]*)\s*(?:=\s*)?(?P<bracket>[{\[])$")
_FORCES = "# forces replacement"
_KNOWN_AFTER = "(known after apply)"
_MAX_ATTRIBUTES = 80
_IDENTITY = {"id", "name"}


def _unquote(value: str | None) -> str | None:
    """`"kostas"` -> `kostas`; anything else (null, (known after apply), a list) as printed."""
    if value and len(value) >= 2 and value[0] == value[-1] == '"' and '"' not in value[1:-1]:
        return value[1:-1]
    return value


def _split_values(mark: str, value: str) -> tuple[str | None, str | None]:
    """(before, after) of one attribute line, by its marker."""
    if mark == "+":
        return None, _unquote(value)
    if mark == "-":
        return _unquote(value.removesuffix(" -> null")), None
    if " -> " in value:
        before, after = value.split(" -> ", 1)
        return _unquote(before), _unquote(after)
    return None, _unquote(value)


def parse_resource_attributes(body: list[str], action: str) -> tuple[list[dict], bool]:
    """The settings one resource's plan block shows, as [{"name", "before", "after"}].

    Only lines with a change marker are reported: unchanged context is not a change. For a
    create, a value Terraform cannot know yet "(known after apply)" or an empty string says
    nothing and is left out; for a delete only the identity (id, name) is kept, since every
    setting simply goes; for a replace, "(known after apply)" values are left out unless they
    force the replacement; for an update, a value that only becomes "(known after apply)" is
    re-read by the provider, not changed, so it is counted instead of listed.
    Returns (attributes, truncated, recomputed)."""
    out: list[dict] = []
    path: list[str] = []          # names of the open {...} objects around the current line
    marks: list[str] = []         # marker of each open object, inherited by unmarked fields
    lst: dict | None = None       # a [...] list value being collected
    for raw in body:
        s = raw.strip()
        if not s or _BLOCK_START_RE.match(s):
            continue
        if lst is not None:
            if s in ("]", "],"):
                out.append(lst)
                lst = None
            elif not s.startswith("#"):
                item = s.rstrip(",")
                lst["items"].append(item)
            continue
        if s.startswith("#"):
            continue
        if s in ("}", "},"):
            if path:
                path.pop()
                marks.pop()
            continue
        forces = s.endswith(_FORCES)
        if forces:
            s = s[: -len(_FORCES)].rstrip()
        if m := _OPEN_RE.match(s):
            mark = m.group("mark") or (marks[-1] if marks else "")
            name = m.group("name").strip() or "[]"
            full = ".".join(path + [name])
            if m.group("bracket") == "[":
                lst = {"name": full, "mark": mark, "items": [], "forces_replacement": forces}
            else:
                path.append(name)
                marks.append(mark)
            continue
        m = _ATTR_RE.match(s)
        if not m:
            continue
        mark = m.group("mark") or (marks[-1] if marks and marks[-1] in ("+", "-") else "")
        if not mark:
            continue  # unchanged context
        name = ".".join(path + [m.group("name").strip()])
        before, after = _split_values("~" if mark in ("-/+", "+/-") else mark, m.group("value"))
        out.append({"name": name, "before": before, "after": after, "forces_replacement": forces})

    result: list[dict] = []
    recomputed = 0
    for a in out:
        if "items" in a:  # a list: its items keep their own markers
            entry = {"name": a["name"], "before": None, "after": "[" + ", ".join(a["items"]) + "]",
                     "forces_replacement": a["forces_replacement"]}
            if action == "delete" and a["name"] not in _IDENTITY:
                continue
            result.append(entry)
            continue
        if action == "create" and a["after"] in (_KNOWN_AFTER, "", None):
            continue
        if action == "delete" and a["name"] not in _IDENTITY:
            continue
        if action in ("update", "replace") and a["after"] == _KNOWN_AFTER and not a["forces_replacement"]:
            # Seen live 2026-11-19: any in-place update of an aci_bridge_domain also prints ~28
            # computed values as `x = "v" -> (known after apply)`. The provider re-reads them;
            # nothing changes them. Counted, not listed.
            recomputed += 1
            continue
        result.append(a)
    for a in result:
        if not a["forces_replacement"]:
            a.pop("forces_replacement")
    return result[:_MAX_ATTRIBUTES], len(result) > _MAX_ATTRIBUTES, recomputed


def parse_plan_changes(lines: list[str]) -> dict:
    """Every resource a terraform_plan trace will create / update / delete /
    replace, with the settings each one gets or changes, and any drift
    Terraform noticed while refreshing.

    Terraform prints "changed outside of Terraform" notes BEFORE the action
    list; those are drift, not part of the plan. The parsed actions are
    counted the way Terraform counts them (a replace is one add plus one
    destroy) and compared with its own "Plan:" line, so a list this parser
    only partly understood is flagged rather than presented as complete.
    """
    changes: list[dict] = []
    drift: list[dict] = []
    bodies: list[list[str]] = []
    in_actions = False
    for line in lines:
        if line.strip() == _PLAN_ACTIONS_START:
            in_actions = True
            continue
        m = _RESOURCE_LINE_RE.match(line)
        if not m:
            if in_actions and bodies and not _TERRAFORM_PLAN_RE.search(line):
                bodies[-1].append(line)
            elif _TERRAFORM_PLAN_RE.search(line):
                in_actions = False
            continue
        address, verb = m.group("address"), m.group("verb")
        parts = _split_address(address)
        if verb in _DRIFT:
            drift.append({"address": address, "type": parts["type"], "key": parts["key"], "kind": _DRIFT[verb]})
        elif in_actions:
            changes.append({"address": address, **parts, "action": _ACTIONS[verb]})
            bodies.append([])
    for change, body in zip(changes, bodies):
        change["attributes"], truncated, recomputed = parse_resource_attributes(body, change["action"])
        if truncated:
            change["attributes_truncated"] = True
        if recomputed:
            change["recomputed_after_apply"] = recomputed

    summary = parse_terraform(lines).get("plan")
    actions = [c["action"] for c in changes]
    counted = {
        "add": actions.count("create") + actions.count("replace"),
        "change": actions.count("update"),
        "destroy": actions.count("delete") + actions.count("replace"),
    }
    return {"summary": summary, "counted": counted, "consistent": summary is not None and summary == counted,
            "changes": changes, "drift": drift}


# [ \t]*, not \s*: in MULTILINE mode \s also eats newlines, and a match would
# then start on the blank line above the comment.
_MARKER_RE = re.compile(r"^[ \t]*# (?:EVIDENCE:|NOT-SETTABLE\[NS-\d+\]:)", re.MULTILINE)
_NEXT_RESOURCE_RE = re.compile(r'^resource "(?P<type>[a-z0-9_]+)" "(?P<name>[^"]+)"', re.MULTILINE)
_NS_ID_RE = re.compile(r"NOT-SETTABLE\[(NS-\d+)\]")


def parse_resource_markers(main_tf: str) -> dict[str, dict]:
    """`# EVIDENCE:` notes and `# NOT-SETTABLE[NS-xx]:` ids per resource
    ("type.name"), each attached to the next resource block below it -- the
    same rule tests/unit/test_not_settable.py applies. Only resources that
    carry a marker are returned."""
    markers: dict[str, dict] = {}
    for m in _MARKER_RE.finditer(main_tf):
        nxt = _NEXT_RESOURCE_RE.search(main_tf, m.end())
        if nxt is None:
            continue
        entry = markers.setdefault(f"{nxt.group('type')}.{nxt.group('name')}", {"not_settable": [], "evidence": []})
        line_end = main_tf.find("\n", m.start())
        line = main_tf[m.start():line_end if line_end != -1 else len(main_tf)]
        if ns := _NS_ID_RE.search(line):
            if ns.group(1) not in entry["not_settable"]:
                entry["not_settable"].append(ns.group(1))
            continue
        # EVIDENCE: the note runs over the following comment lines.
        text, pos = [line.split("EVIDENCE:", 1)[1].strip()], line_end + 1
        while 0 < pos < len(main_tf):
            end = main_tf.find("\n", pos)
            nxt_line = main_tf[pos:end if end != -1 else len(main_tf)].strip()
            if not nxt_line.startswith("#") or _MARKER_RE.match(nxt_line) or "NOT-SETTABLE[" in nxt_line:
                break
            text.append(nxt_line.lstrip("#").strip())
            pos = end + 1 if end != -1 else len(main_tf)
        entry["evidence"].append(" ".join(t for t in text if t))
    return markers


class GitLabClient:
    def __init__(self, url: str, token: str, project_id: str) -> None:
        self._url = url
        self._token = token
        self._project_id = project_id
        self._gl: gitlab.Gitlab | None = None

    @property
    def _client(self) -> gitlab.Gitlab:
        if self._gl is None:
            self._gl = gitlab.Gitlab(self._url, private_token=self._token or None, keep_base_url=True)
        return self._gl

    def _project(self):
        try:
            return self._client.projects.get(self._project_id)
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"GitLab unreachable or auth failed: {exc}") from exc

    def latest_pipeline(self) -> dict | None:
        """Most recent pipeline on the default branch -- used by show_status
        to report the pipeline a create_tenant call most likely triggered.
        """
        try:
            project = self._client.projects.get(self._project_id)
            pipelines = project.pipelines.list(per_page=1, order_by="id", sort="desc", get_all=False)
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"GitLab unreachable or auth failed: {exc}") from exc
        if not pipelines:
            return None
        p = pipelines[0]
        return {
            "id": p.id,
            "status": p.status,
            "web_url": p.web_url,
            "ref": p.ref,
            "sha": p.sha,
            "source": getattr(p, "source", None),
        }

    # Since 2026-11-17 every run is a parent pipeline (root .gitlab-ci.yml) that
    # holds no job of its own: it starts one child pipeline per domain, through
    # trigger jobs named after the domain ("aci", "evpn"). The child holds the
    # jobs, the approval gate and the real status; the parent stays "running"
    # while its child waits at the gate, and GitLab's pipeline list leaves
    # children out. So a "run" below is the child, found through the parent's
    # trigger jobs, and each run says its `domain`. A pipeline from before the
    # split has no children: it is its own run, with domain None (it held both
    # domains' jobs).

    def _children(self, project, pipeline_id: int) -> list[dict]:
        """The child pipelines a parent started, newest first; [] for any other pipeline."""
        try:
            bridges = project.pipelines.get(pipeline_id, lazy=True).bridges.list(get_all=True)
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"could not list the child pipelines of pipeline {pipeline_id}: {exc}") from exc
        children = []
        for bridge in bridges:
            down = getattr(bridge, "downstream_pipeline", None)
            if down:
                children.append({"id": down["id"], "status": down["status"], "web_url": down.get("web_url"),
                                 "ref": down.get("ref"), "sha": down.get("sha"), "domain": bridge.name,
                                 "parent_id": pipeline_id})
        return sorted(children, key=lambda c: c["id"], reverse=True)

    def pipeline(self, pipeline_id: int, domain: str | None = None) -> dict | None:
        """One pipeline. With `domain`, a parent's id resolves to that domain's child pipeline
        (None when the parent started no such child); any other pipeline is returned as it is."""
        try:
            project = self._client.projects.get(self._project_id)
            p = project.pipelines.get(pipeline_id)
        except gitlab.exceptions.GitlabGetError:
            return None
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"GitLab unreachable or auth failed: {exc}") from exc
        if domain is not None:
            children = self._children(project, p.id)
            if children:
                return next((c for c in children if c["domain"] == domain), None)
        return {
            "id": p.id,
            "status": p.status,
            "web_url": p.web_url,
            "ref": p.ref,
            "sha": p.sha,
        }

    def _runs(self, limit: int):
        """Pipelines that ran jobs, newest first: each parent's children, or a pre-split pipeline itself.

        Skipped pipelines are left out: the generator's own `[skip ci]` commit is
        recorded as a pipeline with status `skipped` and no jobs.
        """
        project = self._project()
        try:
            pipelines = project.pipelines.list(per_page=limit, order_by="id", sort="desc", get_all=False)
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"GitLab pipeline listing failed: {exc}") from exc
        for p in pipelines:
            if p.status == "skipped":
                continue
            children = self._children(project, p.id)
            if children:
                yield from (c for c in children if c["status"] != "skipped")
            else:
                yield {"id": p.id, "status": p.status, "web_url": p.web_url, "ref": p.ref, "sha": p.sha,
                       "domain": None}

    @staticmethod
    def _of(domain: str | None, run: dict) -> bool:
        """A pre-split pipeline (domain None) held every domain's jobs, so it counts for each."""
        return domain is None or run.get("domain") in (domain, None)

    def latest_run_pipeline(self, domain: str | None = None) -> dict | None:
        """Most recent run (of `domain`, when given). See _runs."""
        return next((r for r in self._runs(20) if self._of(domain, r)), None)

    def recent_run_pipelines(self, limit: int = 20, domain: str | None = None) -> list[dict]:
        """Runs among the newest `limit` pipelines (of `domain`, when given), newest first."""
        return [r for r in self._runs(limit) if self._of(domain, r)]

    def pipeline_jobs(self, pipeline_id: int) -> list[dict]:
        """A pipeline's jobs; for a parent, its children's jobs (job names differ per domain)."""
        project = self._project()
        ids = [pipeline_id] + [c["id"] for c in self._children(project, pipeline_id)]
        out = []
        for pid in ids:
            try:
                jobs = project.pipelines.get(pid, lazy=True).jobs.list(get_all=True)
            except Exception as exc:  # noqa: BLE001
                raise GitLabError(f"could not list jobs of pipeline {pid}: {exc}") from exc
            out += [{"id": j.id, "name": j.name, "stage": j.stage, "status": j.status, "web_url": j.web_url}
                    for j in jobs]
        return sorted(out, key=lambda j: j["id"])

    def job_trace(self, job_id: int) -> str:
        project = self._project()
        try:
            raw = project.jobs.get(job_id, lazy=True).trace()
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"could not read the log of job {job_id}: {exc}") from exc
        return (raw or b"").decode("utf-8", errors="replace")

    def job_artifact_file(self, job_id: int, path: str) -> str | None:
        """One file from a job's artifacts; None when the job kept no such file."""
        project = self._project()
        try:
            raw = project.jobs.get(job_id, lazy=True).artifact(path)
        except gitlab.exceptions.GitlabGetError:
            return None
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"could not read artifact {path} of job {job_id}: {exc}") from exc
        return (raw or b"").decode("utf-8", errors="replace")

    def repository_file(self, path: str, ref: str) -> str | None:
        project = self._project()
        try:
            raw = project.files.raw(file_path=path, ref=ref)
        except gitlab.exceptions.GitlabGetError:
            return None
        except Exception as exc:  # noqa: BLE001
            raise GitLabError(f"could not read {path} at {ref}: {exc}") from exc
        return (raw or b"").decode("utf-8", errors="replace")

    def trigger_pipeline(self, trigger_url: str, ref: str, variables: dict[str, str]) -> dict:
        """Start a pipeline through a pipeline-trigger URL (the one Nautobot's webhook uses).

        This client's own token is read-only and cannot start anything. The trigger URL carries its
        own token in the query string, so the URL never appears in an error or a result. Only this
        project's trigger endpoint on this GitLab is accepted: a webhook pointed elsewhere is refused
        rather than followed.
        """
        got, own = urlsplit(trigger_url), urlsplit(self._url)
        expected = f"{own.path.rstrip('/')}/api/v4/projects/{self._project_id}/trigger/pipeline"
        if (got.scheme, got.netloc, got.path.rstrip("/")) != (own.scheme, own.netloc, expected) \
                or not parse_qs(got.query).get("token"):
            raise GitLabError("the pipeline trigger is not this project's trigger endpoint with a token; "
                              "refusing to use it")
        try:
            resp = requests.post(trigger_url, json={"ref": ref, "variables": variables}, timeout=30)
        except Exception as exc:  # noqa: BLE001 - the message may hold the URL, so only its type is kept
            raise GitLabError(f"GitLab pipeline trigger failed: {type(exc).__name__}") from None
        if resp.status_code not in (200, 201):
            raise GitLabError(f"GitLab refused the pipeline trigger: HTTP {resp.status_code}")
        p = resp.json()
        return {"id": p.get("id"), "status": p.get("status"), "ref": p.get("ref"),
                "web_url": p.get("web_url"), "sha": p.get("sha")}
