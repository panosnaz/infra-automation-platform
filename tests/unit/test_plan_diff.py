"""plan_diff.py: the Ansible half of a plan, setting by setting (2026-11-19).

Fixture lines follow the raw dry-run format test_drift.py pins (one JSON result per object).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform" / "ansible" / "aci" / "executor"))
import plan_diff  # noqa: E402

EPG = "uni/tn-sales/ap-Web_AP/epg-Web_EPG"
EPG_ITEM = {"tenant": "sales", "ap": "Web_AP", "epg": "Web_EPG", "bd": "Presales_BD", "description": "web tier"}


def _line(status, result, label="x"):
    return f"{status}: [localhost] => (item={label}) => {json.dumps(result)}"


def _changed(previous, sent, item=EPG_ITEM):
    return _line("changed", {"changed": True, "item": item, "previous": previous, "sent": sent})


def test_an_existing_object_shows_each_changed_setting_before_and_after():
    line = _changed([{"fvAEPg": {"attributes": {"dn": EPG, "descr": "old", "prefGrMemb": "exclude"}}}],
                    {"fvAEPg": {"attributes": {"descr": "web tier", "prefGrMemb": "exclude",
                                               "annotation": "orchestrator:ansible"}}})
    (d,) = plan_diff.details_from_check([line])
    assert (d["action"], d["class"], d["dn"]) == ("update", "fvAEPg", EPG)
    assert d["settings"] == [{"name": "descr", "before": "old", "after": "web tier"}], \
        "an unchanged setting and the owner label are not changes"


def test_a_new_object_shows_the_settings_it_gets_and_its_item():
    line = _changed([], {"fvSubnet": {"attributes": {"ip": "10.0.1.254/24", "scope": "shared"}}},
                    item={"tenant": "sales", "bd": "Presales_BD", "ip": "10.0.1.254/24"})
    (d,) = plan_diff.details_from_check([line])
    assert d["action"] == "create" and d["dn"] == ""
    assert d["item"] == "tenant=sales, bd=Presales_BD, ip=10.0.1.254/24"
    assert d["settings"] == [{"name": "ip", "before": None, "after": "10.0.1.254/24"},
                             {"name": "scope", "before": None, "after": "shared"}]


def test_a_label_only_write_is_not_listed():
    line = _changed([{"fvAEPg": {"attributes": {"dn": EPG}}}],
                    {"fvAEPg": {"attributes": {"annotation": "orchestrator:ansible"}}})
    assert plan_diff.details_from_check([line]) == []


def test_a_secret_never_leaves_the_job():
    line = _changed([{"bgpPeerP": {"attributes": {"dn": "uni/x/peerP-[1.1.1.1]", "pwd": "old-secret"}}}],
                    {"bgpPeerP": {"attributes": {"pwd": "new-secret", "password": "also-secret", "ttl": "2"}}},
                    item={"peer": "1.1.1.1", "password": "item-secret", "password_ref": "core"})
    (d,) = plan_diff.details_from_check([line])
    text = json.dumps(d)
    assert "secret" not in text.replace("(hidden)", "")
    assert {"name": "pwd", "before": "(hidden)", "after": "(hidden)"} in d["settings"]
    assert "password" not in [s["name"] for s in d["settings"]], "the APIC's password attribute is never read"


def test_children_written_with_settings_are_listed_with_them():
    line = _changed([{"vzBrCP": {"attributes": {"dn": "uni/tn-sales/brc-Web_Ct"}}}],
                    {"vzBrCP": {"attributes": {}, "children": [
                        {"vzSubj": {"attributes": {"name": "web", "revFltPorts": "yes"}}},
                        {"vzRsSubjFiltAtt": {"attributes": {"annotation": "orchestrator:ansible"}}}]}})
    (d,) = plan_diff.details_from_check([line])
    assert d["children"] == [{"class": "vzSubj", "settings": {"name": "web", "revFltPorts": "yes"}}]


def test_unchanged_results_and_other_lines_are_ignored():
    ok = _line("ok", {"changed": False, "item": EPG_ITEM, "previous": [{"fvAEPg": {"attributes": {"dn": EPG}}}],
                      "sent": {}})
    assert plan_diff.details_from_check([ok, "TASK [EPGs] ****", "PLAY RECAP ****", "x => {not json"]) == []


def test_main_writes_the_json_file(tmp_path):
    raw = tmp_path / "raw.txt"
    raw.write_text(_changed([], {"fvAEPg": {"attributes": {"name": "Web_EPG"}}}) + "\n", encoding="utf-8")
    out = tmp_path / "ansible-diff.json"
    assert plan_diff.main(["plan_diff.py", str(raw), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["objects"][0]["settings"] == [
        {"name": "name", "before": None, "after": "Web_EPG"}]


def test_a_missing_input_is_an_error_not_an_empty_plan(tmp_path):
    assert plan_diff.main(["plan_diff.py", str(tmp_path / "absent.txt"), str(tmp_path / "out.json")]) == 1
    assert not (tmp_path / "out.json").exists()
