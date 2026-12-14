"""Unit tests for the pre-apply APIC configuration backup -- no live APIC.

The live behaviour (APIC 6.2 refusing every export without an AES
passphrase, a snapshot completing, retention deleting the oldest, a merge
restore bringing back a deleted tenant) is proven against the lab APIC; see
ADR-020. These tests pin the decisions the script makes: fail closed, never
overwrite an encryption key, keep the newest N, refuse an unconfirmed
restore.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platform" / "workflows" / "scripts"))

import apic_backup  # noqa: E402
from apic_backup import ApicError  # noqa: E402

CONFIGURED = {"keyConfigured": "yes", "strongEncryptionEnabled": "yes"}


class FakeApic:
    """Just enough of apic_backup.Apic: attrs / post / class_under, recording posts."""

    def __init__(self, crypt=None, jobs=None, snapshots=None, time="2026-10-17T10:00:00.000+00:00"):
        self.crypt = dict(crypt or {})
        self.jobs = list(jobs or [])
        self.snapshots = list(snapshots or [])
        self.time = time
        self.posts: list[tuple[str, str, dict]] = []

    def attrs(self, dn, cls):
        if cls == "pkiExportEncryptionKey":
            return self.crypt
        if cls == "topInfo":
            return {"currentTime": self.time}
        return {}

    def get(self, path):
        return []

    def post(self, dn, cls, attributes):
        self.posts.append((dn, cls, attributes))
        if cls == "pkiExportEncryptionKey":
            self.crypt = {"keyConfigured": "yes", "strongEncryptionEnabled": attributes.get("strongEncryptionEnabled")}

    def class_under(self, cls, fragment):
        return self.jobs if cls == "configJob" else self.snapshots


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(apic_backup.time, "sleep", lambda s: None)


# --- encryption -------------------------------------------------------------------------

@pytest.mark.parametrize("crypt,usable", [
    ({}, False),
    ({"keyConfigured": "no", "strongEncryptionEnabled": "no"}, False),
    ({"keyConfigured": "yes", "strongEncryptionEnabled": "no"}, False),
    (CONFIGURED, True),
])
def test_encryption_state(crypt, usable):
    assert apic_backup.encryption_state(crypt)[0] is usable


def test_enable_encryption_never_overwrites_an_existing_key():
    """The APIC cannot say whether its key matches Vault's, and replacing it
    would orphan the secure fields of every earlier backup."""
    apic = FakeApic(crypt=CONFIGURED)
    assert "not touched" in apic_backup.enable_encryption(apic, "x" * 32)
    assert apic.posts == []


def test_enable_encryption_sets_the_key_when_none_exists():
    apic = FakeApic(crypt={"keyConfigured": "no"})
    assert apic_backup.enable_encryption(apic, "p" * 32) == "configured and enabled"
    assert apic.posts == [("uni/exportcryptkey", "pkiExportEncryptionKey",
                           {"passphrase": "p" * 32, "strongEncryptionEnabled": "yes"})]


@pytest.mark.parametrize("length", [15, 33])
def test_passphrase_length_is_the_apics(length):
    with pytest.raises(ApicError, match="16-32 characters"):
        apic_backup.enable_encryption(FakeApic(), "p" * length)


# --- backup --------------------------------------------------------------------------------

def test_backup_fails_closed_without_encryption():
    """APIC 6.2 refuses every export without the AES key -- say so before
    trying, so the apply does not run with no backup."""
    apic = FakeApic(crypt={"keyConfigured": "no"})
    with pytest.raises(ApicError, match="cannot back up: no AES encryption passphrase"):
        apic_backup.create_backup(apic, "pipeline 1", keep=20)
    assert apic.posts == []


def _job(state, file_name="f-new.tar.gz", at="2026-10-17T10:00:05.000+00:00"):
    return {"operSt": state, "fileName": file_name, "executeTime": at, "details": state}


def test_backup_records_the_snapshot_its_job_produced():
    snaps = [{"dn": "snap-new", "fileName": "f-new.tar.gz", "createTime": "2026-10-17T10:00:06"}]
    apic = FakeApic(crypt=CONFIGURED, jobs=[_job("success", "f-old.tar.gz", "2026-10-16T09:00:00"), _job("success")],
                    snapshots=snaps)
    record = apic_backup.create_backup(apic, "pipeline 7 abc123", keep=20)
    assert record["file_name"] == "f-new.tar.gz" and record["snapshot_dn"] == "snap-new"
    assert record["secure_fields_included"] is True and record["retired"] == []
    dn, cls, attrs = apic.posts[0]
    assert (dn, cls) == (apic_backup.POLICY_DN, "configExportP")
    assert attrs["snapshot"] == "true" and attrs["includeSecureFields"] == "yes" and attrs["adminSt"] == "triggered"


def test_a_failed_job_fails_the_backup():
    apic = FakeApic(crypt=CONFIGURED, jobs=[_job("failed")])
    with pytest.raises(ApicError, match="backup job ended 'failed'"):
        apic_backup.create_backup(apic, "x", keep=20)


@pytest.mark.parametrize("state", ["fail-no-data", "fail-partial", "failed"])
def test_a_job_the_apic_failed_stops_the_wait_at_once_with_its_reason(monkeypatch, state):
    """2026-12-08, pipeline 401: the APIC ended the export 'fail-no-data' ("No configuration was
    exported") within a second, but only 'fail'/'failed' counted as done, so the script polled for
    the full 600 s until the APIC session expired and logged "Token timeout" instead of the reason."""
    monkeypatch.setattr(apic_backup, "JOB_TIMEOUT", 0.3)  # without the fix the wait runs to this
    job = {**_job(state), "details": "No configuration was exported"}
    apic = FakeApic(crypt=CONFIGURED, jobs=[job])
    polls = []
    real = apic.class_under
    apic.class_under = lambda cls, frag: (polls.append(cls), real(cls, frag))[1]
    with pytest.raises(ApicError, match=f"backup job ended '{state}': No configuration was exported"):
        apic_backup.create_backup(apic, "x", keep=20)
    assert polls.count("configJob") == 1


def _clock(monkeypatch, step=10.0):
    """A monotonic clock that advances `step` seconds per call, so time-based waits run instantly."""
    now = [0.0]

    def tick():
        now[0] += step
        return now[0]
    monkeypatch.setattr(apic_backup.time, "monotonic", tick)


def test_a_job_stuck_on_one_step_stops_the_wait_with_the_step_it_is_stuck_on(monkeypatch):
    """2026-12-14, pipeline 556: the export sat at step 1 of 39, 'Fetching configuration', while the
    APIC's configuration database was failing (its own daily backups had ended fail-no-data since
    01:00). 'running' is not a final state, so the script polled until the APIC session expired at
    600 s and logged "Token timeout" instead of where the job was stuck."""
    _clock(monkeypatch)
    stuck = {**_job("running"), "details": "", "lastStepIndex": "1", "totalStepCount": "39",
             "lastStepDescr": "Fetching configuration", "lastStepTime": "2026-12-14T10:59:49.591+00:00"}
    apic = FakeApic(crypt=CONFIGURED, jobs=[stuck])
    polls = []
    real = apic.class_under
    apic.class_under = lambda cls, frag: (polls.append(cls), real(cls, frag))[1]
    with pytest.raises(ApicError, match=r"stuck at step 1/39 'Fetching configuration' since "
                                        r"2026-12-14T10:59:49.*no progress for 2\d\d s.*Demo-Rebuild-From-Nautobot"):
        apic_backup.create_backup(apic, "x", keep=20)
    # Stopped by the stall rule (240 s), well before the APIC session's 600 s.
    assert polls.count("configJob") * 10 < apic_backup.JOB_TIMEOUT


def test_a_slow_job_that_keeps_progressing_is_not_stuck(monkeypatch):
    _clock(monkeypatch, step=100.0)  # each poll 100 s apart: 3 polls on one step would be a stall
    steps = iter([1, 2, 3, 4, 5])
    snaps = [{"dn": "snap-new", "fileName": "f-new.tar.gz", "createTime": "2026-10-17T10:00:06"}]
    apic = FakeApic(crypt=CONFIGURED, snapshots=snaps)

    def jobs(cls, frag):
        if cls != "configJob":
            return snaps
        i = next(steps, None)
        if i is None:
            return [_job("success")]
        return [{**_job("running"), "lastStepIndex": str(i), "lastStepDescr": f"step {i}", "totalStepCount": "39"}]
    apic.class_under = jobs
    monkeypatch.setattr(apic_backup, "JOB_TIMEOUT", 10_000)
    assert apic_backup.create_backup(apic, "x", keep=20)["file_name"] == "f-new.tar.gz"


def test_a_restore_on_one_step_for_long_is_not_cut_short(monkeypatch):
    """The stall rule is the backup's only: an import can spend minutes on one step."""
    _clock(monkeypatch)
    polls = iter(range(40))
    slow = {**_job("running"), "lastStepIndex": "3", "lastStepDescr": "Applying configuration"}
    apic = FakeApic(crypt=CONFIGURED)
    apic.class_under = lambda cls, frag: [slow] if next(polls) < 30 else [_job("success")]
    assert apic_backup._wait(apic, "configJob", apic_backup.IMPORT_POLICY, "2026-10-17T10:00:00", "restore")["operSt"] == "success"


