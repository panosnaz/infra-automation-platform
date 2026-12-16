"""ACI and EVPN run as separate child pipelines, started by the root .gitlab-ci.yml.

Until 2026-11-17 both domains' jobs ran in one pipeline on every event, so an EVPN
failure turned an ACI-only change red (pipeline 152: evpn_validate_nac failed, every ACI
job succeeded). The root file is now a router. These tests evaluate its rules the way
GitLab does, for every kind of event, so the routing table in its header stays true.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


ROUTER = _load(ROOT / ".gitlab-ci.yml")
DOMAINS = {"aci": "pipelines/aci.gitlab-ci.yml", "evpn": "pipelines/evpn.gitlab-ci.yml"}


# --- a small evaluator for the rule forms these files use ------------------------------

_TERM = re.compile(r'^\$(\w+)(?:\s*(==|!=)\s*"([^"]*)"|\s*=~\s*/(.*)/)?$')


def _term(term: str, env: dict) -> bool:
    m = _TERM.match(term.strip())
    assert m, f"rule term this evaluator does not know: {term!r}"
    name, op, literal, regex = m.groups()
    value = env.get(name)
    if op == "==":
        return value == literal
    if op == "!=":
        return value != literal
    if regex is not None:
        return value is not None and re.search(regex, value) is not None
    return bool(value)  # `$VAR`: set and not empty


_REGEX_LITERAL = re.compile(r"=~\s*/(.*?)/(?=\s*(?:&&|\|\||$))")


def _if(expression: str, env: dict) -> bool:
    regexes: list[str] = []

    def _park(m: re.Match) -> str:
        regexes.append(m.group(1))
        return f"=~ /@{len(regexes) - 1}@/"

    parked = _REGEX_LITERAL.sub(_park, expression)
    assert "(" not in parked, "grouping with parentheses is not used in these rules"

    def _term_of(t: str) -> bool:
        return _term(re.sub(r"/@(\d+)@/", lambda m: f"/{regexes[int(m.group(1))]}/", t), env)

    return any(all(_term_of(t) for t in part.split("&&")) for part in parked.split("||"))


def _glob(pattern: str) -> re.Pattern:
    """GitLab rules:changes (File.fnmatch with FNM_PATHNAME): `**/` spans directories, `*` does not."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def _changes(patterns: list[str], changed: list[str], env: dict) -> bool:
    if env.get("CI_PIPELINE_SOURCE") != "push":
        return True  # GitLab: rules:changes is always true outside push and merge-request pipelines
    return any(_glob(p).match(f) for p in patterns for f in changed)


def _rules_add(rules: list[dict], env: dict, changed: list[str]) -> bool:
    """Is the job added? The first rule whose `if` and `changes` both hold decides."""
    for rule in rules:
        if "if" in rule and not _if(rule["if"], env):
            continue
        if "changes" in rule and not _changes(rule["changes"], changed, env):
            continue
        return rule.get("when", "on_success") != "never"
    return False


def _routed(env: dict, changed: list[str] = ()) -> set[str]:
    if not _rules_add(ROUTER["workflow"]["rules"], env, list(changed)):
        return set()
    return {name for name in DOMAINS if _rules_add(ROUTER[name]["rules"], env, list(changed))}


WEBHOOK = {"CI_PIPELINE_SOURCE": "trigger", "TRIGGER_SOURCE": "nautobot_webhook", "CHANGED_FIELDS": "aci_l3outs "}


