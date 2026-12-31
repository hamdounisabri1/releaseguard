"""backup.sh and restore.sh (SCRUM-97), run with fake `docker` and `rsync` shims on PATH."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

DOCKER = """#!/usr/bin/env bash
echo "$@" >> "$SHIM_LOG"
case " $* " in
  *" pg_restore "*)
    if [ -n "${FAIL_RESTORE:-}" ]; then exit 1; fi
    if [ -n "${INIT_RACE:-}" ] && [ ! -f "$SHIM_LOG.final" ]; then exit 1; fi ;;
  *"psql"*) echo 0 ;;
  *" pg_isready "*)
    if [ -n "${NEVER_READY:-}" ]; then exit 1; fi
    # INIT_RACE: the temporary init server answers on the socket; TCP answers only once the
    # final server is up (here, on the third try).
    case "${INIT_RACE:+race} $* " in
      "race "*" -h 127.0.0.1 "*)
        echo x >> "$SHIM_LOG.tcp"
        if [ "$(wc -l < "$SHIM_LOG.tcp")" -lt 3 ]; then exit 2; fi
        touch "$SHIM_LOG.final" ;;
    esac ;;
  *" exec "*) if [ -n "${FAIL_DUMP:-}" ]; then exit 1; fi; echo "PGDMP-fake" ;;
  *" rm "*) echo "rm $*" >> "$SHIM_LOG.rm" ;;
  *" alembic "*)
    prev=""
    for a in "$@"; do
      if [ "$prev" = "--env-file" ]; then cat "$a" >> "$SHIM_LOG.appenv"; fi
      prev="$a"
    done
    echo "abc123def (head)" ;;
  *"compose"*" ps "*) echo cid1 ;;
  *"inspect"*) echo backend:img ;;