def test_a_job_that_names_a_missing_snapshot_fails_the_backup():
    apic = FakeApic(crypt=CONFIGURED, jobs=[_job("success")], snapshots=[])
    with pytest.raises(ApicError, match="no snapshot named f-new.tar.gz"):
        apic_backup.create_backup(apic, "x", keep=20)


def test_newest_job_after_ignores_jobs_from_before_the_trigger():
    jobs = [_job("success", "old", "2026-10-16T00:00:00"), _job("running", "mine", "2026-10-17T10:00:01")]
    assert apic_backup.newest_job_after(jobs, "2026-10-17T10:00:00")["fileName"] == "mine"
    assert apic_backup.newest_job_after(jobs[:1], "2026-10-17T10:00:00") is None


# --- retention ---------------------------------------------------------------------------------

def test_retention_keeps_the_newest_and_retires_the_rest_oldest_first():
    snaps = [{"fileName": f"s{i}", "createTime": f"2026-10-1{i}"} for i in range(1, 6)]
    assert [s["fileName"] for s in apic_backup.to_retire(snaps, keep=2)] == ["s1", "s2", "s3"]
    assert apic_backup.to_retire(snaps, keep=10) == []


def test_backup_retires_beyond_keep():
    snaps = [{"dn": f"d{i}", "fileName": f"s{i}", "createTime": f"2026-10-1{i}"} for i in range(1, 4)]
    snaps.append({"dn": "d-new", "fileName": "f-new.tar.gz", "createTime": "2026-10-17T10:00:06"})
    apic = FakeApic(crypt=CONFIGURED, jobs=[_job("success")], snapshots=snaps)
    record = apic_backup.create_backup(apic, "x", keep=2)
    assert record["retired"] == ["s1", "s2"]
    assert [(dn, a) for dn, cls, a in apic.posts if cls == "configSnapshot"] == [("d1", {"retire": "true"}), ("d2", {"retire": "true"})]


