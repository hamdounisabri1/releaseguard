"""deploy.sh (SCRUM-96): refused input exits 2 before any git or docker call; the happy path runs in order.

Runs `bash deploy.sh <checkout>` with fake `git`, `docker`, `curl` and `flock` on PATH that log
their arguments (and fail when the line contains $FAIL_MATCH); the fake `docker` reports a running
`db` (unless DB_RUNNING=0; DB_EXISTS=1 makes a stopped one exist) and prints a fake dump for
`pg_dump`.
"""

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

SHIM = """#!/usr/bin/env bash
line="$(basename "$0") $*"
echo "$line" >> "$SHIM_LOG"
if [ -n "${FAIL_MATCH:-}" ] && [[ "$line" == *"$FAIL_MATCH"* ]]; then exit 1; fi
if [ "$line" = "git rev-parse --verify HEAD" ]; then echo "${HEAD_SHA:-1111111111111111111111111111111111111111}"; fi
if [[ "$line" == "docker compose "*" ps --status running -q db" ]] && [ "${DB_RUNNING:-1}" = "1" ]; then echo dbcontainer; fi
if [[ "$line" == "docker compose "*" ps -a -q db" ]] && [ "${DB_EXISTS:-0}" = "1" ]; then echo dbcontainer; fi
if [[ "$line" == *"pg_dump"* ]]; then echo "PGDMP-fake-dump"; fi
exit 0
"""

D = "a" * 64
OWNER = "ghcr.io/hamdounisabri1/releaseguard-"
BACKEND = f"{OWNER}backend@sha256:{D}"
WORKER = f"{OWNER}worker@sha256:{D}"
FRONTEND = f"{OWNER}frontend@sha256:{D}"
GOOD = f"v1.2.3 {BACKEND} {WORKER} {FRONTEND}"
SECRET = "s3cret-value-that-must-never-be-printed"
ENV_TEXT = f"SITE_DOMAIN=rg.example.com\nPOSTGRES_PASSWORD={SECRET}\nBACKEND_IMAGE=old-backend\n"
COMPOSE = "--env-file .env -f infra/docker-compose.prod.yml"
PS_DB = f"docker compose {COMPOSE} ps --status running -q db"
DUMP = f'docker compose {COMPOSE} exec -T db sh -c pg_dump -Fc -U "$POSTGRES_USER" releaseguard'


def _posix(path: Path) -> str:
    # The script wants an absolute POSIX path; Git Bash on Windows maps C:/x to /c/x.
    p = path.as_posix()
    return "/" + p[0].lower() + p[2:] if p[1:2] == ":" else p


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("git", "docker", "curl", "flock"):
        shim = bin_dir / name
        shim.write_text(SHIM, encoding="utf-8", newline="\n")
        shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / ".env").write_text(ENV_TEXT, encoding="utf-8", newline="\n")
    return checkout


