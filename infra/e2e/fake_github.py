"""A stand-in for GitHub in the E2E stack (SCRUM-103). Standard library only.

It answers the calls ReleaseGuard makes to link an installation and to dispatch a deploy. It
checks no credentials and sends no webhooks: the test signs and posts ``workflow_run`` itself.
Unknown routes answer 404 and are logged.
"""

import itertools
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PORT = 9000
# Shared with frontend/e2e/support.ts.
INSTALLATION_ID = 424242
ACCOUNT_ID = 1001
ACCOUNT_LOGIN = "octo-e2e"

runs: dict[int, dict[str, Any]] = {}
run_ids = itertools.count(1000)

Reply = tuple[int, Any]
Handler = Callable[[re.Match[str], dict[str, Any]], Reply]


def account() -> dict[str, Any]:
    return {"id": ACCOUNT_ID, "login": ACCOUNT_LOGIN, "type": "User"}


def installation_token() -> dict[str, str]:
    expires_at = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    return {"token": "fake-installation-token", "expires_at": expires_at}


def dispatch(match: re.Match[str], body: dict[str, Any]) -> Reply:
    owner, repo, workflow = match["owner"], match["repo"], match["workflow"]
    run_id = next(run_ids)
    html_url = f"https://github.com/{owner}/{repo}/actions/runs/{run_id}"
    # Kept so that a later read of the run matches what ReleaseGuard expects of it.
    runs[run_id] = {
        "id": run_id,
        "status": "in_progress",
        "conclusion": None,
        "display_title": f"deploy-{body['inputs']['deployment_id']}",
        "path": f".github/workflows/{workflow}",
        "html_url": html_url,
    }
    return 200, {"workflow_run_id": run_id, "html_url": html_url}


def get_run(match: re.Match[str], body: dict[str, Any]) -> Reply:
    run = runs.get(int(match["run_id"]))
    return (200, run) if run else (404, {"message": "Not Found"})


REPO = r"/repos/(?P<owner>[^/]+)/(?P<repo>[^/]+)/actions"

ROUTES: list[tuple[str, str, Handler]] = [
    ("GET", r"/healthz", lambda m, b: (200, {"ok": True})),
    ("GET", r"/app", lambda m, b: (200, {"id": 12345, "slug": "releaseguard-e2e"})),
    (
        "POST",
        r"/login/oauth/access_token",
        lambda m, b: (200, {"access_token": "fake-user-token"}),
    ),
    ("DELETE", r"/applications/[^/]+/token", lambda m, b: (204, None)),
    ("GET", r"/user", lambda m, b: (200, account())),
    (
        "GET",
        r"/user/installations",
        lambda m, b: (
            200,
            {
                "total_count": 1,
                "installations": [
                    {"id": INSTALLATION_ID, "account": account(), "permissions": {}}
                ],
            },
        ),
    ),
    (
        "POST",
        r"/app/installations/\d+/access_tokens",
        lambda m, b: (201, installation_token()),
    ),
    (
        "GET",
        r"/installation/repositories",
        lambda m, b: (200, {"total_count": 0, "repositories": []}),
    ),
    ("POST", REPO + r"/workflows/(?P<workflow>[^/]+)/dispatches", dispatch),
    (
        "GET",
        REPO + r"/workflows/[^/]+/runs",
        lambda m, b: (200, {"total_count": 0, "workflow_runs": []}),
    ),
    ("GET", REPO + r"/runs/(?P<run_id>\d+)", get_run),
]


class FakeGitHub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def handle_request(self) -> None:
        # Always drain the body, or the next request on a kept-alive connection reads it.
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?", 1)[0]
        status, payload = 404, {"message": "Not Found"}
        for method, pattern, handler in ROUTES:
            match = re.fullmatch(pattern, path)
            if method == self.command and match:
                status, payload = handler(match, json.loads(raw) if raw else {})
                break
        else:
            print(f"fake-github: no route for {self.command} {path}", flush=True)

        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = handle_request


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), FakeGitHub).serve_forever()
