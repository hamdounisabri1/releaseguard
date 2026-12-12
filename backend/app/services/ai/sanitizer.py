"""Log sanitizer: everything sent to the AI provider goes through ``sanitize_log`` first.

Order matters and is fixed (``ai.md`` § Input safety, guide §12.3):

1. keep only the **last** ``MAX_INPUT_CHARS`` characters, which bounds the regex work on a
   huge log, minus the line the cut fell in (its secret could have lost the prefix the patterns
   need), and strip ANSI escape codes (they can split a secret in two);
2. **redact the whole text** (a private key spans many lines, so redaction never runs on an
   excerpt: a secret cut by the excerpt's edge would otherwise survive in part);
3. select the excerpt around the failed step;
4. cap the size at a line boundary.

Redaction is deliberately greedy: a false positive loses a word of context, a false negative
sends a secret to a third party. Nothing here logs the text or an exception message.
"""

import re
from dataclasses import dataclass

REDACTED = "[REDACTED]"
TRUNCATED_MARKER = "… [truncated]"

MAX_INPUT_CHARS = 1_000_000
DEFAULT_MAX_CHARS = 8_000
DEFAULT_CONTEXT = 20
DEFAULT_TAIL = 60

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")

_KEYWORDS = (
    r"(?:password|passwd|passphrase|pwd|secret|token|credentials?|private[_-]?key"
    r"|api[_-]?key|access[_-]?key|account[_-]?key"
    r"|(?<![A-Za-z])(?:pass|_auth)(?![A-Za-z]))"
)
# A value: already redacted, quoted with escaped quotes (JSON inside a string), double- or
# single-quoted (escaped quotes kept inside), or a word.
_QUOTED = (
    r"\\{1,8}\"(?:(?!\\{1,8}\")[^\n])*\\{1,8}\""
    r"|\"(?:[^\"\\\n]|\\.)*\""
    r"|'(?:[^'\\\n]|\\.)*'"
)
_VALUE = rf"(?:\[REDACTED\]|{_QUOTED}|\S+)"

