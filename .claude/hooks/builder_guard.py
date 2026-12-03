"""PreToolUse hook (Read, Bash): the token budget of `task-builder` agents.

Only acts when the hook input's `agent_type` is `task-builder`; the main session and the
reviewers are never touched. A builder pays for every byte it reads on every later turn, and the
transcripts of Sprint 2 showed reading was 50-60% of a builder's cost (whole 900-line files
cat'ed, rules files cat'ed although they auto-load, edits written through `python - <<EOF`,
which skips post_edit.py). So, for a builder:

1. Read of a file over READ_MAX_LINES lines without `limit`, or with `limit` over RANGE_MAX:
   blocked (grep -n the symbol, then a ranged Read).
2. Bash that reads a file with cat/head/tail/less/more/nl/type/get-content: blocked for a file
   over SHELL_MAX_LINES lines, a rules file, a glob, or several files that together pass it;
   `sed -n A,Bp` spanning more than RANGE_MAX lines is blocked too. grep, rg, wc, ls, git and
   test output piped into tail pass.
3. Bash that writes a file (`cat >`, `tee`, a `>` redirect onto a source file, python writing
   files through -c or a heredoc): blocked; Edit/Write run the lint hook and keep UTF-8.

A budget guard, not a security gate: anything it can't parse is allowed (fail open).
Exit code 2 blocks the tool call and shows stderr to Claude.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

BUILDER = "task-builder"
READ_MAX_LINES = 300
RANGE_MAX = 250
SHELL_MAX_LINES = 120
READ_VERBS = {"cat", "type", "get-content", "gc", "less", "more", "head", "tail", "bat", "nl"}
SOURCE_EXT = {
    ".py", ".ts", ".tsx", ".js", ".mjs", ".md", ".json", ".yml", ".yaml", ".toml", ".sql",
    ".css", ".html", ".txt", ".ini", ".cfg",
}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".ico", ".ipynb"}

HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\s*\2\b", re.S)
PY_VERB = re.compile(r"^(?:python3?|py)(?:\.exe)?$", re.I)
PY_WRITE = re.compile(r"write_text|write_bytes|\.write\(|open\([^)]*['\"][wax]\+?['\"]")
REDIRECT = re.compile(r"(?<![0-9&])>>?\s*(['\"]?)([^\s'\";&|]+)\1")
SED_RANGE = re.compile(r"(\d+)\s*,\s*(\d+|\$)\s*p")
READ_FIX = (
    "Blocked (builder token budget): {why}. Find the lines with `grep -n \"<symbol>\" <file>`, "
    "then Read with offset/limit (limit <= " + str(RANGE_MAX) + "). The Read tool also loads "
    "the area's rules; never cat a rules file."
)
WRITE_FIX = (
    "Blocked (builder token budget): {why}. Edit files with the Edit or Write tool only: they "
    "run the post-edit lint hook and keep the file UTF-8."
)


def block(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(2)


def to_path(raw: str, cwd: str | None) -> Path:
    m = re.match(r"^/([a-zA-Z])/(.*)$", raw)  # Git Bash /d/x -> d:/x
    if m:
        raw = f"{m.group(1)}:/{m.group(2)}"
    p = Path(raw)
    if not p.is_absolute() and cwd:
        p = Path(cwd) / p
    return p


def line_count(path: Path) -> int | None:
    """Lines in a text file, or None when it isn't a readable file (then: allow)."""
    if path.suffix.lower() in BINARY_EXT:
        return None
    try:
        with path.open("rb") as fh:
            data = fh.read(8_000_000)
    except OSError:
        return None
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def is_rules_file(raw: str) -> bool:
    return bool(re.search(r"(^|[/\\])\.claude[/\\]rules[/\\][^/\\]+\.md$", raw))


def check_read(tool_input: dict[str, Any], cwd: str | None) -> str | None:
    raw = tool_input.get("file_path") or ""
    limit = tool_input.get("limit")
    if isinstance(limit, int) and limit > RANGE_MAX:
        return READ_FIX.format(why=f"limit {limit} is over {RANGE_MAX}")
    if limit:
        return None
    lines = line_count(to_path(raw, cwd)) if raw else None
    if lines is not None and lines > READ_MAX_LINES:
        return READ_FIX.format(why=f"{Path(raw).name} has {lines} lines; a whole read costs "
                               "that on every later turn")
    return None


def tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def strip_env_and_cd(toks: list[str]) -> list[str]:
    while toks and re.match(r"^\w+=", toks[0]):
        toks = toks[1:]
    return toks


