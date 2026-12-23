"""Local checks for a Task branch, one call each, short output: gate, tier, dod.

  py -3 .claude/scripts/check.py gate [--only backend,migrations,api-types,frontend,tooling]
  py -3 .claude/scripts/check.py tier [--files <path> ...]
  py -3 .claude/scripts/check.py dod  [--keys SCRUM-1 SCRUM-2]

gate: picks the areas from the changed files (`git diff main...HEAD`, the working tree and new
      files) and runs the Commands in CLAUDE.md for them: one line per check, the tail of a
      failing one. Exit 1 if any check failed. Areas run side by side; frontend waits for
      api-types, which may regenerate `frontend/types/api.ts`.
tier: the review tier table of `.claude/rules/git-workflow.md` as data: the tier, the files that
      set it, the reviews to run, and whether `/security-review` is needed (and why).
dod:  the mechanical Definition of Done items as the PR's `## Checklist`; `[?]` marks the items
      that need judgment (acceptance criteria, scoping, UI states, audit).

Stdlib only. Reads no secrets: Postgres reachability is a TCP probe of TEST_DATABASE_URL's
host (default 127.0.0.1:5432).
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
KEY = re.compile(r"SCRUM-\d+")
TAIL = 40
TIMEOUT = 900

_spec = importlib.util.spec_from_file_location("rg_jira", HERE / "jira.py")
assert _spec and _spec.loader
jira = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("rg_jira", jira)
_spec.loader.exec_module(jira)

# ---------- the tier table (git-workflow.md § Pull requests and review tiers) ----------

# The tier-3 row exactly as git-workflow.md writes it (a test keeps the two in sync).
# Short paths are under backend/app/.
TIER3_TABLE = [
    "services/{deployment,approval,auth,github,release}*",
    "core/{webhooks,oidc,permissions,security}*",
    "api/deps.py",
    "api/v1/github*",
    "repositories/**",
    "backend/migrations/versions/**",
    "worker/handlers/**",
    ".github/workflows/**",
]
# "the health-check SSRF guard, AI sanitizer": matched by name until they exist.
TIER3_NAMED = ["backend/app/*ssrf*", "backend/app/*sanitiz*"]

# /security-review: any change to these files ...
SECURITY_FILES = [
    "backend/app/services/auth_service.py",
    "backend/app/core/security.py",
    "backend/app/core/passwords.py",
    "backend/app/core/oidc.py",
    "backend/app/core/webhooks.py",
    "backend/app/api/deps.py",
    "backend/app/repositories/identity.py",
    *TIER3_NAMED,
]
# ... or a changed line that touches the security code inside these mixed files.
TOKEN_WORDS = r"token|jwt|secret|private_key|revoke|authorization|oauth|hmac|signature"
SECURITY_LINES = {
    "backend/app/services/github_client.py": re.compile(TOKEN_WORDS, re.IGNORECASE),
    "backend/app/worker/handlers/github_installation.py": re.compile(TOKEN_WORDS, re.IGNORECASE),
    "backend/app/main.py": re.compile(r"middleware|origin|proxy|cors|trusted", re.IGNORECASE),
}

REVIEWS = {
    0: "none (short /dod-check)",
    1: "/code-review low",
    2: "/code-review medium",
    3: "/code-review medium + release-safety-reviewer agent",
}


def expand(pattern: str) -> list[str]:
    """`core/{a,b}*` -> fnmatch patterns with the backend/app/ prefix; `**` -> `*`."""
    m = re.search(r"\{([^}]*)\}", pattern)
    parts = [pattern[: m.start()] + alt + pattern[m.end() :] for alt in m[1].split(",")] if m else [pattern]
    out = []
    for p in parts:
        if not p.startswith(("backend/", ".github/")):
            p = "backend/app/" + p
        out.append(p.replace("**", "*"))
    return out


TIER3 = [p for t in TIER3_TABLE for p in expand(t)] + TIER3_NAMED


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def file_tier(path: str) -> tuple[int, bool]:
    """(tier, known): unknown paths count as tier 1 and are listed."""
    if matches(path, TIER3):
        return 3, True
    if path.startswith(("docs/", ".claude/")) or path.endswith(".md"):
        return 0, True
    name = path.rsplit("/", 1)[-1]
    if path.startswith(("frontend/", "infra/", "backend/tests/")) or name.startswith(
        ("Dockerfile", "docker-compose", "compose")
    ):
        return 1, True
    if path.startswith(("backend/", "worker/")):
        return 2, True
    return 1, False


@dataclass
class TierResult:
    tier: int
    setters: list[str]
    unknown: list[str]
    security: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"tier {self.tier}" + (f" (set by {', '.join(self.setters[:6])})" if self.setters else "")]
        out.append(f"reviews: {REVIEWS[self.tier]}")
        sec = f"yes ({'; '.join(self.security)})" if self.security else "no"
        out.append(f"/security-review: {sec}")
        if self.unknown:
            out.append(f"unclassified (counted as tier 1): {', '.join(self.unknown)}")
        return out


def classify(files: list[str], changed_lines: dict[str, list[str]] | None) -> TierResult:
    """changed_lines: path -> added/removed lines; None means unknown (`--files`), which
    counts every SECURITY_LINES file as a trigger."""
    tiers = {f: file_tier(f) for f in files}
    top = max((t for t, _ in tiers.values()), default=0)
    res = TierResult(
        tier=top,
        setters=[f for f, (t, _) in tiers.items() if t == top and top > 0],
        unknown=[f for f, (_, known) in tiers.items() if not known],
    )
    for f in files:
        if matches(f, SECURITY_FILES):
            res.security.append(f)
        elif f in SECURITY_LINES:
            if changed_lines is None:
                res.security.append(f"{f} (lines not checked)")
            elif any(SECURITY_LINES[f].search(ln) for ln in changed_lines.get(f, [])):
                res.security.append(f"{f}: security lines changed")
    return res


# ---------- git ----------


def git(*args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False,
    )
    if res.returncode != 0:
        raise SystemExit(f"error: git {' '.join(args[:2])} failed: {res.stderr.strip()[-300:]}")
    return res.stdout


def changed_files(base: str, untracked: bool = False) -> list[str]:
    """Committed on the branch plus tracked edits; `untracked` adds new files (gate only: a
    stray local file must not raise the review tier)."""
    names = git("diff", "--name-only", f"{base}...HEAD").split()
    names += git("diff", "--name-only", "HEAD").split()
    if untracked:
        names += git("ls-files", "--others", "--exclude-standard").split()
    return sorted(dict.fromkeys(n.replace("\\", "/") for n in names))


def changed_lines(base: str, paths: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in paths:
        diff = git("diff", "-U0", base, "--", p)  # base -> working tree: committed + uncommitted
        out[p] = [
            ln[1:] for ln in diff.splitlines()
            if ln[:1] in "+-" and not ln.startswith(("+++", "---"))
        ]
    return out


# ---------- gate ----------

AREAS = ["backend", "migrations", "api-types", "frontend", "tooling"]
TOOLING_TESTS = [
    ".claude/hooks",
    ".claude/scripts",
    ".claude/skills/project-progress/scripts",
    "infra/tests",
]


def areas_for(files: list[str]) -> list[str]:
    code = [f for f in files if not f.endswith(".md")]
    found = set()
    for f in code:
        if f.startswith("backend/"):
            found.add("backend")
        if f.startswith(("backend/migrations/", "backend/app/models/")):
            found.add("migrations")
        if f.startswith(("backend/app/api/", "backend/app/schemas/")) or f == "frontend/types/api.ts":
            found.add("api-types")
        if f.startswith("frontend/"):
            found.add("frontend")
        if f.startswith(tuple(t + "/" for t in TOOLING_TESTS)) and f.endswith(".py"):
            found.add("tooling")
        # infra/tests/test_monitoring.py reads these: it keeps /metrics private.
        if f.startswith(("infra/docker-compose", "infra/reverse-proxy/", "infra/monitoring/")):
            found.add("tooling")
    return [a for a in AREAS if a in found]


@dataclass
class Outcome:
    name: str
    ok: bool
    seconds: float
    detail: str = ""


def run_cmd(cmd: list[str], cwd: Path) -> tuple[int, str]:
    exe = shutil.which(cmd[0])  # resolves Windows .cmd shims (pnpm)
    if not exe:
        return 127, f"{cmd[0]} not found on PATH"
    try:
        res = subprocess.run(
            [exe, *cmd[1:]], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {TIMEOUT}s"
    except OSError as exc:
        return 126, str(exc)
    return res.returncode, (res.stdout + res.stderr).strip()


def step(name: str, cmds: list[list[str]], cwd: Path) -> Outcome:
    """Run commands in order; the first failure fails the check."""
    start = time.monotonic()
    for cmd in cmds:
        rc, out = run_cmd(cmd, cwd)
        if rc != 0:
            tail = "\n".join(out.splitlines()[-TAIL:])
            return Outcome(name, False, time.monotonic() - start, f"$ {' '.join(cmd)}\n{tail}")
    return Outcome(name, True, time.monotonic() - start)


def db_reachable() -> str | None:
    """None when Postgres answers, else the reason."""
    url = os.environ.get("TEST_DATABASE_URL", "postgresql://127.0.0.1:5432/")
    parts = urlsplit(url.replace("+asyncpg", "").replace("+psycopg", ""))
    host, port = parts.hostname or "127.0.0.1", parts.port or 5432
    try:
        with socket.create_connection((host, port), timeout=3):
            return None
    except OSError:
        return (f"Postgres not reachable at {host}:{port}: "
                "docker compose -f infra/docker-compose.yml up -d db")


def backend_group(areas: list[str]) -> list[Outcome]:
    be, out = ROOT / "backend", []
    if "backend" in areas:
        out += [
            step("backend: ruff check", [["uv", "run", "ruff", "check", "."]], be),
            step("backend: ruff format", [["uv", "run", "ruff", "format", "--check", "."]], be),
            step("backend: mypy", [["uv", "run", "mypy", "app", "tests"]], be),
        ]
    db_checks = [a for a in ("backend", "migrations") if a in areas]
    if db_checks and (reason := db_reachable()):
        return out + [Outcome(f"{a}: database", False, 0.0, reason) for a in db_checks]
    if "backend" in areas:
        out.append(step("backend: pytest", [["uv", "run", "pytest", "-q"]], be))
    if "migrations" in areas:
        alembic = ["uv", "run", "alembic"]
        out.append(step("migrations: up/down/up + check", [
            [*alembic, "upgrade", "head"], [*alembic, "downgrade", "-1"],
            [*alembic, "upgrade", "head"], [*alembic, "check"],
        ], be))
    return out


def api_types_check() -> Outcome:
    start = time.monotonic()
    target = ROOT / "frontend" / "types" / "api.ts"
    before = target.read_bytes() if target.exists() else b""
    with tempfile.TemporaryDirectory() as tmp:
        spec = str(Path(tmp) / "openapi.json")
        res = step("api-types", [["uv", "run", "python", "-m", "app.scripts.export_openapi", spec]],
                   ROOT / "backend")
        if res.ok:
            res = step("api-types", [["pnpm", "api:types", spec]], ROOT / "frontend")
    if not res.ok:
        return res
    after = target.read_bytes() if target.exists() else b""
    if after != before:
        return Outcome("api-types", False, time.monotonic() - start,
                       "frontend/types/api.ts was out of date and has been regenerated: "
                       "review it and commit it")
    return Outcome("api-types", True, time.monotonic() - start)


def frontend_group(areas: list[str]) -> list[Outcome]:
    out = [api_types_check()] if "api-types" in areas else []
    if "frontend" in areas:
        fe = ROOT / "frontend"
        out += [step(f"frontend: {s}", [["pnpm", s]], fe)
                for s in ("lint", "typecheck", "format:check", "test", "build")]
    return out


def tooling_group(areas: list[str]) -> list[Outcome]:
    if "tooling" not in areas:
        return []
    cmd = ["uv", "run", "--no-project", "--with", "pytest", "pytest", "-q", *TOOLING_TESTS]
    return [step("tooling: pytest", [cmd], ROOT)]


def cmd_gate(args: argparse.Namespace) -> int:
    if args.only:
        areas = [a.strip() for a in args.only.split(",") if a.strip()]
        bad = [a for a in areas if a not in AREAS]
        if bad:
            print(f"error: unknown area {', '.join(bad)} (use {', '.join(AREAS)})", file=sys.stderr)
            return 1
    else:
        areas = areas_for(changed_files(args.base, untracked=True))
    if not areas:
        print("no checks: docs and process files only")
        return 0
    print(f"areas: {', '.join(areas)}", flush=True)
    # Backend runs beside the rest. Tooling waits for frontend: the post_edit hook tests create
    # and delete a route-group folder under frontend/app, which ESLint and next build would scan.
    with ThreadPoolExecutor(max_workers=2) as pool:
        backend = pool.submit(backend_group, areas)
        frontend = pool.submit(frontend_group, areas)
        front = frontend.result()
        tooling = tooling_group(areas)
        results = backend.result() + front + tooling
    failed = [r for r in results if not r.ok]
    for r in results:
        print(f"{'ok  ' if r.ok else 'FAIL'} {r.name} ({r.seconds:.0f}s)")
    for r in failed:
        print(f"\n--- {r.name} ---\n{r.detail}")
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


# ---------- tier ----------


def tier_for(args: argparse.Namespace) -> TierResult:
    if args.files:
        return classify([f.replace("\\", "/") for f in args.files], None)
    files = changed_files(args.base)
    return classify(files, changed_lines(args.base, [f for f in files if f in SECURITY_LINES]))


def cmd_tier(args: argparse.Namespace) -> int:
    print("\n".join(tier_for(args).lines()))
    return 0


# ---------- dod ----------


def is_test(path: str) -> bool:
    return path.startswith(("backend/tests/", "frontend/e2e/")) or bool(
        re.search(r"\.(test|spec)\.tsx?$", path)
    ) or path.endswith("conftest.py")


def is_code(path: str) -> bool:
    return (path.startswith(("backend/app/", "frontend/")) and not is_test(path)
            and not path.endswith((".md", ".json", ".css")))


def branch_keys(base: str) -> list[str]:
    text = git("branch", "--show-current") + git("log", f"{base}..HEAD", "--format=%s")
    return list(dict.fromkeys(KEY.findall(text)))


def dod_items(files: list[str], keys: list[str], plan: list[tuple[str, bool, str]],
              dirty: list[str], tier: TierResult, branch: str) -> list[tuple[str, str, str]]:
    """(mark, item, evidence); mark in x (met), ' ' (not met), '-' (n/a), '?' (judge)."""
    items: list[tuple[str, str, str]] = []
    add = items.append
    code = [f for f in files if is_code(f)]
    tests = [f for f in files if is_test(f)]
    backend_app = [f for f in files if f.startswith("backend/app/")]
    ui = [f for f in files if f.startswith(("frontend/app/", "frontend/components/"))]

    if not code:
        add(("-", "Tests cover the happy path and failure paths", "no app code changed"))
    elif not tests:
        add((" ", "Tests cover the happy path and failure paths", "app code changed, no test file"))
    else:
        add(("?", "Tests cover the happy path and failure paths",
             f"{len(tests)} test file(s) changed: check the failure paths"))
    add(("?" if backend_app else "-", "Backend permission check + workspace scoping",
         "backend app code changed" if backend_app else "no backend app code"))
    add(("?", "No secrets, tokens or cookies in code, logs, fixtures or the bundle",
         "gitleaks ran on every commit; check logs and fixtures"))

    models = [f for f in files if f.startswith("backend/app/models/")]
    migrations = [f for f in files if f.startswith("backend/migrations/versions/")]
    if migrations:
        add(("?", "Alembic migration reversible and tested on a fresh database",
             f"{', '.join(migrations)}: `check.py gate` runs up/down/up"))
    elif models:
        add((" ", "Alembic migration reversible and tested on a fresh database",
             "models changed without a migration"))
    else:
        add(("-", "Alembic migration reversible and tested on a fresh database", "no model change"))

    services = [f for f in files if f.startswith(("backend/app/services/", "backend/app/worker/"))]
    add(("?" if services else "-", "State-changing actions write audit entries",
         "services or worker changed" if services else "no service change"))
    add(("?" if ui else "-", "UI has empty, loading, error and permission-denied states",
         "UI changed" if ui else "no UI change"))

    gaps = []
    if "backend/app/core/config.py" in files and ".env.example" not in files:
        gaps.append("core/config.py changed without .env.example (new setting?)")
    tools = [f for f in files if re.match(r"\.claude/(commands|agents|hooks|scripts|skills)/", f)
             and not f.rsplit("/", 1)[-1].startswith("test_")]
    if tools and "docs/AI_TOOLING.md" not in files:
        gaps.append("tooling changed without docs/AI_TOOLING.md")
    add(("?", "Docs in sync", "; ".join(gaps) if gaps else "no mechanical gap found"))

    ticks = {k: t for k, t, _ in plan}
    planned = [k for k in keys if k in ticks]
    unticked = [k for k in planned if not ticks[k]]
    if not planned:
        add(("-", "Plan checkbox ticked in this PR", "no plan Task on this branch"))
    elif unticked:
        add((" ", "Plan checkbox ticked in this PR", f"not ticked: {', '.join(unticked)} (jira.py tick)"))
    else:
        add(("x", "Plan checkbox ticked in this PR", ", ".join(planned)))

    if branch.startswith("fix/"):
        add(("?", "Bug fix: regression test (+ lesson if the class can recur)", "fix/ branch"))
    else:
        add(("-", "Bug fix: regression test (+ lesson if the class can recur)", "not a fix branch"))
    reviews = REVIEWS[tier.tier] + (" + /security-review" if tier.security else "")
    add(("?", "Reviews for the change's tier", f"tier {tier.tier}: {reviews}"))
    add(("?" if ui else "-", "Screenshots (if UI)", "UI changed" if ui else "no UI change"))
    add((" " if dirty else "x", "Nothing left behind",
         f"uncommitted: {', '.join(dirty)}" if dirty else "tree clean"))
    return items


def cmd_dod(args: argparse.Namespace) -> int:
    files = changed_files(args.base)
    keys =jira.keys_arg(args.keys) if args.keys else branch_keys(args.base)
    dirty = [ln[3:].strip() for ln in git("status", "--porcelain", "--untracked-files=no").splitlines()
             if ln.strip()]
    tier = classify(files, changed_lines(args.base, [f for f in files if f in SECURITY_LINES]))
    branch = git("branch", "--show-current").strip()
    items = dod_items(files, keys, jira.read_plan(), dirty, tier, branch)
    print(f"keys: {', '.join(keys) or 'none'} · {len(files)} files · tier {tier.tier}")
    print("\n## Checklist")
    for mark, item, evidence in items:
        if mark == "-":
            print(f"- [x] ~~{item}~~ ({evidence})")
        else:
            print(f"- [{'x' if mark == 'x' else ' '}] {item}"
                  + (" [?]" if mark == "?" else "") + f" — {evidence}")
    blocking = [i for m, i, _ in items if m == " "]
    print(f"\nmechanical: {'not ready: ' + '; '.join(blocking) if blocking else 'ok'}"
          " · judge every [?] item before the PR")
    return 1 if blocking else 0


# ---------- cli ----------


def ref_arg(value: str) -> str:
    """A branch name only: it goes into git commands, so `--output=…` and the like are refused
    (the allow rules run check.py without a prompt)."""
    if not re.fullmatch(r"[A-Za-z0-9][\w./-]*", value) or ".." in value:
        raise argparse.ArgumentTypeError(f"not a branch name: {value!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="check.py", description="Local checks for a Task branch.")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gate", help="run the checks for the changed areas")
    g.add_argument("--only", help=f"comma-separated areas: {', '.join(AREAS)}")
    g.set_defaults(func=cmd_gate)
    t = sub.add_parser("tier", help="review tier and the reviews to run")
    t.add_argument("--files", nargs="+", help="classify these paths instead of the branch diff")
    t.set_defaults(func=cmd_tier)
    d = sub.add_parser("dod", help="mechanical Definition of Done as the PR checklist")
    d.add_argument("--keys", nargs="+", help="Task keys (default: from the branch and commits)")
    d.set_defaults(func=cmd_dod)
    for sp in (g, t, d):
        sp.add_argument("--base", default="main", type=ref_arg, help="base branch (default: main)")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