esac
exit 0
"""
RSYNC = """#!/usr/bin/env bash
echo "$@" >> "$SHIM_LOG.rsync"
if [ -n "${FAIL_RSYNC:-}" ]; then exit 1; fi
exit 0
"""


@pytest.fixture
def box(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", DOCKER), ("rsync", RSYNC)):
        f = bin_dir / name
        f.write_text(body, encoding="utf-8", newline="\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return tmp_path


def run(
    box: Path, script: str, *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    env = {k: v for k, v in os.environ.items() if k != "BACKUP_OFFHOST_DEST"}
    env["PATH"] = str(box / "bin") + os.pathsep + env["PATH"]
    env["SHIM_LOG"] = str(box / "docker.log")
    env.update(env_extra or {})
    return subprocess.run(
        [BASH, str(ROOT / "infra" / "scripts" / script), *args],
        cwd=box,
        env=env,
        capture_output=True,
        text=True,
        input="",
        timeout=60,
        check=False,
    )


def backup(box: Path, *args: str, env_extra: dict[str, str] | None = None):
    return run(
        box,
        "backup.sh",
        "--env-file",
        str(box / "env"),
        "--dest",
        str(box / "dest"),
        *args,
        env_extra=env_extra,
    )


def test_backup_local_only_writes_dump(box: Path) -> None:
    r = backup(box, "--local-only", env_extra={"BACKUP_DOW": "3"})
    assert r.returncode == 0, r.stderr
    dumps = list((box / "dest" / "daily").glob("rg-*.dump"))
    assert len(dumps) == 1
    assert dumps[0].read_text().startswith("PGDMP")
    assert not list((box / "dest" / "weekly").iterdir())
    assert "ok:" in (box / "dest" / "backup.log").read_text()
    assert not (box / "docker.log.rsync").exists()


def test_backup_retention_prunes_eighth_daily_and_fifth_weekly(box: Path) -> None:
    daily = box / "dest" / "daily"
    weekly = box / "dest" / "weekly"
    daily.mkdir(parents=True)
    weekly.mkdir(parents=True)
    for i in range(1, 8):
        (daily / f"rg-2020010{i}T000000Z.dump").write_text("x")
    for i in range(1, 5):
        (weekly / f"rg-2020010{i}T000000Z.dump").write_text("x")
    r = backup(box, "--local-only", env_extra={"BACKUP_DOW": "7"})
    assert r.returncode == 0, r.stderr
    assert len(list(daily.iterdir())) == 7
    assert not (daily / "rg-20200101T000000Z.dump").exists()
    assert len(list(weekly.iterdir())) == 4
    assert not (weekly / "rg-20200101T000000Z.dump").exists()


def test_backup_failed_pg_dump_is_visible(box: Path) -> None:
    r = backup(box, "--local-only", env_extra={"FAIL_DUMP": "1"})
    assert r.returncode != 0
    assert "pg_dump failed" in r.stderr
    assert "FAILED" in (box / "dest" / "backup.log").read_text()
    assert not list((box / "dest" / "daily").iterdir())


def test_backup_without_offhost_dest_fails(box: Path) -> None:
    r = backup(box)
    assert r.returncode != 0
    assert "BACKUP_OFFHOST_DEST" in r.stderr
    assert not list((box / "dest" / "daily").iterdir())


def test_backup_offhost_copy_and_failure(box: Path) -> None:
    ok = backup(box, env_extra={"BACKUP_OFFHOST_DEST": "u@h:/b/"})
    assert ok.returncode == 0, ok.stderr
    rsync_line = (box / "docker.log.rsync").read_text()
    assert "u@h:/b/" in rsync_line
    # Never prompts and never trusts an unknown host key.
    assert "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes" in rsync_line
    bad = backup(box, env_extra={"BACKUP_OFFHOST_DEST": "u@h:/b/", "FAIL_RSYNC": "1"})
    assert bad.returncode != 0
    assert "off-host copy failed" in bad.stderr


def test_restore_missing_file_fails(box: Path) -> None:
    r = run(box, "restore.sh", str(box / "nope.dump"))
    assert r.returncode != 0
    assert "not found" in r.stderr


def test_restore_ok_prints_counts_and_removes_scratch(box: Path) -> None:
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    (box / "env").write_text(
        "SITE_ORIGIN=https://example.test\nDATABASE_URL=postgresql://prod\n"
    )
    r = run(
        box,
        "restore.sh",
        "--env-file",
        str(box / "env"),
        "--backend-image",
        "b:1",
        str(dump),
    )
    assert r.returncode == 0, r.stderr
    assert "workspaces=0" in r.stdout and "audit_logs=0" in r.stdout
    assert "rm -f -v rg-restore-db-" in (box / "docker.log.rm").read_text()


def test_restore_failure_still_removes_scratch(box: Path) -> None:
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    (box / "env").write_text("SITE_ORIGIN=https://example.test\n")
    r = run(
        box,
        "restore.sh",
        "--env-file",
        str(box / "env"),
        "--backend-image",
        "b:1",
        str(dump),
        env_extra={"FAIL_RESTORE": "1"},
    )
    assert r.returncode != 0
    assert "pg_restore failed" in r.stderr
    assert "rm -f -v rg-restore-db-" in (box / "docker.log.rm").read_text()


def test_restore_waits_for_the_final_server_not_the_init_one(box: Path) -> None:
    """SCRUM-159: a socket check passes against the init server, which then stops."""
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    r = run(
        box,
        "restore.sh",
        "--backend-image",
        "b:1",
        str(dump),
        env_extra={"INIT_RACE": "1"},
    )
    assert r.returncode == 0, r.stderr
    assert "restore: ok" in r.stdout


def test_restore_never_ready_fails_and_removes_scratch(box: Path) -> None:
    # The script waits 60 x 1 s; a no-op `sleep` keeps the test fast.
    sleep = box / "bin" / "sleep"
    sleep.write_text("#!/usr/bin/env bash\n", encoding="utf-8", newline="\n")
    sleep.chmod(sleep.stat().st_mode | stat.S_IEXEC)
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    r = run(
        box,
        "restore.sh",
        "--backend-image",
        "b:1",
        str(dump),
        env_extra={"NEVER_READY": "1"},
    )
    assert r.returncode != 0
    assert "scratch database did not become ready" in r.stderr
    assert "pg_restore" not in (box / "docker.log").read_text()
    removed = (box / "docker.log.rm").read_text()
    assert "rm -f -v rg-restore-db-" in removed
    assert "network rm rg-restore-net-" in removed


def test_restore_isolates_the_scratch_database(box: Path) -> None:
    """Internal network, a password (never trust auth, never on a command line), volume removed."""
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    (box / "env").write_text(
        "SITE_ORIGIN=https://example.test\nDATABASE_URL=postgresql://prod\n"
    )
    r = run(
        box,
        "restore.sh",
        "--env-file",
        str(box / "env"),
        "--backend-image",
        "b:1",
        str(dump),
    )
    assert r.returncode == 0, r.stderr
    log = (box / "docker.log").read_text()
    assert "network create --internal rg-restore-net-" in log
    assert "trust" not in log
    assert "POSTGRES_PASSWORD" not in log and "DATABASE_URL" not in log
    assert "postgresql://prod" not in log + r.stdout + r.stderr


def test_restore_without_env_file_fails(box: Path) -> None:
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    r = run(box, "restore.sh", "--env-file", str(box / "missing.env"), str(dump))
    assert r.returncode != 0
    assert "env file not found" in r.stderr
    assert not (box / "docker.log").exists()


def test_restore_gives_alembic_no_production_value(box: Path) -> None:
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    (box / "env").write_text(
        "GITHUB_WEBHOOK_SECRET=prod-only-value\nSITE_ORIGIN=https://rg\n"
    )
    r = run(
        box,
        "restore.sh",
        "--env-file",
        str(box / "env"),
        "--backend-image",
        "b:1",
        str(dump),
    )
    assert r.returncode == 0, r.stderr
    app_env = (box / "docker.log.appenv").read_text()
    assert "prod-only-value" not in app_env
    assert "GITHUB_WEBHOOK_SECRET" not in app_env
    assert "DATABASE_URL=postgresql+psycopg://postgres:" in app_env
    assert "@rg-restore-db-" in app_env


def test_restore_with_backend_image_needs_no_env_file(box: Path) -> None:
    dump = box / "a.dump"
    dump.write_text("PGDMP")
    r = run(
        box,
        "restore.sh",
        "--env-file",
        str(box / "missing.env"),
        "--backend-image",
        "b:1",
        str(dump),
    )
    assert r.returncode == 0, r.stderr


def test_backup_drops_a_killed_runs_partial_and_never_counts_it(box: Path) -> None:
    daily = box / "dest" / "daily"
    daily.mkdir(parents=True)
    for i in range(1, 8):
        (daily / f"rg-2020010{i}T000000Z.dump").write_text("x")
    (daily / "rg-29990101T000000Z.dump.partial").write_text("half")
    r = backup(box, "--local-only")
    assert r.returncode == 0, r.stderr
    names = sorted(p.name for p in daily.iterdir())
    assert not any(n.endswith(".partial") for n in names)
    assert len(names) == 7  # 6 old + today's: the partial took no slot
    assert "rg-20200102T000000Z.dump" in names


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh"])
def test_scripts_are_executable_in_git(script: str) -> None:
    # The cron line in infra/README.md runs backup.sh directly; cron drops the error.
    out = subprocess.run(
        ["git", "ls-files", "-s", f"infra/scripts/{script}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert out.startswith("100755 "), out