# --- restore ---------------------------------------------------------------------------------------

def test_restore_refuses_an_unknown_snapshot():
    with pytest.raises(ApicError, match="no snapshot named nope"):
        apic_backup.restore_backup(FakeApic(snapshots=[{"fileName": "f1"}]), "nope", "merge")


def test_restore_triggers_an_atomic_import_of_the_snapshot():
    apic = FakeApic(snapshots=[{"fileName": "f1"}], jobs=[_job("success", "f1")])
    assert apic_backup.restore_backup(apic, "f1", "replace")["import_type"] == "replace"
    dn, cls, attrs = apic.posts[0]
    assert (dn, cls) == (apic_backup.IMPORT_DN, "configImportP")
    assert attrs["fileName"] == "f1" and attrs["snapshot"] == "true" and attrs["importMode"] == "atomic"


def test_main_refuses_an_unconfirmed_restore_before_touching_the_apic(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["apic_backup.py", "--restore", "f1"])
    monkeypatch.setattr(apic_backup, "_apic_from_env", lambda: pytest.fail("must not contact the APIC"))
    assert apic_backup.main() == 2
    assert "--confirm" in capsys.readouterr().err


def test_main_fails_closed_when_the_apic_is_unreachable(monkeypatch, capsys, tmp_path):
    def unreachable():
        raise ApicError("could not reach APIC")
    monkeypatch.setattr(sys, "argv", ["apic_backup.py", "--create", str(tmp_path / "b.json")])
    monkeypatch.setattr(apic_backup, "_apic_from_env", unreachable)
    assert apic_backup.main() == 1
    assert "fail-closed" in capsys.readouterr().err