@pytest.mark.parametrize("env, changed, expected", [
    # Nautobot's webhook: by the tenant's name
    ({**WEBHOOK, "ENTITY_NAME": "ACI:sales"}, [], {"aci"}),
    ({**WEBHOOK, "ENTITY_NAME": "sales"}, [], {"aci"}),  # forward-intent tenant without the prefix
    ({**WEBHOOK, "ENTITY_NAME": "EVPN:dc1"}, [], {"evpn"}),
    ({**WEBHOOK, "ENTITY_NAME": "EVPN:dc1", "CHANGED_FIELDS": "validation_status last_pipeline_id "}, [], set()),
    ({**WEBHOOK, "ENTITY_NAME": "ACI:sales", "CHANGED_FIELDS": "last_validated_at "}, [], set()),
    # the MCP start_pipeline tool, the schedule, "Run pipeline" by hand
    ({"CI_PIPELINE_SOURCE": "trigger", "TRIGGER_SOURCE": "mcp_start_pipeline"}, [], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "schedule"}, [], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "schedule", "DOMAIN": "all"}, [], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "web"}, [], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "web", "DOMAIN": "aci"}, [], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "web", "DOMAIN": "evpn"}, [], {"evpn"}),
    ({"CI_PIPELINE_SOURCE": "web", "DOMAIN": "all"}, [], {"aci", "evpn"}),
    ({"CI_PIPELINE_SOURCE": "web", "DOMAIN": "acii"}, [], set()),  # a typo runs nothing rather than guess
    ({"CI_PIPELINE_SOURCE": "trigger", "TRIGGER_SOURCE": "nautobot_webhook", "ENTITY_NAME": "ACI:sales",
      "DOMAIN": "evpn"}, [], {"evpn"}),
    # a push: ACI by the paths it changed; never EVPN while EVPN is dormant (ADR-021 section 24)
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/terraform/aci/main.tf"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/ansible/aci/executor/drift.py"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/terraform/evpn/main.tf"], set()),
    ({"CI_PIPELINE_SOURCE": "push"}, ["pipelines/scripts/cml-jump-relay.sh"], set()),
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/python/generate_evpn.py"], set()),
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/workflows/scripts/validate_nac.py"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, ["pipelines/includes/common.gitlab-ci.yml"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, [".gitlab-ci.yml"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, ["platform/terraform/aci/main.tf", "pipelines/evpn.gitlab-ci.yml"], {"aci"}),
    ({"CI_PIPELINE_SOURCE": "push"}, ["knowledge/adr/ADR-021-VXLAN-EVPN-Domain-Expansion.md"], set()),
    ({"CI_PIPELINE_SOURCE": "push"}, ["mcp-server/src/mcp_server/clients/gitlab.py", "CLAUDE.md"], set()),
    # asked for: EVPN runs
    ({"CI_PIPELINE_SOURCE": "push", "DOMAIN": "evpn"}, ["platform/terraform/aci/main.tf"], {"evpn"}),
    ({"CI_PIPELINE_SOURCE": "push", "DOMAIN": "all"}, ["platform/terraform/evpn/main.tf"], {"aci", "evpn"}),
])
def test_each_event_starts_the_domains_it_concerns(env, changed, expected):
    assert _routed(env, changed) == expected


def _tracked(directory: str) -> list[str]:
    return [p.relative_to(ROOT).as_posix() for p in (ROOT / directory).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts]


_DOMAIN_DIRS = {
    "aci": ["platform/terraform/aci", "platform/ansible/aci", "platform/netascode/aci", "tests/pyats/aci",
            "docker/platform-api/policy/cisco_aci"],
    "evpn": ["platform/terraform/evpn", "platform/ansible/evpn", "platform/netascode/evpn", "tests/pyats/evpn",
             "docker/platform-api/policy/vxlan_evpn", "pipelines/scripts"],
}


def _matches(patterns: list[str], f: str) -> bool:
    return any(_glob(p).match(f) for p in patterns)


def test_a_push_to_acis_files_starts_only_aci():
    files = [f for d in _DOMAIN_DIRS["aci"] for f in _tracked(d)]
    assert files
    for f in files:
        assert _routed({"CI_PIPELINE_SOURCE": "push"}, [f]) == {"aci"}, f


def test_no_push_starts_evpn_while_it_is_dormant():
    """Decided 2026-11-17: EVPN runs only when asked for (an EVPN: tenant, or DOMAIN=evpn|all)."""
    assert not any("changes" in rule for rule in ROUTER["evpn"]["rules"])
    files = [f for d in _DOMAIN_DIRS["evpn"] for f in _tracked(d)] + [DOMAINS["evpn"], ".gitlab-ci.yml"]
    for f in files:
        assert "evpn" not in _routed({"CI_PIPELINE_SOURCE": "push"}, [f]), f


@pytest.mark.parametrize("domain", list(DOMAINS))
def test_each_domains_path_list_covers_its_own_files_and_not_the_others(domain):
    """The lists that decide push runs. EVPN's is unused while it is dormant and kept accurate for its revival."""
    own, other = ROUTER[f".{domain}_paths"], ROUTER[f".{'evpn' if domain == 'aci' else 'aci'}_paths"]
    for f in [f for d in _DOMAIN_DIRS[domain] for f in _tracked(d)] + [DOMAINS[domain]]:
        assert _matches(own, f), (domain, f)
        assert not _matches(other, f), (domain, f)
    text = (ROOT / DOMAINS[domain]).read_text(encoding="utf-8")
    for script in set(re.findall(r"((?:pipelines/scripts|platform/workflows/scripts)/[\w.-]+)", text)):
        assert _matches(own, script), (domain, script)


