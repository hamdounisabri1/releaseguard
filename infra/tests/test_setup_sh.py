"""setup.sh (SCRUM-132): refusal paths write nothing; success writes a safe .env.

Runs `bash setup.sh` in a temp copy with a fake `docker` on PATH that logs its arguments.
"""

from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

SHIM = """#!/usr/bin/env bash
echo "$@" >> "$SHIM_LOG"
if [ "${1:-}" = "version" ] && [ -n "${FAIL_DOCKER:-}" ]; then exit 1; fi
if [ "${1:-}" = "compose" ] && [ "${2:-}" = "version" ] && [ -n "${FAIL_COMPOSE:-}" ]; then exit 1; fi
case " $* " in *" up "*) if [ -n "${FAIL_UP:-}" ]; then exit 1; fi ;; esac
exit 0
"""

SS_SHIM = """#!/usr/bin/env bash
[ -n "${SS_OUTPUT:-}" ] && printf '%s\\n' "$SS_OUTPUT"
exit 0
"""


def _posix(path: Path) -> str:
    # On Windows (Git Bash), PATH entries must be POSIX-style; bash converts "C:\\x" itself.
    return str(path)


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    shutil.copy(ROOT / "setup.sh", work / "setup.sh")
    shutil.copy(ROOT / ".env.example", work / ".env.example")
    (work / "infra").mkdir()
    (work / "infra" / "docker-compose.prod.yml").write_text(
        "services: {}\n", encoding="utf-8"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "docker"
    shim.write_text(SHIM, encoding="utf-8", newline="\n")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    # A fake `ss` so the port check is the same on every OS: ports free unless $SS_OUTPUT is set.
    ss = bin_dir / "ss"
    ss.write_text(SS_SHIM, encoding="utf-8", newline="\n")
    ss.chmod(ss.stat().st_mode | stat.S_IEXEC)
    return work


def run(
    work: Path, *args: str, shim: bool = True, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    env = dict(os.environ)
    log = work.parent / "docker.log"
    env["SHIM_LOG"] = str(log)
    if shim:
        env["PATH"] = _posix(work.parent / "bin") + os.pathsep + env["PATH"]
    else:
        # A PATH with bash and coreutils but no docker.
        keep = Path(BASH).parent
        env["PATH"] = str(keep) + os.pathsep + str(keep.parent / "usr" / "bin")
    env.update(env_extra or {})
    return subprocess.run(
        [BASH, "setup.sh", *args],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        input="",
        timeout=60,
        check=False,
    )


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


def test_docker_missing_writes_nothing(sandbox: Path) -> None:
    if shutil.which("docker") and sys.platform != "win32":
        pytest.skip("a real docker is on the minimal PATH")
    result = run(sandbox, "--domain", "localhost", shim=False)
    assert result.returncode != 0
    assert "Docker" in result.stderr
    assert not (sandbox / ".env").exists()
    assert not (sandbox / ".env.tmp").exists()


def test_docker_daemon_down_writes_nothing(sandbox: Path) -> None:
    result = run(sandbox, "--domain", "localhost", env_extra={"FAIL_DOCKER": "1"})
    assert result.returncode != 0
    assert "Docker" in result.stderr
    assert not (sandbox / ".env").exists()


def test_compose_missing_writes_nothing(sandbox: Path) -> None:
    result = run(sandbox, "--domain", "localhost", env_extra={"FAIL_COMPOSE": "1"})
    assert result.returncode != 0
    assert "Compose" in result.stderr
    assert not (sandbox / ".env").exists()


def test_existing_env_is_refused_and_untouched(sandbox: Path) -> None:
    (sandbox / ".env").write_text("KEEP=me\n", encoding="utf-8")
    result = run(sandbox, "--domain", "localhost")
    assert result.returncode != 0
    assert "already exists" in result.stderr
    assert "down -v" in result.stderr
    assert (sandbox / ".env").read_text(encoding="utf-8") == "KEEP=me\n"


def test_setup_sh_is_executable_in_git() -> None:
    # The docs say `./setup.sh`; the other tests run `bash setup.sh` and can't see the mode.
    out = subprocess.run(
        ["git", "ls-files", "-s", "setup.sh"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert out.startswith("100755 "), out


def test_failed_up_keeps_env_and_explains_recovery(sandbox: Path) -> None:
    result = run(sandbox, "--domain", "localhost", env_extra={"FAIL_UP": "1"})
    assert result.returncode != 0
    assert (sandbox / ".env").exists()
    assert "down -v" in result.stderr
    assert "up -d --build --wait" in result.stderr
    assert "/setup" not in result.stdout


@pytest.mark.parametrize(
    "domain",
    [
        "a;b",
        "x/y",
        "a b",
        "-bad.example",
        "a$(id).example",
        "a\nb.example",
        pytest.param(
            "a.example\n",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows drops a trailing newline from argv before bash sees it",
            ),
        ),
    ],
)
def test_invalid_domain_is_refused(sandbox: Path, domain: str) -> None:
    result = run(sandbox, "--domain", domain)
    assert result.returncode != 0
    assert not (sandbox / ".env").exists()


def test_success_writes_env_and_starts_stack(sandbox: Path) -> None:
    result = run(sandbox, "--domain", "rg.example.com")
    assert result.returncode == 0, result.stderr
    env = read_env(sandbox / ".env")
    assert env["ENV"] == "production"
    assert env["SITE_ORIGIN"] == "https://rg.example.com"
    assert env["SITE_DOMAIN"] == "rg.example.com"
    assert env["CORS_ORIGINS"] == ""
    assert env["NEXT_PUBLIC_API_BASE_URL"] == ""
    assert env["POSTGRES_USER"] == "releaseguard"
    assert env["HEALTH_CHECK_ALLOW_PRIVATE"] == "false"
    password = env["POSTGRES_PASSWORD"]
    assert len(password) >= 32
    assert (
        env["DATABASE_URL"]
        == f"postgresql+psycopg://releaseguard:{password}@db:5432/releaseguard"
    )
    assert len(base64.b64decode(env["SECRETS_ENCRYPTION_KEY"], validate=True)) == 32
    assert len(env["GITHUB_WEBHOOK_SECRET"]) >= 32
    # No duplicate keys from commented examples.
    keys = [
        ln.partition("=")[0]
        for ln in (sandbox / ".env").read_text(encoding="utf-8").splitlines()
        if "=" in ln and not ln.startswith("#")
    ]
    assert len(keys) == len(set(keys))
    if sys.platform != "win32":
        assert stat.S_IMODE((sandbox / ".env").stat().st_mode) == 0o600
    assert not (sandbox / ".env.tmp").exists()

    log = (sandbox.parent / "docker.log").read_text(encoding="utf-8")
    assert (
        "compose --env-file .env -f infra/docker-compose.prod.yml up -d --build --wait"
        " proxy backend worker frontend" in log
    )
    assert "migrate" not in log
    assert "https://rg.example.com/setup" in result.stdout
    for secret in (
        password,
        env["SECRETS_ENCRYPTION_KEY"],
        env["GITHUB_WEBHOOK_SECRET"],
    ):
        assert secret not in result.stdout
        assert secret not in result.stderr


def test_secrets_differ_between_runs(sandbox: Path, tmp_path: Path) -> None:
    run(sandbox, "--domain", "localhost", "--no-start")
    first = read_env(sandbox / ".env")
    (sandbox / ".env").unlink()
    run(sandbox, "--domain", "localhost", "--no-start")
    second = read_env(sandbox / ".env")
    for key in ("POSTGRES_PASSWORD", "SECRETS_ENCRYPTION_KEY", "GITHUB_WEBHOOK_SECRET"):
        assert first[key] and second[key]
        assert first[key] != second[key]


def test_no_start_skips_compose_up(sandbox: Path) -> None:
    result = run(sandbox, "--domain", "localhost", "--no-start")
    assert result.returncode == 0, result.stderr
    log = (sandbox.parent / "docker.log").read_text(encoding="utf-8")
    assert "up -d" not in log
    assert "localhost uses Caddy's local CA" in result.stdout


def test_busy_port_is_refused_before_anything_is_written(sandbox: Path) -> None:
    busy = 'LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=1,fd=7))'
    r = run(sandbox, "--domain", "rg.example.com", env_extra={"SS_OUTPUT": busy})
    assert r.returncode == 1
    assert "port 80 or 443 is already in use by 'nginx'" in r.stderr
    assert "systemctl disable --now nginx" in r.stderr
    assert not (sandbox / ".env").exists()
    log = sandbox.parent / "docker.log"
    assert " up " not in (log.read_text() if log.exists() else "")


def test_busy_port_without_process_name_still_explains(sandbox: Path) -> None:
    r = run(
        sandbox,
        "--domain",
        "rg.example.com",
        env_extra={"SS_OUTPUT": "LISTEN 0 511 *:443 *:*"},
    )
    assert r.returncode == 1
    assert "port 80 or 443 is already in use." in r.stderr
    assert not (sandbox / ".env").exists()


def test_no_start_skips_the_port_check(sandbox: Path) -> None:
    busy = 'LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=1,fd=7))'
    r = run(
        sandbox,
        "--domain",
        "rg.example.com",
        "--no-start",
        env_extra={"SS_OUTPUT": busy},
    )
    assert r.returncode == 0, r.stderr
    assert (sandbox / ".env").exists()