def run(
    checkout: Path,
    command: str | None,
    *,
    args: list[str] | None = None,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    env = dict(os.environ)
    env["SHIM_LOG"] = str(checkout.parent / "calls.log")
    env["PATH"] = str(checkout.parent / "bin") + os.pathsep + env["PATH"]
    env.pop("SSH_ORIGINAL_COMMAND", None)
    if command is not None:
        env["SSH_ORIGINAL_COMMAND"] = command
    env.update(env_extra or {})
    argv = [_posix(checkout)] if args is None else args
    return subprocess.run(
        [BASH, str(ROOT / "infra" / "scripts" / "deploy.sh"), *argv],
        cwd=checkout.parent,
        env=env,
        capture_output=True,
        text=True,
        input="",
        timeout=60,
        check=False,
    )


def calls(checkout: Path) -> list[str]:
    log = checkout.parent / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(None, id="no-command"),
        pytest.param("", id="empty"),
        pytest.param(f"1.2.3 {BACKEND} {WORKER} {FRONTEND}", id="tag-without-v"),
        pytest.param(f"v1.2 {BACKEND} {WORKER} {FRONTEND}", id="short-tag"),
        pytest.param(f"v1.2.3;id {BACKEND} {WORKER} {FRONTEND}", id="tag-with-shell"),
        pytest.param(
            f"v1.2.3 {BACKEND.replace('hamdounisabri1', 'someone-else')} {WORKER} {FRONTEND}",
            id="wrong-owner",
        ),
        pytest.param(
            f"v1.2.3 {OWNER}backend:v1.2.3 {WORKER} {FRONTEND}", id="tag-shaped-ref"
        ),
        pytest.param(
            f"v1.2.3 {OWNER}backend@sha256:{'a' * 63} {WORKER} {FRONTEND}",
            id="short-digest",
        ),
        pytest.param(
            f"v1.2.3 {OWNER}backend@sha256:{'A' * 64} {WORKER} {FRONTEND}",
            id="uppercase-digest",
        ),
        pytest.param(f"v1.2.3 {WORKER} {BACKEND} {FRONTEND}", id="role-swap"),
        pytest.param(f"v1.2.3 {BACKEND} {WORKER} {BACKEND}", id="frontend-is-backend"),
        pytest.param(f"{GOOD} extra", id="extra-arg"),
        pytest.param(f"v1.2.3 {BACKEND} {WORKER}", id="missing-arg"),
        pytest.param(f"{GOOD}\nrm -rf /", id="newline"),
        pytest.param(f"{GOOD} ; id", id="trailing-command"),
    ],
)
def test_bad_input_exits_2_with_no_call(sandbox: Path, command: str | None) -> None:
    r = run(sandbox, command)
    assert r.returncode == 2, r.stderr
    assert "refused" in r.stderr
    assert calls(sandbox) == []
    assert (sandbox / ".env").read_text(encoding="utf-8") == ENV_TEXT
    assert not (sandbox / ".env.prev").exists()


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-argument"),
        pytest.param(["relative/dir"], id="relative-path"),
        pytest.param(["/a", "/b"], id="two-arguments"),
    ],
)
def test_bad_checkout_argument_exits_2(sandbox: Path, args: list[str]) -> None:
    r = run(sandbox, GOOD, args=args)
    assert r.returncode == 2, r.stderr
    assert calls(sandbox) == []


def test_happy_path_order_and_env(sandbox: Path) -> None:
    r = run(sandbox, GOOD)
    assert r.returncode == 0, r.stderr
    log = calls(sandbox)
    assert log == [
        log[0],
        # Only the requested tag, forced: a tag moved upstream must not block every later deploy.
        (
            "git fetch --no-tags origin +refs/tags/v1.2.3:refs/tags/v1.2.3"
            " +refs/heads/main:refs/remotes/origin/main"
        ),
        "git merge-base --is-ancestor refs/tags/v1.2.3^{commit} refs/remotes/origin/main",
        PS_DB,
        DUMP,
        "git rev-parse --verify HEAD",
        "git checkout --detach refs/tags/v1.2.3",
        f"docker compose {COMPOSE} pull",
        f"docker compose {COMPOSE} up -d --wait --no-build",
        "curl -fsS --retry 5 --retry-all-errors --retry-delay 3 https://rg.example.com/healthz",
    ]
    assert log[0].startswith("flock ")
    env = (sandbox / ".env").read_text(encoding="utf-8").splitlines()
    assert f"BACKEND_IMAGE={BACKEND}" in env
    assert f"WORKER_IMAGE={WORKER}" in env
    assert f"FRONTEND_IMAGE={FRONTEND}" in env
    assert "BACKEND_IMAGE=old-backend" not in env
    assert f"POSTGRES_PASSWORD={SECRET}" in env
    assert (sandbox / ".env.prev").read_text(encoding="utf-8") == ENV_TEXT
    assert SECRET not in r.stdout + r.stderr
    if os.name != "nt":
        assert stat.S_IMODE((sandbox / ".env").stat().st_mode) == 0o600
        assert stat.S_IMODE((sandbox / ".env.prev").stat().st_mode) == 0o600


def test_prerelease_tag_is_accepted(sandbox: Path) -> None:
    r = run(sandbox, GOOD.replace("v1.2.3", "v1.0.0-rc.1", 1))
    assert r.returncode == 0, r.stderr
    assert "git checkout --detach refs/tags/v1.0.0-rc.1" in calls(sandbox)


def test_up_failure_keeps_env_prev_and_prints_rollback(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "up -d"})
    assert r.returncode == 1
    assert (sandbox / ".env.prev").read_text(encoding="utf-8") == ENV_TEXT
    assert "FAILED at: docker compose up" in r.stderr
    assert "cp .env.prev .env" in r.stderr
    # Back to the commit the healthy release ran from, without the old image's migrate.
    assert f"git checkout --detach {'1' * 40}" in r.stderr
    assert "up -d --wait --no-build --no-deps proxy frontend backend worker" in r.stderr
    assert not any(line.startswith("curl") for line in calls(sandbox))
    assert SECRET not in r.stdout + r.stderr


