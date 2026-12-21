"""Backups (Module 12, ADR-025): the Docker commands are faked; the live run is in the module's plan."""

import json
from datetime import datetime, timezone

import pytest

from platform_ops import backup

NOW = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)
COUNTS = {"gold.daily_revenue": 1156, "model.fct_orders": 15100}


class FakeDocker:
    """Answers the commands ``create`` runs, and writes what a dump or a tar would."""

    def __init__(self):
        self.commands = []

    def __call__(self, command, stdout=None, check=True):
        self.commands.append(command)
        text = " ".join(command)
        if stdout is not None:
            stdout.write(b"dump of " + text.encode()[-40:])
            return ""
        if "platform_ops.backup count" in text:
            return json.dumps(COUNTS)
        if "pg_database" in text:
            return "dagster\nnessie\nnovalake_ops\n"
        if "{{json .Mounts}}" in text:
            return json.dumps([{"Destination": "/data", "Name": "infra_minio_data"}])
        return ""


def make(tmp_path, docker=None, active=lambda: []):
    return backup.create(tmp_path, docker or FakeDocker(), active, lambda: {"main": "abc", "dev": "def"}, NOW)


def test_a_backup_dumps_every_database_before_the_files_and_writes_a_manifest(tmp_path):
    docker = FakeDocker()
    folder = make(tmp_path, docker)
    assert folder.name == "20261221T080000Z" and not list(tmp_path.glob("*.partial"))
    manifest = json.loads((folder / backup.MANIFEST).read_text())
    assert manifest["nessie"] == {"main": "abc", "dev": "def"} and manifest["row_counts"] == COUNTS
    assert sorted(manifest["files"]) == ["minio.tar", "postgres/dagster.dump", "postgres/nessie.dump", "postgres/novalake_ops.dump"]
    assert all(len(entry["sha256"]) == 64 and entry["bytes"] for entry in manifest["files"].values())
    order = [i for i, c in enumerate(docker.commands) if "pg_dump" in " ".join(c) or "tar" in c]
    assert "tar" in docker.commands[order[-1]]  # the files after the catalog
    assert backup.check_files(folder, manifest) == []


def test_a_backup_refuses_while_a_pipeline_runs(tmp_path):
    with pytest.raises(backup.BackupError, match="novalake_pipeline 1a2b3c4d"):
        make(tmp_path, active=lambda: [{"run_id": "1a2b3c4d-0000", "job": "novalake_pipeline"}])
    assert not any(tmp_path.iterdir())


def test_backups_never_go_inside_the_project(tmp_path):
    with pytest.raises(backup.BackupError, match="inside the project"):
        backup.backup_dir({backup.BACKUP_DIR_ENV_VAR: str(backup.PROJECT_ROOT / "backups")})
    assert backup.backup_dir({backup.BACKUP_DIR_ENV_VAR: str(tmp_path)}) == tmp_path.resolve()


def fake_backup(tmp_path, name, verified=None):
    folder = tmp_path / name
    folder.mkdir()
    manifest = {"files": {}}
    if verified is not None:
        manifest["verification"] = {"passed": verified}
    (folder / backup.MANIFEST).write_text(json.dumps(manifest))
    return folder


def test_retention_keeps_the_newest_and_never_the_last_verified_backup(tmp_path):
    fake_backup(tmp_path, "20261201T080000Z", verified=True)  # the last verified one, old
    for day in range(2, 11):
        fake_backup(tmp_path, f"202612{day:02d}T080000Z", verified=False)
    (tmp_path / "20261211T080000Z.partial").mkdir()  # interrupted: not a backup
    removed = backup.prune(tmp_path, keep=7)
    assert removed == ["20261202T080000Z", "20261203T080000Z"]
    names = [b.path.name for b in backup.backups(tmp_path)]
    assert names[0] == "20261201T080000Z" and len(names) == 8


def test_a_damaged_backup_fails_verification_without_starting_containers(tmp_path):
    docker = FakeDocker()
    folder = make(tmp_path, docker)
    (folder / "minio.tar").write_bytes(b"truncated")
    started = len(docker.commands)
    result = backup.verify(folder, docker)
    assert not result["passed"] and result["problems"] == ["minio.tar does not match its checksum"]
    assert len(docker.commands) == started
    assert json.loads((folder / backup.MANIFEST).read_text())["verification"]["passed"] is False


def test_restored_counts_are_compared_with_the_manifest():
    assert backup.compare_counts(COUNTS, dict(COUNTS)) == []
    assert backup.compare_counts(COUNTS, {**COUNTS, "model.fct_orders": 15000}) == [
        "model.fct_orders: 15100 rows in the manifest, 15000 restored"]


def test_a_restore_asks_for_confirmation_and_refuses_a_damaged_backup(tmp_path):
    docker = FakeDocker()
    folder = make(tmp_path, docker)
    with pytest.raises(backup.BackupError, match="--yes"):
        backup.restore(folder, confirmed=False, runner=docker)
    (folder / "postgres" / "nessie.dump").unlink()
    with pytest.raises(backup.BackupError, match="damaged"):
        backup.restore(folder, confirmed=True, runner=docker, active=lambda: [])


def test_a_restore_replaces_the_volumes_then_loads_the_files(tmp_path):
    docker = FakeDocker()
    folder = make(tmp_path, docker)
    docker.commands.clear()
    steps = backup.restore(folder, confirmed=True, runner=docker, active=lambda: [])
    text = [" ".join(c) for c in docker.commands]
    assert any("down" in c for c in text[:1]) and any("volume rm -f infra_kafka_data" in c for c in text)
    assert sum("pg_restore" in c for c in text) == 3 and steps[-1].startswith("next: run_job up")


def test_the_daily_backup_job_runs_after_the_refresh():
    pytest.importorskip("dagster")
    from platform_ops.definitions import BACKUP_CRON, defs

    assert defs.resolve_job_def(backup.BACKUP_JOB).name == backup.BACKUP_JOB
    schedule = next(s for s in defs.schedules if s.name == "novalake_daily_backup")
    assert schedule.cron_schedule == BACKUP_CRON == "0 8 * * *" and schedule.default_status.value == "RUNNING"


def test_the_scripts_expose_backup_verify_and_restore():
    from pathlib import Path

    ps1 = (backup.PROJECT_ROOT / "scripts" / "run_job.ps1").read_text(encoding="utf-8")
    sh = (backup.PROJECT_ROOT / "scripts" / "run_job.sh").read_text(encoding="utf-8")
    for command in ("platform_ops.backup create", "platform_ops.backup verify", "platform_ops.backup restore"):
        assert command in sh
    assert "platform_ops.backup create" in ps1 and "platform_ops.backup verify" in ps1
    assert '"platform_ops.backup", "restore"' in ps1
    assert '"restore-backup"' in ps1 and "--yes" in ps1 and Path(backup.PROJECT_ROOT / ".env.example").is_file()