# --- arming on a factory-new APIC (2026-11-20) ------------------------------------------

def _arm_ready_apic(crypt):
    snaps = [{"dn": "snap-new", "fileName": "f-new.tar.gz", "createTime": "2026-10-17T10:00:06"}]
    return FakeApic(crypt=crypt, jobs=[_job("success")], snapshots=snaps)


def test_arm_if_missing_sets_the_key_then_backs_up_on_a_factory_new_apic():
    """A reset APIC has no passphrase; the backup step sets Vault's, says so
    in its record, and takes the backup in the same run."""
    apic = _arm_ready_apic({"keyConfigured": "no"})
    record = apic_backup.create_backup(apic, "pipeline 1", keep=20, arm_passphrase="p" * 32)
    assert record["encryption_armed"] is True
    assert apic.posts[0] == ("uni/exportcryptkey", "pkiExportEncryptionKey",
                             {"passphrase": "p" * 32, "strongEncryptionEnabled": "yes"})
    assert record["file_name"] == "f-new.tar.gz"


def test_arm_if_missing_never_touches_an_existing_key():
    apic = _arm_ready_apic(CONFIGURED)
    record = apic_backup.create_backup(apic, "pipeline 1", keep=20, arm_passphrase="p" * 32)
    assert record["encryption_armed"] is False
    assert not any(cls == "pkiExportEncryptionKey" for _, cls, _ in apic.posts)


def test_arm_if_missing_refuses_a_configured_but_disabled_key():
    """keyConfigured=yes means a passphrase exists that may not be Vault's:
    posting ours would replace it and orphan earlier backups. Fail closed."""
    apic = _arm_ready_apic({"keyConfigured": "yes", "strongEncryptionEnabled": "no"})
    with pytest.raises(ApicError, match="will not replace it"):
        apic_backup.create_backup(apic, "pipeline 1", keep=20, arm_passphrase="p" * 32)
    assert apic.posts == []


def test_without_arming_a_factory_new_apic_still_fails_closed():
    apic = _arm_ready_apic({"keyConfigured": "no"})
    with pytest.raises(ApicError, match="cannot back up"):
        apic_backup.create_backup(apic, "pipeline 1", keep=20)
    assert apic.posts == []


def test_main_arm_if_missing_without_a_passphrase_fails_closed(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["apic_backup.py", "--create", str(tmp_path / "b.json"), "--arm-if-missing"])
    monkeypatch.delenv("APIC_EXPORT_PASSPHRASE", raising=False)
    monkeypatch.setattr(apic_backup, "_apic_from_env", lambda: _arm_ready_apic({"keyConfigured": "no"}))
    assert apic_backup.main() == 1
    assert "APIC_EXPORT_PASSPHRASE" in capsys.readouterr().err