def test_pull_failure_stops_before_up(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": " pull"})
    assert r.returncode == 1
    assert "cp .env.prev .env" in r.stderr
    assert not any("up -d" in line for line in calls(sandbox))


def test_health_check_failure_exits_non_zero(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "curl"})
    assert r.returncode == 1
    assert "FAILED at: health check" in r.stderr
    assert "cp .env.prev .env" in r.stderr


def test_unknown_tag_stops_before_touching_env(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "git checkout"})
    assert r.returncode == 1
    assert (sandbox / ".env").read_text(encoding="utf-8") == ENV_TEXT
    assert not (sandbox / ".env.prev").exists()
    assert not any(" pull" in line or "up -d" in line for line in calls(sandbox))


def test_tag_not_on_main_is_refused_before_checkout(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "merge-base"})
    assert r.returncode == 1
    assert "not a commit on main" in r.stderr
    assert "cp .env.prev .env" not in r.stderr
    log = calls(sandbox)
    assert not any(line.startswith(("git checkout", "docker")) for line in log)
    assert (sandbox / ".env").read_text(encoding="utf-8") == ENV_TEXT
    assert not (sandbox / ".env.prev").exists()


def test_missing_site_domain_fails(sandbox: Path) -> None:
    (sandbox / ".env").write_text(f"POSTGRES_PASSWORD={SECRET}\n", encoding="utf-8")
    r = run(sandbox, GOOD)
    assert r.returncode == 1
    assert "SITE_DOMAIN" in r.stderr
    assert not any(line.startswith("curl") for line in calls(sandbox))
    assert SECRET not in r.stdout + r.stderr


def test_missing_env_file_fails_before_git(sandbox: Path) -> None:
    (sandbox / ".env").unlink()
    r = run(sandbox, GOOD)
    assert r.returncode == 1
    assert calls(sandbox) == []


def test_retry_after_a_failure_keeps_the_last_healthy_state(sandbox: Path) -> None:
    first = run(sandbox, GOOD, env_extra={"FAIL_MATCH": " pull"})
    assert first.returncode == 1
    healthy_env = (sandbox / ".env.prev").read_text(encoding="utf-8")
    assert healthy_env == ENV_TEXT

    # The failed run left its digests in .env; the retry runs from the tag (another HEAD).
    retry = run(
        sandbox,
        GOOD.replace("v1.2.3", "v1.2.4", 1),
        env_extra={"FAIL_MATCH": "curl", "HEAD_SHA": "2" * 40},
    )
    assert retry.returncode == 1
    assert (sandbox / ".env.prev").read_text(encoding="utf-8") == healthy_env
    assert f"git checkout --detach {'1' * 40}" in retry.stderr
    assert "2" * 40 not in retry.stderr


def test_success_clears_the_failure_so_the_next_deploy_saves_afresh(
    sandbox: Path,
) -> None:
    assert run(sandbox, GOOD, env_extra={"FAIL_MATCH": " pull"}).returncode == 1
    assert (sandbox / ".git" / "releaseguard-deploy.failed").exists()
    assert run(sandbox, GOOD, env_extra={"HEAD_SHA": "3" * 40}).returncode == 0
    assert not (sandbox / ".git" / "releaseguard-deploy.failed").exists()
    healthy = (sandbox / ".env").read_text(encoding="utf-8")

    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "up -d", "HEAD_SHA": "4" * 40})
    assert r.returncode == 1
    assert (sandbox / ".env.prev").read_text(encoding="utf-8") == healthy
    assert f"git checkout --detach {'4' * 40}" in r.stderr


def test_fetch_failure_prints_no_rollback(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "git fetch"})
    assert r.returncode == 1
    assert "FAILED at: git fetch" in r.stderr
    assert "roll back" not in r.stderr
    assert not (sandbox / ".git" / "releaseguard-deploy.failed").exists()