# Each entry replaces its whole match, except where a named group keeps the prefix.
# PEM and PGP use five dashes, SSH2 four and a space.
_KEY_BEGIN = re.compile(r"-{4,5} ?BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)? ?-{4,5}")
# Where an unterminated key block stops: the excerpt needs the failure line.
_AFTER_OPEN_KEY = re.compile(r"##\[error\]|Error:|Traceback|Process completed with exit code")
# Key material that goes on after such a line: long base64 lines, on their own.
_MORE_KEY_LINES = re.compile(
    r"(?:\n[ \t]*(?:\d{4}-\d\d-\d\dT[\d:.]+Z[ \t]*)?[A-Za-z0-9+/=]{32,}[ \t]*(?=\n|\Z))+"
)
# The start of a key can be cut off by the input cap: base64 lines followed by the END line.
_ORPHAN_KEY_END = re.compile(r"-{4,5} ?END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)? ?-{4,5}")
# A line of key material: base64 of any length (the last one is short), a PGP checksum
# (``=abcd``), a blank line or a PEM/PGP header, after GitHub's optional timestamp prefix.
_KEY_LINE = re.compile(
    r"[ \t]*(?:\d{4}-\d\d-\d\dT[\d:.]+Z[ \t]*)?"
    r"(?:[A-Za-z0-9+/=]*|(?:Proc-Type|DEK-Info|Comment|Version):[^\n]*)[ \t]*"
)
_TOKENS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}"
    r"|sk-ant-[A-Za-z0-9_-]{16,}"
    r"|sk-[A-Za-z0-9_-]{32,}"
    r"|[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|glpat-[A-Za-z0-9_-]{20,}"
    r"|npm_[A-Za-z0-9]{30,}"
    r"|pypi-AgE[A-Za-z0-9_-]{20,}"
    r"|dckr_pat_[A-Za-z0-9_-]{20,}"
    r"|(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|hooks\.slack\.com/services/[A-Za-z0-9/_-]+"
    r"|whsec_[A-Za-z0-9+/=]{16,}"
    r"|(?<![A-Za-z0-9])SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"
    r"|LS0tLS1CRUdJT[A-Za-z0-9+/=]*"  # base64 of ``-----BEGIN`` (kubeconfig keys)
    r"|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{2,}\.eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]*"
)
# URL userinfo runs to the **last** ``@`` before whitespace (``_redact_url_userinfo``), so a
# password holding ``/`` or ``@``, however long, is taken whole.
# No word boundary: ``X_https://`` or ``1https://`` must still be found (bounded, so linear).
_URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,31}://")
_NON_SPACE_RUN = re.compile(r"\S*")
# ``-H "Authorization: <anything>"``: everything up to the quote that opened the header.
_QUOTED_AUTH_HEADER = re.compile(
    r"(?P<key>(?P<quote>[\"'])authorization[ \t]*:[ \t]*)(?:(?!(?P=quote))[^\n])+",
    re.IGNORECASE,
)
# Any other spelling: a quoted value, or whatever the scheme, the rest of its line.
_AUTH_HEADER = re.compile(
    rf"(?P<key>authorization(?:\\{{0,8}}[\"'])?[ \t]*[:=]"
    # The value may sit on the next line, unless that line is a failure marker.
    rf"(?>[ \t]*+(?:\n[ \t]*+(?!##\[|Error:|Traceback))?))(?!\[REDACTED\])"
    rf"(?:{_QUOTED}|[^\n]+)",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\b(?P<key>bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
# ``=``, ``:``, ``=>`` (Ruby, PHP, Perl) and ``:=`` (Go, Make) all separate a key from its value.
_ASSIGNMENT = re.compile(
    rf"(?P<key>{_KEYWORDS}[\w.-]{{0,40}}(?:\\{{0,8}}[\"'])?\s*(?:=>|:=|[:=])\s*)"
    # A value on the next line never starts at a failure marker: the excerpt needs it.
    rf"(?!(?<=\n)(?:##\[|Error:|Traceback)){_VALUE}",
    re.IGNORECASE,
)
# A command-line flag with a space: ``--password hunter2``, ``docker login --password X``.
_FLAG = re.compile(
    rf"(?P<key>(?<![\w-])--?{_KEYWORDS}[\w.-]{{0,40}}[ \t]+){_VALUE}",
    re.IGNORECASE,
)
# Signed-URL query values: ``sig=``, ``Signature=``, ``X-Amz-Signature=``.
_SIGNATURE = re.compile(r"(?P<key>(?<![A-Za-z])(?:sig|signature)=)[^&;,\s\"']+", re.IGNORECASE)
# ``curl -u user:pass``, ``docker login -p pass`` and ``mysql -ppass``: ``-u`` and ``-p`` only
# mean a secret there.
# The gap to the flag is bounded, so a line repeating the command stays linear.
_CURL_USER = re.compile(
    rf"(?P<key>\bcurl\b[^\n]{{0,500}}?[ \t](?:-[A-Za-z]{{0,8}}u|--user)[ \t=]*){_VALUE}"
)
_LOGIN_PASSWORD = re.compile(
    rf"(?P<key>\b(?:(?:docker|podman|skopeo|helm registry|az) login|mysql(?:dump|admin)?)\b"
    rf"[^\n]{{0,300}}?[ \t]-p[ \t=]*)"
    rf"{_VALUE}"
)
# Cookie headers (``curl -v`` prints them), ``SESSION_COOKIE=``, ``cookies={...}`` (one line),
# GitHub's mask command and passphrases (they hold spaces): the rest of the line goes.
_REST_OF_LINE = re.compile(
    r"(?P<key>(?:(?<![A-Za-z])(?:(?:set-)?cookies?|passphrase)[\"']?[ \t]*[:=][ \t]*"
    r"|::add-mask::))[^\n]*",
    re.IGNORECASE,
)
# The lookbehind keeps a long run of local-part characters linear (one attempt per run).
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)

_NEWLINE = re.compile(r"\r\n?|\n")

_ERROR_MARKERS = re.compile(
    r"##\[error\]|Error:|FAILED|Process completed with exit code|Traceback",
)


@dataclass(frozen=True)
class SanitizedLog:
    text: str
    truncated: bool


def _last_whole_lines(raw: str) -> str:
    """The last ``MAX_INPUT_CHARS`` characters, starting at a line boundary."""
    if len(raw) <= MAX_INPUT_CHARS:
        return raw
    tail = raw[-MAX_INPUT_CHARS:]
    newline = _NEWLINE.search(tail)
    return tail[newline.end() :] if newline else ""


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _redact_private_keys(text: str) -> str:
    """BEGIN to END. With no END, everything up to the next failure line goes: greedy, but a log
    that merely mentions the header keeps the line the analysis needs."""
    pieces: list[str] = []
    cursor = 0
    has_end = True
    for match in _KEY_BEGIN.finditer(text):
        if match.start() < cursor:
            continue
        end = _ORPHAN_KEY_END.search(text, match.end()) if has_end else None
        if end:
            stop = end.end()
        else:
            has_end = False  # none after this BEGIN, so none after a later one
            stop = _end_of_key_material(text, match.end())
        pieces.append(text[cursor : match.start()])
        pieces.append(REDACTED)
        cursor = stop
        if end is None:
            # Keep the failure line itself, but not key lines that carry on below it.
            after_failure = text.find("\n", cursor + 1)
            more = _MORE_KEY_LINES.match(text, after_failure) if after_failure != -1 else None
            if more:
                pieces.append(text[cursor:after_failure])
                pieces.append("\n" + REDACTED)
                cursor = more.end()
    pieces.append(text[cursor:])
    return "".join(pieces)


def _end_of_key_material(text: str, start: int) -> int:
    """The end of the line before the next failure line, or of the text."""
    marker = _AFTER_OPEN_KEY.search(text, start)
    if marker is None:
        return len(text)
    newline = text.rfind("\n", start, marker.start())
    return marker.start() if newline == -1 else newline


def _redact_orphan_key_tails(text: str) -> str:
    """An END line whose BEGIN was cut off: drop it and the base64 lines just above it."""
    pieces: list[str] = []
    cursor = 0
    for match in _ORPHAN_KEY_END.finditer(text):
        start = max(text.rfind("\n", cursor, match.start()) + 1, cursor)  # the END line's own start
        while start > cursor:
            previous = max(text.rfind("\n", cursor, start - 1) + 1, cursor)
            if not _KEY_LINE.fullmatch(text[previous : start - 1].rstrip("\r")):
                break
            start = previous
        pieces.append(text[cursor:start])
        pieces.append(REDACTED)
        cursor = match.end()
    pieces.append(text[cursor:])
    return "".join(pieces)


def _redact_url_userinfo(text: str) -> str:
    """``scheme://…@`` → ``scheme://[REDACTED]@``, up to the last ``@`` of the non-space run.

    Each run is scanned once (a later scheme inside it is skipped), so this stays linear.
    """
    pieces: list[str] = []
    cursor = 0
    scanned = 0
    for match in _URL_SCHEME.finditer(text):
        if match.start() < scanned:
            continue
        run = _NON_SPACE_RUN.match(text, match.end())
        run_end = run.end() if run else match.end()
        scanned = run_end
        at = text.rfind("@", match.end(), run_end)
        if at == -1:
            continue
        pieces.append(text[cursor : match.end()])
        pieces.append(REDACTED)
        cursor = at
    pieces.append(text[cursor:])
    return "".join(pieces)


def redact(text: str) -> str:
    """Replace every secret-looking value with ``[REDACTED]``. Idempotent."""
    text = _redact_private_keys(text)
    text = _redact_orphan_key_tails(text)
    text = _TOKENS.sub(REDACTED, text)
    text = _redact_url_userinfo(text)
    text = _REST_OF_LINE.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _QUOTED_AUTH_HEADER.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _AUTH_HEADER.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _BEARER.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _SIGNATURE.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _CURL_USER.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _LOGIN_PASSWORD.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _ASSIGNMENT.sub(lambda m: f"{m['key']}{REDACTED}", text)
    text = _FLAG.sub(lambda m: f"{m['key']}{REDACTED}", text)
    return _EMAIL.sub(REDACTED, text)


def _find_error(lines: list[str]) -> int | None:
    for index, line in enumerate(lines):
        if _ERROR_MARKERS.search(line):
            return index
    return None


def select_excerpt(
    lines: list[str], *, context: int = DEFAULT_CONTEXT, tail: int = DEFAULT_TAIL
) -> list[str]:
    """The first failure line plus ``context`` lines each side; with none, the last ``tail``."""
    index = _find_error(lines)
    if index is None:
        return lines[-tail:] if tail > 0 else []
    return lines[max(0, index - context) : index + context + 1]


def _cap(lines: list[str], max_chars: int, *, keep_end: bool) -> tuple[str, bool]:
    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined, False
    budget = max_chars - len(TRUNCATED_MARKER) - 1
    if budget <= 0:
        return TRUNCATED_MARKER[:max_chars], True
    kept: list[str] = []
    used = 0
    for line in reversed(lines) if keep_end else lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost > budget:
            break
        kept.append(line)
        used += cost
    if not kept:  # one line alone is over the budget: cut it
        line = lines[-1] if keep_end else lines[0]
        if keep_end:
            kept.append(line[-budget:])
        else:  # a window around the failure marker, which may sit at the end of the line
            marker = _ERROR_MARKERS.search(line)
            start = max(0, min(marker.start() - budget // 2, len(line) - budget)) if marker else 0
            kept.append(line[start : start + budget])
    if keep_end:
        kept.reverse()
        return "\n".join([TRUNCATED_MARKER, *kept]), True
    return "\n".join([*kept, TRUNCATED_MARKER]), True


def sanitize_log(
    raw: str, *, max_chars: int = DEFAULT_MAX_CHARS, context: int = DEFAULT_CONTEXT
) -> SanitizedLog:
    """Strip, redact, excerpt around the failure and cap: the only way logs reach a prompt."""
    text = strip_ansi(_last_whole_lines(raw)).replace("\r\n", "\n").replace("\r", "\n")
    lines = redact(text).split("\n")
    index = _find_error(lines)
    narrowed = False
    if index is None:
        chosen = select_excerpt(lines, context=context)
    else:
        window = max(context, 0)
        while True:  # a window bigger than the cap would push the failure line out: narrow it
            chosen = lines[max(0, index - window) : index + window + 1]
            if window == 0 or len("\n".join(chosen)) <= max_chars:
                break
            window //= 2
            narrowed = True
    result, truncated = _cap(chosen, max_chars, keep_end=index is None)
    return SanitizedLog(text=result, truncated=truncated or narrowed)
