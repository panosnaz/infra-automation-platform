"""A pipeline's own result write must not start another pipeline.

Found live 2026-11-14: write_results stores the run's result on the Tenant record, any Tenant
update fires Nautobot's webhook, so every finished pipeline started one more (146, 149), each
leaving a stale approval gate. The webhook now says which fields changed (CHANGED_FIELDS), and the
pipeline's workflow rule skips a webhook run in which only the result fields changed.
"""
import ast
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "platform" / "workflows" / "nautobot" / "pipeline-webhook-body.json.j2"
RESULT_FIELDS = {"last_pipeline_id", "last_pipeline_url", "last_validated_at", "validation_status"}


def _rule():
    doc = yaml.safe_load((ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    rules = doc["workflow"]["rules"]
    assert rules[-1] == {"when": "always"}, "every other pipeline source must run exactly as before"
    (skip,) = rules[:-1]
    assert skip["when"] == "never"
    return skip["if"]


def _skips(changed_fields, source="nautobot_webhook"):
    """Evaluate the one skip rule the way GitLab does: `A == "x" && B =~ /re/`."""
    m = re.fullmatch(r'\$TRIGGER_SOURCE == "nautobot_webhook" && \$CHANGED_FIELDS =~ /(.+)/', _rule())
    assert m, _rule()
    return source == "nautobot_webhook" and re.search(m.group(1), changed_fields) is not None


def test_the_skip_rule_names_exactly_the_fields_write_results_writes():
    tree = ast.parse((ROOT / "platform" / "workflows" / "scripts" / "write_results.py").read_text(encoding="utf-8"))
    written = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "custom_fields" for t in node.targets) \
                and isinstance(node.value, ast.Dict):
            written |= {k.value for k in node.value.keys}
    assert written == RESULT_FIELDS, "write_results.py writes other fields than this test knows"
    named = set(re.findall(r"[a-z_]{5,}", _rule().split("=~", 1)[1]))
    assert named == RESULT_FIELDS, "the workflow rule and write_results.py must name the same fields"


@pytest.mark.parametrize("changed", ["last_pipeline_id last_pipeline_url last_validated_at validation_status ",
                                     "last_validated_at ", "validation_status last_pipeline_id "])
def test_a_result_only_update_starts_no_pipeline(changed):
    assert _skips(changed)


@pytest.mark.parametrize("changed", [
    "aci_contracts ",                                   # real intent
    "last_intent_change ",                              # the MCP server's mark after a VRF/subnet/EPG write
    "last_intent_change last_validated_at ",
    "last_validated_at aci_contracts ",                 # intent together with a result
    "aci_l3outs last_pipeline_id validation_status ",
    "description ",
    "",                                                 # nothing reported: run, do not guess
    "unknown",                                          # no before/after state (a create): run
    "validation_status_extra ",                         # a longer name is not a result field
    "my_last_pipeline_id ",
])
def test_anything_else_still_starts_the_pipeline(changed):
    assert not _skips(changed)


def test_only_a_nautobot_webhook_run_can_be_skipped():
    for source in ("mcp_start_pipeline", "", "push"):
        assert not _skips("last_validated_at ", source=source)


# ---- the webhook body template (kept in the repo; installed in Nautobot by hand, see the runbook) ----


def _render(snapshots, event="updated"):
    jinja2 = pytest.importorskip("jinja2")
    text = jinja2.Environment().from_string(TEMPLATE.read_text(encoding="utf-8")).render(
        event=event, data={"id": "b949", "name": "sales"}, snapshots=snapshots, username="admin")
    return json.loads(text)


def _snap(pre_cf, post_cf, pre=None, post=None):
    return {"prechange": {"name": "sales", "description": "", "last_updated": "t1", "custom_fields": pre_cf, **(pre or {})},
            "postchange": {"name": "sales", "description": "", "last_updated": "t2", "custom_fields": post_cf, **(post or {})},
            "differences": {}}


def test_the_template_is_still_readable_as_json_before_rendering():
    # NautobotClient.pipeline_trigger reads "ref" from the raw template.
    assert json.loads(TEMPLATE.read_text(encoding="utf-8"))["ref"]


def test_the_template_lists_the_custom_fields_that_changed():
    body = _render(_snap({"aci_contracts": {"a": 1}, "validation_status": "stable", "last_pipeline_id": 1},
                         {"aci_contracts": {"a": 2}, "validation_status": "stable", "last_pipeline_id": 2}))
    v = body["variables"]
    assert v["TRIGGER_SOURCE"] == "nautobot_webhook" and v["ENTITY_NAME"] == "sales" and v["EVENT_TYPE"] == "updated"
    assert v["CHANGED_FIELDS"].split() == ["aci_contracts", "last_pipeline_id"]
    assert not _skips(v["CHANGED_FIELDS"])


def test_a_result_write_renders_to_something_the_rule_skips():
    pre = {"aci_contracts": {"a": 1}, "last_pipeline_id": 1, "last_pipeline_url": "u1", "last_validated_at": "t1",
           "validation_status": "unknown"}
    post = {**pre, "last_pipeline_id": 2, "last_pipeline_url": "u2", "last_validated_at": "t2", "validation_status": "stable"}
    changed = _render(_snap(pre, post))["variables"]["CHANGED_FIELDS"]
    assert set(changed.split()) == RESULT_FIELDS and _skips(changed)


def test_a_changed_field_outside_custom_fields_a_removed_one_and_a_create_all_run():
    assert _render(_snap({}, {}, post={"description": "new"}))["variables"]["CHANGED_FIELDS"].split() == ["description"]
    assert _render(_snap({"aci_l3outs": {}}, {}))["variables"]["CHANGED_FIELDS"].split() == ["aci_l3outs"]
    for snapshots in (None, {"prechange": None, "postchange": {"custom_fields": {}}, "differences": {}}):
        changed = _render(snapshots, event="created")["variables"]["CHANGED_FIELDS"]
        assert changed == "unknown" and not _skips(changed)


def test_every_result_field_is_declared_in_the_nautobot_bootstrap():
    # A write to an undeclared custom field is discarded with HTTP 200 (CLAUDE.md, Definition of Done 2).
    import sys
    sys.path.insert(0, str(ROOT / "platform" / "workflows" / "scripts"))
    import bootstrap_nautobot
    declared = {f["key"] for f in bootstrap_nautobot.CUSTOM_FIELDS if "tenancy.tenant" in f["content_types"]}
    assert RESULT_FIELDS <= declared, RESULT_FIELDS - declared


def test_computed_counters_and_other_serializer_noise_are_not_changes():
    # Found live 2026-11-14 (pipeline 160): the two snapshots are serialized on different paths, so
    # vrf_count, device_count and similar differed although nobody changed them, and a pure result
    # write was no longer "result fields only".
    pre = {"last_pipeline_id": 1, "validation_status": "unknown", "aci_contracts": {"a": 1}}
    post = {"last_pipeline_id": 2, "validation_status": "stable", "aci_contracts": {"a": 1}}
    snap = _snap(pre, post, pre={"url": "http://a/1"},
                 post={"vrf_count": 3, "device_count": 0, "prefix_count": 7, "url": "http://b/1", "display": "sales"})
    changed = _render(snap)["variables"]["CHANGED_FIELDS"]
    assert set(changed.split()) == {"last_pipeline_id", "validation_status"} and _skips(changed)


def test_the_tenants_own_plain_fields_still_count_as_changes():
    for field in ("name", "description", "comments"):
        changed = _render(_snap({}, {}, pre={field: "a"}, post={field: "b"}))["variables"]["CHANGED_FIELDS"]
        assert changed.split() == [field] and not _skips(changed)
