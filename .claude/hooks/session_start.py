"""SessionStart hook (startup, resume, clear, compact): put a half-done /bulk run back in context.

When the current branch has a plan saved by `task.py start --plan`, prints `task.py status`
(plan path, done | next | remaining) plus how to continue, so a new session, a resumed one or
an auto-compaction picks the run up without anyone re-explaining it. SessionStart stdout is
added to Claude's context. Prints nothing on other branches, and fails open on any error.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TASK = Path(__file__).resolve().parent.parent / "scripts" / "task.py"


def status(cwd: str) -> tuple[int, str]:
    res = subprocess.run(
        [sys.executable, str(TASK), "status"],
        capture_output=True, text=True, encoding="utf-8", cwd=cwd, timeout=20, check=False,
    )
    return res.returncode, (res.stdout + res.stderr).strip()


def main() -> int:
    try:
        sys.stdin.read()  # the hook payload; nothing in it is needed
    except (OSError, ValueError):
        pass
    try:
        rc, out = status(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    except (OSError, subprocess.SubprocessError):
        return 0
    if rc not in (0, 2) or not out:
        return 0  # no saved plan on this branch (or task.py failed): stay silent
    print("A /bulk run is in progress on this branch.\n" + out)
    if rc == 2:
        print("Do not build anything: tell the user the saved plan was edited.")
    else:
        print("Run `/bulk` to resume at `next` (one task-builder agent per Task). "
              "The saved plan is read-only: never edit it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