def test_main_arm_if_missing_reports_the_arming(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["apic_backup.py", "--create", str(tmp_path / "b.json"), "--arm-if-missing"])
    monkeypatch.setenv("APIC_EXPORT_PASSPHRASE", "p" * 32)
    monkeypatch.setattr(apic_backup, "_apic_from_env", lambda: _arm_ready_apic({"keyConfigured": "no"}))
    assert apic_backup.main() == 0
    out = capsys.readouterr().out
    assert "set the AES passphrase from Vault" in out and "p" * 32 not in out


def test_arm_if_missing_is_rejected_outside_create(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["apic_backup.py", "--list", "--arm-if-missing"])
    monkeypatch.setattr(apic_backup, "_apic_from_env", lambda: pytest.fail("must not contact the APIC"))
    assert apic_backup.main() == 2


def _apply_script():
    import yaml

    class _Loader(yaml.SafeLoader):
        pass
    _Loader.add_constructor("!reference", lambda loader, node: loader.construct_sequence(node))
    common = Path(__file__).resolve().parents[2] / "pipelines" / "includes" / "common.gitlab-ci.yml"
    doc = yaml.load(common.read_text(encoding="utf-8"), Loader=_Loader)
    return [line for line in doc[".terraform_apply"]["script"] if isinstance(line, str)]


@pytest.mark.parametrize("value,armed", [(None, False), ("", False), ("false", False), ("TRUE", False),
                                         ("yes", False), ("true", True)])
def test_pipeline_arms_only_when_the_ci_variable_is_exactly_true(value, armed):
    """Off unless a lab sets APIC_AUTO_ARM_ENCRYPTION=true: on a customer APIC,
    setting a fabric-wide key stays a deliberate manual step."""
    import os
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    script = _apply_script()
    flag_line = next(line for line in script if "ARM_FLAG=" in line)
    backup = next(line for line in script if "apic_backup.py" in line)
    assert backup.rstrip().endswith("${ARM_FLAG}") and script.index(flag_line) < script.index(backup)
    env = {k: v for k, v in os.environ.items() if k != "APIC_AUTO_ARM_ENCRYPTION"}
    if value is not None:
        env["APIC_AUTO_ARM_ENCRYPTION"] = value
    out = subprocess.run([bash, "-c", flag_line + '; printf "%s" "$ARM_FLAG"'], env=env,
                         capture_output=True, text=True, check=True).stdout
    assert out == ("--arm-if-missing" if armed else "")


class SlowKeyApic(FakeApic):
    """The APIC applies the key a few seconds after the POST (seen 2026-10-28):
    the first reads after it still say keyConfigured=no."""

    def __init__(self, stale_reads, **kw):
        super().__init__(**kw)
        self.stale_reads = stale_reads
        self._pending = None

    def post(self, dn, cls, attributes):
        super().post(dn, cls, attributes)
        if cls == "pkiExportEncryptionKey":
            self._pending, self.crypt = self.crypt, {"keyConfigured": "no"}

    def attrs(self, dn, cls):
        if cls == "pkiExportEncryptionKey" and self._pending is not None:
            if self.stale_reads > 0:
                self.stale_reads -= 1
                return {"keyConfigured": "no"}
            self.crypt, self._pending = self._pending, None
        return super().attrs(dn, cls)


def test_enable_encryption_waits_for_the_apic_to_apply_the_key():
    apic = SlowKeyApic(stale_reads=3, crypt={"keyConfigured": "no"})
    assert apic_backup.enable_encryption(apic, "p" * 32) == "configured and enabled"


def test_enable_encryption_still_fails_if_the_key_never_appears(monkeypatch):
    apic = SlowKeyApic(stale_reads=10_000, crypt={"keyConfigured": "no"})
    with pytest.raises(ApicError, match="passphrase posted but the APIC reports"):
        apic_backup.enable_encryption(apic, "p" * 32)
