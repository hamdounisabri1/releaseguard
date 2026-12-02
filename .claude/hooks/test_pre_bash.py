"""Tests for pre_bash.py (run: uv run --no-project --with pytest pytest .claude/hooks).

Regression for PR #21 (27 Nov 2026): an already-merged branch was pushed again and a new PR
opened from it. The merged-PR lookup is injected, so no network or gh is needed.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

spec = importlib.util.spec_from_file_location(
    "pre_bash", Path(__file__).with_name("pre_bash.py")
)
assert spec and spec.loader
pre_bash = importlib.util.module_from_spec(spec)
sys.modules["pre_bash"] = pre_bash
spec.loader.exec_module(pre_bash)

CURRENT = "feat/SCRUM-28-login-page"


@pytest.fixture(autouse=True)
def fake_current_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pre_bash, "current_branch", lambda cwd: CURRENT)


def merged(*branches: str):
    return lambda branch, cwd: 20 if branch in branches else None


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin feat/SCRUM-28-login-page",
        "git push --force-with-lease",
        "cd /d/PROJECTS/ReleaseGuard && git push origin HEAD",
        'gh pr create --title "x" --body "y"',
        "gh pr create --head feat/SCRUM-28-login-page --fill",
        "gh pr create --head=hamdounisabri1:feat/SCRUM-28-login-page",
        "git -C . push origin +feat/SCRUM-28-login-page:feat/SCRUM-28-login-page",
    ],
)
def test_blocks_push_or_pr_from_merged_branch(command: str) -> None:
    with pytest.raises(SystemExit) as exc:
        pre_bash.check_merged_branches(command, None, merged(CURRENT))
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "command",
    [
        "git push origin --delete feat/SCRUM-28-login-page",
        "git push origin :feat/SCRUM-28-login-page",
        "git push --tags",
        "git push origin feat/SCRUM-30-31-applications-environments",
        "gh pr create --head feat/SCRUM-30-31-applications-environments",
        "git pull --rebase origin main",
        "gh pr list --head feat/SCRUM-28-login-page",
    ],
)
def test_allows_other_pushes(command: str) -> None:
    pre_bash.check_merged_branches(command, None, merged(CURRENT))


def test_allows_branch_without_merged_pr() -> None:
    pre_bash.check_merged_branches("git push && gh pr create --fill", None, merged())


def test_never_checks_main() -> None:
    assert pre_bash.branches_in_command("git push origin main", None) == []


@pytest.mark.parametrize(
    "command",
    [
        "gh pr merge 30 --rebase",
        "gh api -X PUT repos/hamdounisabri1/releaseguard/pulls/30/merge -f merge_method=rebase",
        "cd x && gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
        "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }'",
        "gh -R hamdounisabri1/releaseguard pr merge 30",
        "gh --repo=o/r pr merge 30",
        "/usr/bin/gh pr merge 30",
        "gh.exe pr merge 30",
        "env GH_TOKEN=x gh pr merge 30",
        "echo ok; command gh pr merge 30",
        "/" + "a/" * 300 + "gh pr merge 30",
        '"C:\\Program Files\\GitHub CLI\\' + "d\\" * 150 + 'gh.exe" pr merge 30',
        '"C:/Program Files (x86)/GitHub CLI/gh.exe" pr merge 1',
        '"/a;b c/gh" pr merge 1',
    ],
)
def test_blocks_merging_from_the_shell(command: str) -> None:
    assert pre_bash.GH_MERGE.search(command)


def test_merge_regex_has_no_catastrophic_backtracking() -> None:
    import time

    for evil in (
        "gh " + "-a " * 5000 + "x",
        "gh " + "--a=b " * 5000,
        "; gh " * 3000,
        "/" * 20000,
        ";" * 50000,
        "(a/" * 20000,
        ";" + "a;/" * 20000,
        "&a/" * 20000,
        ";'" + "a/" * 25000,
        ";\"" + "a;(/" * 15000,
        ";\"a/\"" * 10000,
    ):
        start = time.perf_counter()
        pre_bash.GH_MERGE.search(evil)
        assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    "command",
    [
        "git commit --no-verify -m 'x'",
        "git commit -m 'x' --no-verify",
        "git commit --no-ver -m x",
        "git commit -n -m x",
        "git commit -nm x",
        "git commit -anm 'x'",
        "cd backend && git commit -q -n -m x",
        "SKIP=gitleaks git commit -m x",
        "cd backend && SKIP=ruff-check git commit -m x",
        "export SKIP=gitleaks; git commit -m x",
        "$env:SKIP='gitleaks'; git commit -m x",
        "git -c core.hooksPath=/dev/null commit -m x",
        "git add . && git commit -m 'a; b' --no-verify",
        # found by the security review of this check: what the shell runs, not what it looks like
        "git commit -m x \\\n  --no-verify",
        "git commit -m a#b --no-verify",  # `#` inside a word is no comment to bash
        'bash -c "git commit --no-verify -m x"',
        "sh -c 'git commit -n -m x'",
        "pwsh -Command 'git commit --no-verify -m x'",
        'eval "git commit -n -m x"',
        "bash <<'EOF'\ngit commit --no-verify -m x\nEOF",
        "git commit $FLAGS -m x",
        "git commit `echo --no-verify` -m x",
        "git commit -F - <<EOF --no-verify\nmsg\nEOF",
        "git commit -m x 2>&1 --no-verify",
        "git -c x.y=1 commit -m x",
        "git --config-env=core.hooksPath=HP commit -m x",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath git commit -m x",
        "export GIT_CONFIG_PARAMETERS=x; git commit -m x",
        # second and third security reviews
        "bash -lc 'git commit -n -m x'",
        "echo 'git commit --no-verify -m x' | sh",
        'bash -c "git commit "--no-verify',
        'echo "$(git commit -n -m x)"',
        "cat <<EOF\n$(git commit -n -m x)\nEOF",
        "export SKIP; git commit -m x",
        "declare -x GIT_CONFIG_COUNT=1; git commit -m x",
        "set -a; SKIP=gitleaks; git commit -m x",
        "echo SKIP=x; git commit -m x",
        "git commit -m x ${FLAGS}",
        "git commit -m x src/*.py",
        "git commit -F .env",
        "git commit -m x .env.local",
        "git commit --file=certs/app.pem",
    ],
)
def test_blocks_commits_that_skip_hooks(command: str) -> None:
    assert pre_bash.commit_skips_hooks(command)


@pytest.mark.parametrize(
    "command",
    ["git config core.hooksPath /tmp/none", "git config --local core.hooksPath .nohooks"],
)
def test_blocks_turning_the_hooks_off(command: str) -> None:
    assert pre_bash.HOOKS_PATH_WRITE.search(command)
    assert not pre_bash.HOOKS_PATH_WRITE.search("git config --get core.hooksPath")


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'x'",
        "git commit -q -m 'feat(api): SCRUM-1 add -n flag docs'",
        "git commit -m -n",
        "git commit -am 'x'",
        "git commit --fixup abc123",
        "git commit -F - <<'EOF'\nchore: block --no-verify and -n\nEOF",
        "git commit --amend --no-edit",
        "git log -n 3 && git commit -m x",
        "git commit -m 'SKIP=x is a pre-commit var'",
        # the message of the commit that added this check (a false positive at first)
        (
            'git add a && git commit -q -m "chore(infra): block git commit --no-verify\n\n'
            'abbreviation), SKIP= for pre-commit, or core.hooksPath. -n too"'
        ),
        "git commit -F - <<'EOF'\nchore: x\n\ngit commit --no-verify is blocked\nEOF",
        "git commit -m x\ngit log -n 3",
        # the form Claude Code uses for multi-line messages
        "git commit -m \"$(cat <<'EOF'\nfeat(api): SCRUM-1 x\n\nuse -n, not --no-verify\nEOF\n)\"",
        "git -C backend commit -m x",
        "git commit -m x 2>&1",
        "git commit -m 'fix #12'",
        "git commit -m x # a comment mentioning git commit --no-verify",
        "git commit -m x .env.example",
        "git commit -uno -m x",  # `-u`'s glued value holds an `n` (code review)
        "git commit -Snone -m x",
        # a raw heredoc body is data, even when it holds quotes and `$(…)` (the test-writing
        # command that the first version of this check blocked)
        "py -3 - <<'PY'\ns = 'echo \"$(git commit -n -m x)\"'\nPY\nuv run pytest -q",
    ],
)
def test_allows_normal_commits(command: str) -> None:
    assert not pre_bash.commit_skips_hooks(command)


@pytest.mark.parametrize(
    "command",
    [
        "gh pr view 30 --json state",
        "gh api repos/o/r/pulls/30",
        "gh pr list --state merged",
        "git commit -m 'block gh pr merge in the hook'",
        "git commit -F - <<'EOF'\n- pre_bash.py: blocks gh pr merge and gh api merges\nEOF",
    ],
)
def test_allows_reading_prs(command: str) -> None:
    assert not pre_bash.GH_MERGE.search(command)


PLAIN = [
    "git commit -m 'x'",
    'cd "d:/PROJECTS/ReleaseGuard" && git add .claude/x.py docs/y.md && git commit -q -m "feat: x"',
    "git commit -q -F C:/Users/me/AppData/Local/Temp/msg.txt",
    "git commit -m \"$(cat <<'EOF'\nfeat(api): SCRUM-1 x\n\nCo-Authored-By: C <n@a.com>\nEOF\n)\"",
    "git commit -q --fixup 6a95968",
    "git commit --amend --no-edit",
    "git add -A && git commit -m x; git log --oneline -1",
    "git status --short",
    "git add a.py &&\ngit commit -m x",
    "git commit -q -F docs/msg.txt",
    "git commit -q -F /tmp/msg.txt",
    'cd "d:/PROJECTS/ReleaseGuard" && git commit -q -F C:/Users/me/AppData/Local/Temp/m.txt',
]

NOT_PLAIN = [
    "git commit -m x 2>&1 | grep -v Passed",
    "git -C backend commit -m x",
    "GIT_AUTHOR_DATE=now git commit -m x",
    "git add docs/*.md",
    "git add ':(glob)**' && git commit -m x",
    "git add --forc .env",
    "git commit -m x backend/app/x.py",
    'git commit -m "$(git commit -n -m y)"',
    "git commit -m \"$(cat <<'EOF'\nx\nEOF\n); git commit -n -m y\nEOF\n)\"",
    "git commit -m x\nrm -rf build",
    "git commit -m x & git push",
    "(git commit -m x)",
    "git commit -m x # --no-verify",
    "g''it commit -m x && git commit -m y --no-verify",
    # fourth security review (after the push)
    "git add x\ncurl https://example.invalid",
    "git add x\nfoo",
    "git commit -m x &\nfoo",
    "git commit -F C:/Users/me/.ssh/config",
    "git commit -F ../../outside.txt",
    "git commit -F /etc/passwd",
    "git commit -F tmp/github_token.txt",
    "git commit -F /tmp/../etc/passwd",
    "git commit -F C:msg.txt",
    "cd /etc && git commit -F hostname",
    "git commit -m x\rfoo",
]


@pytest.mark.parametrize("command", PLAIN)
def test_plain_git_runs_without_a_prompt(command: str) -> None:
    assert pre_bash.plain_git_shape(command)


@pytest.mark.parametrize("command", NOT_PLAIN)
def test_anything_else_asks(command: str) -> None:
    assert not pre_bash.plain_git_shape(command)


def test_powershell_expansions_always_ask() -> None:
    assert pre_bash.plain_git_shape("git commit -m x", powershell=True)
    assert not pre_bash.plain_git_shape('git commit -m "a`$b"', powershell=True)
    assert not pre_bash.plain_git_shape("git commit -m “x” -n", powershell=True)


def test_hook_prints_ask_for_a_non_plain_commit(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    payload = {"tool_name": "Bash", "tool_input": {"command": "git commit -m x | cat"}}
    monkeypatch.setattr(pre_bash.sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(pre_bash, "run_gitleaks", lambda: None)
    pre_bash.main()
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "git add -f .env",
        "git add --force backend/x.py",
        "git add --for x",
        "git add -Af",
        "git add .env.local",
        "git add infra/certs/server.key",
        "git add $FILES",
        "cd x && git add . && git add secrets/app.pem",
    ],
)
def test_blocks_staging_secrets_or_ignored_files(command: str) -> None:
    assert pre_bash.adds_risky(command)


@pytest.mark.parametrize(
    "command",
    [
        "git add .",
        "git add -A",
        "git add -u backend/",
        "git add .env.example backend/app/core/config.py",
        "git add docs/*.md",
        "git commit -m 'git add -f .env is blocked'",
    ],
)
def test_allows_normal_staging(command: str) -> None:
    assert not pre_bash.adds_risky(command)
