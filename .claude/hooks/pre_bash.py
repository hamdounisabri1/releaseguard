"""PreToolUse hook for Bash and PowerShell commands.

1. Blocks commands that read secret files (.env, *.pem, *.key). .env.example is allowed.
2. settings.json allows `git add`/`git commit` without a prompt. So: blocks a commit that
   clearly skips the pre-commit hooks (--no-verify, -n, SKIP=, core.hooksPath, …) or stages a
   secret, and turns every git add/commit that isn't the plain shape (`plain_git_shape`:
   cd, git add <paths>, git commit with known flags, && or ;) into a permission prompt, so a
   gap in the block list can't run unseen. Then runs gitleaks on the staged changes if a gitleaks
   binary is on PATH; otherwise the pre-commit gitleaks hook still scans every commit.
3. On `git push` and `gh pr create`, blocks when the branch already has a merged PR.
   Rebase-merge gives the commits new SHAs on main, so pushing the old branch again
   restores it on GitHub and a new PR shows already-merged work as new, with conflicts
   (PR #21, 27 Nov 2026). Fails open when gh is missing or offline.
4. Blocks merging a PR from the shell (`gh pr merge`, or the REST/GraphQL merge through
   `gh api`): the user merges every PR by hand. settings.json denies `gh pr merge` too.

Exit code 2 blocks the tool call and shows stderr to Claude.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable

READ_VERBS = (
    r"cat|type|get-content|gc|less|more|head|tail|bat|nl|strings|xxd|od|"
    r"select-string|sls|grep|rg|findstr|awk|sed|source|base64|curl|scp"
)
SECRET_FILE = r"""(?:^|[\s/\\"'=:])(?:\.env(?:\.(?!example\b)[\w.-]+)?|[\w.-]+\.(?:pem|key))(?=$|[\s"'|;&>)])"""
SECRET_READ = re.compile(rf"(?i)(?:^|[\s;&|(])(?:{READ_VERBS})\b[^;&|]*{SECRET_FILE}")
GIT_COMMIT = re.compile(r"(?i)\bgit\b(?:\s+-[^\s]+(?:\s+[^\s-][^\s]*)?)*\s+commit\b")
GIT_PUSH = re.compile(
    r"(?i)\bgit\b(?:\s+-[^\s]+(?:\s+[^\s-][^\s]*)?)*\s+push\b([^;&|]*)"
)
GH_PR_CREATE = re.compile(r"(?i)\bgh\s+pr\s+create\b([^;&|]*)")
# `gh` in command position only (prose such as a commit message passes), with an optional path,
# `.exe`, wrapper (env, command, sudo, xargs) and global flags such as `-R owner/repo`. A backstop
# for Claude's own mistakes, not a sandbox: settings.json denies `gh pr merge` too.
GH_MERGE = re.compile(
    r"(?im)(?:^|[;&|(`])\s*(?:(?:env|command|sudo|xargs|exec)\s+(?:-\S+\s+|\w+=\S*\s+)*)*"
    # Unambiguous pieces (no backtracking blow-up): a flag starts with `-`, its value never does.
    # Unquoted path segments never cross a command separator, so each start scans only up to the
    # next one (uncapped, a separator-heavy string took 20 s). A quoted path may hold separators
    # ("Program Files (x86)"); its scan stops at the next quote, so it stays linear too.
    r"(?:['\"][^'\"\n]*[/\\]|(?:[^\s/\\;&|(`]*[/\\])*)gh(?:\.exe)?['\"]?\s+(?:--?\w[\w-]*(?:=\S*|\s+[^\s-]\S*)?\s+)*"
    r"(?:pr\s+merge\b|api\b[^;&|\n]*"
    r"(?:/pulls/\d+/merge\b|mergePullRequest|enablePullRequestAutoMerge))"
)
# git commit options that take a value: the next token (or the rest of a short cluster) is the
# value, so a message such as `-m "-n"` is not read as a flag.
VALUE_SHORT = set("mFCct")
GLUED_SHORT = set("uS")  # optional value, only ever glued on (`-uno`, `-S<keyid>`)
VALUE_LONG = {
    "--message", "--file", "--author", "--date", "--reuse-message", "--reedit-message",
    "--fixup", "--squash", "--template", "--cleanup", "--trailer", "--pathspec-from-file",
}
PROTECTED_BRANCHES = {"main", "master", "HEAD"}
LEAK_EXIT = 99

MergedLookup = Callable[[str, str | None], int | None]


def block(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(2)


UNSAFE_CHARS = set("${}@\\*?[`")
SECRET_PATH = re.compile(r"(?i)(?:^|[/\\])\.env(?:\.(?!example$)[\w.-]+)?$|\.(?:pem|key)$")


def _flags_skip_hooks(tokens: list[str]) -> bool:
    skip_value = False
    for t in tokens:
        if skip_value:
            skip_value = False
            if SECRET_PATH.search(t):
                return True  # `-F .env`: a secret as the message file
            continue
        if t == "--":
            return False
        if UNSAFE_CHARS & set(t):
            return True  # an expansion or glob in flag position could be anything: fail closed
        if t.startswith("--"):
            name, _, value = t.partition("=")
            if name.startswith("--no-v") and "--no-verify".startswith(name):  # git takes abbreviations
                return True
            if SECRET_PATH.search(value):
                return True
            skip_value = name in VALUE_LONG and not value
        elif t.startswith("-") and len(t) > 1:
            for i, ch in enumerate(t[1:]):
                if ch == "n":
                    return True
                if ch in VALUE_SHORT:
                    skip_value = i == len(t) - 2  # `-m msg`; `-mmsg` carries its value
                    if not skip_value and SECRET_PATH.search(t[i + 2 :]):
                        return True
                    break
                if ch in GLUED_SHORT:
                    break  # `-uno`, `-S<keyid>`: the rest of the cluster is the value
        elif SECRET_PATH.search(t):
            return True  # committing a secret path
    return False


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
SHELL = r"(?:bash|sh|zsh|dash|ksh|fish|pwsh|powershell|cmd)(?:\.exe)?"
# Outside quotes and heredoc bodies: anything that makes a shell run text (`bash -lc "…"`,
# `… | sh`, `bash <<EOF`, `eval`, `source`, `xargs`). With one present, a `git commit` inside
# quoted text may be a command, so it is blocked outright instead of being parsed.
RUNS_TEXT = re.compile(
    rf"(?i)(?:^|[\s;&|(`]|\$\()(?:\S*[/\\])?(?:{SHELL}|eval|source|xargs|exec)\b"
    r"|(?:^|[;&|(])\s*\.\s"
)
ENV_TOUCH = re.compile(
    r"(?i)\$env:(?:SKIP|GIT_\w+)"
    r"|\b(?:export|declare|typeset|env|setx?)\b[^;&|\n]*\b(?:SKIP|GIT_\w+)\b"
    r"|(?:^|[\s;&|(])(?:SKIP|GIT_\w+)\s*="
    r"|\bset\s+-[a-z]*a"
)
HOOKS_PATH = re.compile(r"(?i)core\.hookspath|--config-env|\bGIT_CONFIG_")
HOOKS_PATH_WRITE = re.compile(
    r"(?i)\bgit\b[^;&|\n]*\bconfig\b[^;&|\n]*core\.hookspath\s+[^\s;&|-]"
)
GIT_ADD = re.compile(r"(?i)\bgit\b(?:\s+-[^\s]+(?:\s+[^\s-][^\s]*)?)*\s+add\b")


def text_spans(command: str) -> list[tuple[int, int, str]]:
    """(start, end, kind) of the text the shell doesn't run as words: quoted strings (`'`,
    `"`), comments (`#`) and heredoc bodies (`heredoc`, or `heredoc-raw` for `<<'EOF'`)."""
    spans: list[tuple[int, int, str]] = []
    pending: list[tuple[str, str]] = []  # heredocs opened on this line: (delimiter, kind)
    i, n, quote, start = 0, len(command), "", 0
    while i < n:
        ch = command[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                spans.append((start, i, quote))
                quote = ""
        elif ch == "\\":
            i += 1  # an escaped character never opens a quote or a comment
        elif ch in "'\"":
            quote, start = ch, i
        elif ch == "#" and (i == 0 or command[i - 1] in " \t\n;&|("):
            end = command.find("\n", i)
            spans.append((i, n if end == -1 else end, "#"))
            i = n if end == -1 else end
            continue
        elif ch == "<" and (m := HEREDOC.match(command, i)):
            pending.append((m[2], "heredoc-raw" if m[1] else "heredoc"))
            i = m.end()
            continue
        elif ch == "\n" and pending:
            pos = i  # the bodies start here; quotes inside them are text, never parsed
            for delim, kind in pending:
                end = re.compile(rf"(?m)^[ \t]*{re.escape(delim)}[ \t]*$").search(command, pos + 1)
                spans.append((pos, end.start() if end else n, kind))
                pos = end.end() if end else n
            pending = []
            i = pos
            continue
        i += 1
    if quote:
        spans.append((start, n, quote))
    return spans


def code_only(command: str, spans: list[tuple[int, int, str]]) -> str:
    """The command with every span's text blanked out (same length, so offsets still match)."""
    chars = list(command)
    for a, b, _ in spans:
        for k in range(a + 1, min(b, len(chars))):
            if chars[k] != "\n":
                chars[k] = " "
    return "".join(chars)


def _expands(text: str) -> bool:
    return "$(" in text or "`" in text


REDIRECTS = ("<<", "<<-", "<", ">", ">>", "1>", "2>", "1>>", "2>>")


def _args(rest: str) -> list[str]:
    """The arguments of one git command, as the shell splits them: quotes may span lines; an
    unquoted separator or newline ends them; redirections (`<<EOF`, `2>&1`) are skipped."""
    rest = rest.replace(">&", "> ").replace("&>", " >")
    lex = shlex.shlex(rest, posix=True, punctuation_chars=";&|\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""  # `#` is read as an argument: failing closed beats a bypass
    tokens: list[str] = []
    skip_next = False
    try:
        for tok in lex:
            if tok and set(tok) <= set(";&|\n"):
                break
            if skip_next:
                skip_next = False
            elif tok in REDIRECTS:
                skip_next = True  # the redirection's target
            elif not tok.startswith(REDIRECTS):
                tokens.append(tok)
    except ValueError:
        pass  # an unclosed quote: judge the arguments read before it
    return tokens


def commit_skips_hooks(command: str) -> bool:
    """A `git commit` that would skip or redirect the pre-commit hooks (gitleaks, Ruff, ESLint,
    Prettier) or commit a secret file. A backstop for Claude's own commands, built to fail
    closed: what it can't read with certainty, it blocks."""
    command = command.replace("\\\r\n", "").replace("\\\n", "")  # line continuations
    if HOOKS_PATH_WRITE.search(command):
        return True
    spans = text_spans(command)
    code = code_only(command, spans)
    # Arguments are read with comments removed only: a quoted "--no-verify" is still a flag.
    no_comments = code_only(command, [s for s in spans if s[2] == "#"])
    shell_runs_text = bool(RUNS_TEXT.search(code))
    real_commit = False
    for m in GIT_COMMIT.finditer(command):
        inside = [s for s in spans if s[0] <= m.start() < s[1]]
        if inside:
            if any(kind == "#" for _, _, kind in inside):
                continue  # a comment
            if shell_runs_text:
                return True  # quoted text a shell may run: never parsed, always blocked
            if any(
                kind in ('"', "heredoc") and _expands(command[a:b]) for a, b, kind in inside
            ):
                return True  # inside `$(…)` or backticks it is a command, not a message
            continue  # a commit message
        real_commit = True
        if re.search(r"\s-c\s", m.group(0)) or HOOKS_PATH.search(m.group(0)):
            return True
        env_prefix = re.split(r"[;&|(\n]", code[: m.start()])[-1]
        if re.search(r"(?:^|\s)[A-Za-z_]\w*=", env_prefix):
            return True  # `SKIP=x git commit`, `GIT_CONFIG_COUNT=1 git commit`
        if _flags_skip_hooks(_args(no_comments[m.end() :])):
            return True
    return real_commit and bool(ENV_TOUCH.search(code))


def adds_risky(command: str) -> bool:
    """`git add` with -f/--force (stages ignored files such as .env) or of a secret path."""
    command = command.replace("\\\r\n", "").replace("\\\n", "")
    spans = text_spans(command)
    for m in GIT_ADD.finditer(command):
        if any(a <= m.start() < b for a, b, _ in spans):
            continue
        for t in _args(command[m.end() :]):
            if t == "--":
                continue
            if t.startswith("--"):
                name = t.split("=", 1)[0]
                if name.startswith("--fo") and "--force".startswith(name):
                    return True
            elif t.startswith("-") and len(t) > 1 and "f" in t[1:]:
                return True
            elif SECRET_PATH.search(t) or UNSAFE_CHARS & set(t) - {"*", "?", "["}:
                return True  # a secret, or an expansion that could name one
    return False


# ---------- the plain shape the commit allow rule is meant for (anything else asks) ----------

CREDENTIAL_NAME = re.compile(r"(?i)credential|secret|token|password|id_rsa|id_ed25519|\.netrc|\.npmrc")
SAFE_PATH = re.compile(r"^(?:[A-Za-z]:)?[\w./\\@+-]+$")  # no globs, expansions or `:(` magic
COMMIT_FLAGS = {"-q", "--quiet", "-a", "--all", "--amend", "--no-edit", "-v", "--verbose"}
COMMIT_VALUE = {"-m", "--message", "-F", "--file", "--fixup", "--squash", "-C", "--reuse-message"}
READ_ONLY_GIT = {"status", "log", "diff", "show"}
# The one message form with `$(`: a quoted heredoc, so nothing in the body is expanded.
STD_MESSAGE = re.compile(r"\$\(cat <<'(\w+)'\n(.*)\n\1\n\)", re.DOTALL)


def _safe_value(flag: str, value: str, after_cd: bool = False) -> bool:
    if flag in ("-m", "--message"):
        if "$(" not in value and "`" not in value:
            return True  # `$VAR` in a message only changes the message
        m = STD_MESSAGE.fullmatch(value)
        return bool(m) and not re.search(rf"(?m)^{re.escape(m[1])}$", m[2])
    if flag in ("-F", "--file"):  # a message file in the repo or the temp dir, nothing else
        path = value.replace("\\", "/")
        if ".." in path.split("/") or re.match(r"(?i)[a-z]:(?!/)", path):
            return False  # traversal, or a drive-relative `C:file`
        in_temp = bool(re.match(r"(?i)(?:[a-z]:)?/(?:users/[^/]+/appdata/local/temp|tmp)/", path))
        # relative = inside the repo, unless an earlier `cd` moved somewhere else
        in_repo = not after_cd and not re.match(r"(?i)(?:[a-z]:)?/", path)
        return (
            bool(SAFE_PATH.match(value)) and not value.startswith("-") and (in_temp or in_repo)
            and not SECRET_PATH.search(value) and not CREDENTIAL_NAME.search(path)
        )
    return bool(re.fullmatch(r"[\w^~.:/]+", value))  # a commit-ish


def _safe_segment(seg: list[str], after_cd: bool = False) -> bool:
    if len(seg) == 2 and seg[0] == "cd":
        return bool(SAFE_PATH.match(seg[1]))
    if len(seg) < 2 or seg[0] != "git":
        return False  # also `VAR=x git …` and `git -C dir …`: not plain
    sub, args = seg[1], seg[2:]
    if sub in READ_ONLY_GIT:
        return not any(UNSAFE_CHARS & set(a) for a in args)
    if sub == "add":
        return bool(args) and all(
            a in ("-A", "--all", "-u", "--update", "--")
            or (SAFE_PATH.match(a) and not a.startswith("-") and not SECRET_PATH.search(a))
            for a in args
        )
    if sub != "commit":
        return False
    i = 0
    while i < len(args):
        name, eq, value = args[i].partition("=") if args[i].startswith("--") else (args[i], "", "")
        if name in COMMIT_FLAGS and not eq:
            i += 1
        elif name in COMMIT_VALUE:
            if not eq:
                if i + 1 >= len(args):
                    return False
                value, i = args[i + 1], i + 1
            if not _safe_value(name, value, after_cd):
                return False
            i += 1
        else:
            return False  # any other flag or a pathspec: not plain
    return True


def plain_git_shape(command: str, powershell: bool = False) -> bool:
    """True when the command is only `cd`, `git add <paths>`, `git commit <known flags>` and
    read-only git steps, joined by `&&` or `;`. Only that shape may run under the allow rule;
    anything else asks, so a parser gap here can never make a command run unseen."""
    if "\r" in command:
        return False  # a carriage return may separate commands in the shell that runs it
    if powershell and ("`" in command or "$" in command or not command.isascii()):
        return False  # PowerShell escapes, expands and quotes (smart quotes) differently
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()\n")
    lex.whitespace = " \t\r"  # an unquoted newline separates commands, like `;`
    lex.whitespace_split = True
    lex.commenters = ""
    segments: list[list[str]] = [[]]
    try:
        for tok in lex:
            if tok and set(tok) <= set(";&|<>()\n"):  # punctuation merges: `&&\n` is one token
                if tok.replace("\n", "") not in ("", "&&", ";"):
                    return False  # pipes, redirections, subshells, background jobs
                segments.append([])
            else:
                segments[-1].append(tok)
    except ValueError:
        return False
    segments = [s for s in segments if s]
    return all(
        _safe_segment(s, after_cd=any(p[0] == "cd" for p in segments[:k]))
        for k, s in enumerate(segments)
    )


def ask(reason: str) -> None:
    """Turn an allowed command into a permission prompt (PreToolUse `ask`)."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}))


def run_gitleaks() -> None:
    if not shutil.which("gitleaks"):
        return
    attempts = (
        [
            "gitleaks",
            "git",
            "--staged",
            "--redact",
            "--no-banner",
            "--exit-code",
            str(LEAK_EXIT),
        ],
        [
            "gitleaks",
            "protect",
            "--staged",
            "--redact",
            "--no-banner",
            "--exit-code",
            str(LEAK_EXIT),
        ],
    )
    for args in attempts:
        try:
            result = subprocess.run(
                args, check=False, capture_output=True, text=True, timeout=60
            )
        except (OSError, subprocess.TimeoutExpired):
            return
        if result.returncode == 0:
            return
        if result.returncode == LEAK_EXIT:
            block(
                "gitleaks found possible secrets in the staged changes. Commit blocked.\n"
                + (result.stdout or result.stderr)[-2000:]
            )
        # Any other code: probably an unknown subcommand on this gitleaks version; try the next form.
    print("pre_bash hook: gitleaks could not run; commit not scanned.", file=sys.stderr)


def _split(args: str) -> list[str]:
    try:
        return shlex.split(args, posix=True)
    except ValueError:
        return args.split()


def current_branch(cwd: str | None) -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
            cwd=cwd,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    branch = result.stdout.strip()
    return branch if result.returncode == 0 and branch else None


def branches_in_command(command: str, cwd: str | None) -> list[str]:
    """Branches a `git push` or `gh pr create` in this command would publish."""
    branches: list[str] = []
    for match in GIT_PUSH.finditer(command):
        args = _split(match.group(1))
        if any(a in ("-d", "--delete", "--tags") or a.startswith(":") for a in args):
            continue  # deleting a remote branch or pushing tags is fine
        positional = [a for a in args if not a.startswith("-")]
        if len(positional) >= 2:
            for refspec in positional[1:]:
                src = refspec.lstrip("+").split(":", 1)[0]
                branches.append(src or "HEAD")
        else:
            branches.append("HEAD")
    for match in GH_PR_CREATE.finditer(command):
        args = _split(match.group(1))
        head = None
        for i, arg in enumerate(args):
            if arg in ("-H", "--head") and i + 1 < len(args):
                head = args[i + 1]
            elif arg.startswith("--head="):
                head = arg.split("=", 1)[1]
        branches.append(head.split(":")[-1] if head else "HEAD")
    resolved: list[str] = []
    for branch in branches:
        name = current_branch(cwd) if branch == "HEAD" else branch
        if name and name not in PROTECTED_BRANCHES and name not in resolved:
            resolved.append(name)
    return resolved


def merged_pr(branch: str, cwd: str | None) -> int | None:
    """Number of a merged PR whose head is `branch`, or None (also when gh can't answer)."""
    if not shutil.which("gh"):
        return None
    try:
        result = subprocess.run(
            [
                "gh",
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "merged",
                "--limit",
                "1",
                "--json",
                "number",
                "--jq",
                ".[0].number // empty",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
            cwd=cwd,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = result.stdout.strip()
    return int(out) if result.returncode == 0 and out.isdigit() else None


def check_merged_branches(
    command: str, cwd: str | None, lookup: MergedLookup = merged_pr
) -> None:
    for branch in branches_in_command(command, cwd):
        number = lookup(branch, cwd)
        if number is not None:
            block(
                f"Blocked: branch '{branch}' was already merged in PR #{number}. Rebase-merge "
                "put its commits on main with new SHAs, so pushing it again restores a stale "
                "branch and a new PR shows merged work as new (with conflicts). Delete the "
                f"local branch (git branch -D {branch}), pull main, and put any new work on "
                "a new branch."
            )


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not command:
        return
    cwd = payload.get("cwd") or None

    if SECRET_READ.search(command):
        block(
            "Blocked: this command reads a secret file (.env, *.pem or *.key). "
            "Secrets must not enter the transcript. Use .env.example for variable names."
        )

    if GH_MERGE.search(command):
        block("Blocked: Claude never merges PRs. Tell the user the PR is ready; they merge it by hand.")

    if GIT_COMMIT.search(command) and commit_skips_hooks(command) or HOOKS_PATH_WRITE.search(command):
        block(
            "Blocked: commits never skip the hooks (--no-verify, -n, SKIP= or GIT_* settings, "
            "git -c, core.hooksPath, commits inside text a shell runs, or an expansion in flag "
            "position; write flags literally) and never commit secret files. gitleaks and the "
            "linters run on every commit (security.md): fix the finding instead."
        )
    if GIT_ADD.search(command) and adds_risky(command):
        block(
            "Blocked: never `git add -f` and never stage .env, *.pem or *.key files (or a $VAR "
            "that could name one). Secrets stay out of git (security.md)."
        )
    if GIT_COMMIT.search(command):
        run_gitleaks()

    if GIT_PUSH.search(command) or GH_PR_CREATE.search(command):
        check_merged_branches(command, cwd)

    if (GIT_COMMIT.search(command) or GIT_ADD.search(command)) and not plain_git_shape(
        command, powershell=payload.get("tool_name") == "PowerShell"
    ):
        ask(
            "Not the plain git add/commit shape that runs without a prompt (cd, git add <paths>, "
            "git commit with known flags, joined by && or ;): confirm it."
        )


if __name__ == "__main__":
    main()