def read_files(verb: str, args: list[str]) -> tuple[list[str], int | None]:
    """File arguments of a read verb, and the -n/-N line count of head/tail if given."""
    files: list[str] = []
    count: int | None = None
    skip = False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a.startswith("<") or a.startswith(">") or a in {"2>&1"}:
            break
        if verb in {"head", "tail"}:
            if a in {"-n", "-c"} and i + 1 < len(args):
                count = int(args[i + 1]) if args[i + 1].lstrip("+-").isdigit() else None
                skip = True
                continue
            m = re.match(r"^-n?(\d+)$", a)
            if m:
                count = int(m.group(1))
                continue
        if a.startswith("-"):
            continue
        files.append(a)
    return files, count


def check_shell_read(verb: str, args: list[str], cwd: str | None) -> str | None:
    files, count = read_files(verb, args)
    if not files:
        return None  # reads a pipe or a heredoc
    total = 0
    for raw in files:
        if is_rules_file(raw):
            return READ_FIX.format(why=f"{raw} is a rules file (rules auto-load)")
        if any(c in raw for c in "*?["):
            return READ_FIX.format(why=f"`{verb} {raw}` dumps every matching file")
        lines = line_count(to_path(raw, cwd))
        if lines is None:
            continue
        total += min(lines, count) if count is not None else lines
    if total > SHELL_MAX_LINES:
        return READ_FIX.format(why=f"`{verb}` would print about {total} lines")
    return None


def check_sed(args: list[str], cwd: str | None) -> str | None:
    if "-n" not in args and not any(a.startswith("-n") for a in args):
        return None
    span = 0
    file_lines: int | None = None
    for a in args:
        if not a.startswith("-") and not SED_RANGE.search(a):
            file_lines = line_count(to_path(a, cwd)) or file_lines
    for a in args:
        for lo, hi in SED_RANGE.findall(a):
            end = file_lines if hi == "$" else int(hi)
            if end is not None:
                span += max(0, end - int(lo) + 1)
    if span > RANGE_MAX:
        return READ_FIX.format(why=f"sed prints about {span} lines")
    return None


def check_writes(segment: str, toks: list[str], heredoc_bodies: list[str]) -> str | None:
    if not toks:
        return None
    verb = Path(toks[0]).name.lower()
    if PY_VERB.match(verb):
        if "-c" in toks:
            code = toks[toks.index("-c") + 1] if toks.index("-c") + 1 < len(toks) else ""
            if PY_WRITE.search(code):
                return WRITE_FIX.format(why="python -c writes a file")
        if "<<" in segment and any(PY_WRITE.search(b) for b in heredoc_bodies):
            return WRITE_FIX.format(why="a python heredoc writes a file")
    if verb == "tee" and any(not t.startswith("-") for t in toks[1:]):
        return WRITE_FIX.format(why="tee writes a file")
    for _, target in REDIRECT.findall(segment):
        if target.startswith("&") or target in {"/dev/null", "nul", "NUL"}:
            continue
        if Path(target).suffix.lower() in SOURCE_EXT:
            return WRITE_FIX.format(why=f"a shell redirect writes {target}")
    return None


def segments(command: str) -> list[str]:
    """Split on && || ; | and newlines outside quotes."""
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(command):
        c = command[i]
        if quote:
            buf.append(c)
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c in ";|\n" or command.startswith("&&", i):
            out.append("".join(buf))
            buf = []
            if command.startswith(("&&", "||"), i):
                i += 1
        else:
            buf.append(c)
        i += 1
    out.append("".join(buf))
    return out


def check_bash(command: str, cwd: str | None) -> str | None:
    bodies = [m.group(3) for m in HEREDOC.finditer(command)]
    flat = HEREDOC.sub(lambda m: m.group(0).split("\n", 1)[0], command)
    for segment in segments(flat):
        segment = segment.strip()
        if not segment:
            continue
        toks = strip_env_and_cd(tokens(segment))
        if not toks:
            continue
        if toks[0] == "cd":
            if len(toks) > 1:
                cwd = str(to_path(toks[1], cwd))
            continue
        message = check_writes(segment, toks, bodies)
        if message:
            return message
        verb = Path(toks[0]).name.lower()
        if verb in READ_VERBS:
            message = check_shell_read(verb, toks[1:], cwd)
        elif verb == "sed":
            message = check_sed(toks[1:], cwd)
        if message:
            return message
    return None


def decide(payload: dict[str, Any]) -> str | None:
    if payload.get("agent_type") != BUILDER:
        return None
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or None
    if payload.get("tool_name") == "Read":
        return check_read(tool_input, cwd)
    if payload.get("tool_name") == "Bash":
        return check_bash(tool_input.get("command") or "", cwd)
    return None


def main() -> None:
    try:
        payload = json.load(sys.stdin)
        message = decide(payload) if isinstance(payload, dict) else None
    except Exception:  # fail open: a budget guard must never wedge a builder
        return
    if message:
        block(message)


if __name__ == "__main__":
    main()