@pytest.mark.parametrize("name", list(DOMAINS))
def test_each_domain_is_its_own_child_pipeline(name):
    job = ROUTER[name]
    assert job["trigger"]["include"] == DOMAINS[name]
    assert (ROOT / DOMAINS[name]).is_file()
    # the parent shows the child's result, not just "started"
    assert job["trigger"]["strategy"] == "depend"
    # TRIGGER_SOURCE, ENTITY_NAME, CHANGED_FIELDS, ACI_BGP_PASSWORD_ROTATE ... reach the child
    assert job["trigger"]["forward"] == {"pipeline_variables": True}
    # a child's own source is "parent_pipeline"; the scheduled dry run needs the real one
    assert job["variables"] == {"UPSTREAM_PIPELINE_SOURCE": "$CI_PIPELINE_SOURCE"}


def test_the_router_runs_nothing_itself():
    jobs = {k for k, v in ROUTER.items() if isinstance(v, dict) and not k.startswith(".")
            and k not in ("workflow", "variables", "default")}
    assert jobs == set(DOMAINS)
    assert "include" not in ROUTER, "a domain file included here would run its jobs in the parent again"


def _child_jobs(path: str, env: dict) -> set[str]:
    doc = _load(ROOT / path)
    common = _load(ROOT / "pipelines" / "includes" / "common.gitlab-ci.yml")
    jobs = {k: v for k, v in doc.items() if isinstance(v, dict) and not k.startswith(".")
            and k not in ("variables", "include", "workflow", "default")}

    def _rules(job: dict) -> list[dict]:
        rules = job["rules"]
        if rules and all(isinstance(r, str) for r in rules):  # !reference [.template, rules]
            template, key = rules
            rules = (doc.get(template) or common[template])[key]
        return rules

    return {name for name, job in jobs.items() if "rules" not in job or _rules_add(_rules(job), env, [])}


def test_a_scheduled_aci_child_plans_and_checks_but_cannot_apply():
    env = {"CI_PIPELINE_SOURCE": "parent_pipeline", "UPSTREAM_PIPELINE_SOURCE": "schedule"}
    jobs = _child_jobs(DOMAINS["aci"], env)
    assert "scheduled_drift_check" in jobs
    assert {"terraform_plan", "ansible_owner_plan"} <= jobs
    assert not jobs & {"terraform_apply", "ansible_owner_apply", "write_results"}


def test_an_ordinary_aci_child_has_its_gate_and_no_drift_check():
    env = {"CI_PIPELINE_SOURCE": "parent_pipeline", "UPSTREAM_PIPELINE_SOURCE": "trigger"}
    jobs = _child_jobs(DOMAINS["aci"], env)
    assert {"terraform_apply", "pyats_verify", "write_results"} <= jobs
    assert "scheduled_drift_check" not in jobs


def test_an_evpn_child_has_its_own_gate_and_result_write():
    env = {"CI_PIPELINE_SOURCE": "parent_pipeline", "UPSTREAM_PIPELINE_SOURCE": "push"}
    jobs = _child_jobs(DOMAINS["evpn"], env)
    assert {"evpn_validate_nac", "evpn_terraform_apply", "evpn_write_results"} <= jobs
    assert not any(j in jobs for j in ("terraform_apply", "pyats_verify", "write_results"))


def test_each_domain_passes_its_own_name_to_validation_and_result_writing():
    common = _load(ROOT / "pipelines" / "includes" / "common.gitlab-ci.yml")
    assert '"${POLICY_DOMAIN}"' in common[".validate_nac"]["script"][0]
    assert '"${POLICY_DOMAIN}"' in common[".write_results"]["script"][0]
    aci, evpn = (_load(ROOT / p) for p in DOMAINS.values())
    assert aci["validate_nac"]["variables"]["POLICY_DOMAIN"] == "cisco_aci"
    assert aci["write_results"]["variables"]["POLICY_DOMAIN"] == "cisco_aci"
    assert evpn["evpn_validate_nac"]["variables"]["POLICY_DOMAIN"] == "vxlan_evpn"
    assert evpn["evpn_write_results"]["variables"]["POLICY_DOMAIN"] == "vxlan_evpn"


def test_generation_runs_one_at_a_time_per_domain():
    """The lab runner runs three jobs at once since 2026-12-16. commit_generated_yaml.sh
    fetches, rebases and pushes without a retry, so two generate jobs overlapping would
    reject one push. Its own group, so it never waits behind a held terraform approval."""
    common = _load(ROOT / "pipelines/includes/common.gitlab-ci.yml")
    group = common[".generate_nac"].get("resource_group")
    assert group == "generate-${POLICY_DOMAIN}"
    assert group != common[".terraform_apply"]["resource_group"]