def test_lost_rollback_state_prints_no_empty_rollback_command(sandbox: Path) -> None:
    # `cp .env .env.prev` fails after the checkout: no commit was kept, so no rollback is printed.
    cp = sandbox.parent / "bin" / "cp"
    cp.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8", newline="\n")
    cp.chmod(cp.stat().st_mode | stat.S_IEXEC)
    r = run(sandbox, GOOD)
    assert r.returncode == 1
    assert "FAILED at: keeping .env.prev" in r.stderr
    assert "No rollback state was kept" in r.stderr
    assert "cp .env.prev .env" not in r.stderr
    assert "git checkout --detach  " not in r.stderr


def test_predeploy_dump_is_kept_and_named_in_the_rollback(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "up -d"})
    assert r.returncode == 1
    dumps = list(
        (sandbox / ".git" / "releaseguard-predeploy").glob(
            "rg-predeploy-*-v1.2.3-*.dump"
        )
    )
    assert len(dumps) == 1
    assert dumps[0].read_text(encoding="utf-8") == "PGDMP-fake-dump\n"
    assert (
        "restore the dump taken before the last healthy release was replaced"
        in r.stderr
    )
    assert dumps[0].name in r.stderr
    if os.name != "nt":
        assert stat.S_IMODE(dumps[0].stat().st_mode) == 0o600


def test_predeploy_dump_failure_stops_before_anything_changes(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "pg_dump"})
    assert r.returncode == 1
    assert "FAILED at: pre-deploy database dump" in r.stderr
    assert "roll back" not in r.stderr
    log = calls(sandbox)
    assert not any(line.startswith("git checkout") or " pull" in line for line in log)
    assert (sandbox / ".env").read_text(encoding="utf-8") == ENV_TEXT
    assert not list((sandbox / ".git" / "releaseguard-predeploy").glob("*"))


def test_no_running_database_skips_the_dump(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"DB_RUNNING": "0"})
    assert r.returncode == 0, r.stderr
    assert "no pre-deploy dump" in r.stdout
    assert f"{PS_DB.replace('--status running', '-a')}" in calls(sandbox)
    assert not any("pg_dump" in line for line in calls(sandbox))


def test_only_the_three_newest_predeploy_dumps_are_kept(sandbox: Path) -> None:
    for patch in range(5):
        assert run(sandbox, GOOD.replace("v1.2.3", f"v1.2.{patch}", 1)).returncode == 0
    kept = list(
        (sandbox / ".git" / "releaseguard-predeploy").glob("rg-predeploy-*.dump")
    )
    assert len(kept) == 3


def test_retries_keep_naming_the_dump_taken_before_the_first_failure(
    sandbox: Path,
) -> None:
    predeploy = sandbox / ".git" / "releaseguard-predeploy"
    assert run(sandbox, GOOD, env_extra={"FAIL_MATCH": "up -d"}).returncode == 1
    (first,) = list(predeploy.glob("rg-predeploy-*.dump"))
    for patch in (4, 5, 6, 7):
        retry = run(
            sandbox,
            GOOD.replace("v1.2.3", f"v1.2.{patch}", 1),
            env_extra={"FAIL_MATCH": "up -d"},
        )
        assert retry.returncode == 1
        assert first.name in retry.stderr
    assert first.exists()  # never pruned while the failure is marked
    # The 3 newest, plus the healthy one (the oldest) kept while the failure is marked.
    assert len(list(predeploy.glob("rg-predeploy-*.dump"))) == 4


def test_stopped_db_container_stops_the_deploy(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"DB_RUNNING": "0", "DB_EXISTS": "1"})
    assert r.returncode == 1
    assert "db container exists but is not running" in r.stderr
    assert "roll back" not in r.stderr
    assert not any(line.startswith("git checkout") for line in calls(sandbox))


def test_compose_error_on_the_db_check_stops_the_deploy(sandbox: Path) -> None:
    r = run(sandbox, GOOD, env_extra={"FAIL_MATCH": "ps --status running"})
    assert r.returncode == 1
    assert "FAILED at: checking the database container" in r.stderr
    assert not any(
        "pg_dump" in line or line.startswith("git checkout") for line in calls(sandbox)
    )


def test_a_killed_runs_partial_dump_is_removed(sandbox: Path) -> None:
    predeploy = sandbox / ".git" / "releaseguard-predeploy"
    predeploy.mkdir()
    (predeploy / "rg-predeploy-v1.2.2-99.dump.partial").write_text(
        "half", encoding="utf-8"
    )
    assert run(sandbox, GOOD).returncode == 0
    assert not list(predeploy.glob("*.partial"))
