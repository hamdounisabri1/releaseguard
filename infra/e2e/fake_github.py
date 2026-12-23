"""A stand-in for GitHub in the E2E stack (SCRUM-103). Standard library only.

It answers the calls ReleaseGuard makes to link an installation, to dispatch a deploy and to open
the setup pull request. It checks no credentials (only one repository's write token is refused, by
id) and sends no webhooks: the test signs and posts ``workflow_run`` itself. Unknown routes answer
404 and are logged.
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

# The setup pull request (SCRUM-137). The two repositories the wizard offers have ids above
# createApp's random range. The second one's write token is refused, as for an installation whose
# Admin has not accepted the new permissions.
WIZARD_REPOSITORIES = {
    2_100_000_001: "wizard-ok",
    2_100_000_002: "wizard-no-permission",
}
NO_PERMISSION_ID = 2_100_000_002
BASE = r"/repos/(?P<owner>[^/]+)/(?P<repo>[^/]+)"
SETUP_REF = "refs/heads/releaseguard/setup"
SHA = "a" * 40

setup_branches: set[str] = set()
pulls: dict[str, int] = {}  # repository name -> its open setup pull request
pull_numbers = itertools.count(1)


def mint_token(match: re.Match[str], body: dict[str, Any]) -> Reply:
    writes = body.get("permissions", {}).get("contents") == "write"
    if writes and NO_PERMISSION_ID in body.get("repository_ids", []):
        return 403, {"message": "Resource not accessible by integration"}
    return 201, installation_token()


def repository(repository_id: int) -> dict[str, Any]:
    name = WIZARD_REPOSITORIES[repository_id]
    return {
        "id": repository_id,
        "name": name,
        "full_name": f"{ACCOUNT_LOGIN}/{name}",
        "owner": {"login": ACCOUNT_LOGIN},
        "default_branch": "main",
        "private": False,
        "archived": False,
    }


def list_repositories(match: re.Match[str], body: dict[str, Any]) -> Reply:
    items = [repository(repository_id) for repository_id in WIZARD_REPOSITORIES]
    return 200, {"total_count": len(items), "repositories": items}


def get_repository(match: re.Match[str], body: dict[str, Any]) -> Reply:
    repository_id = int(match["id"])
    if repository_id not in WIZARD_REPOSITORIES:
        return 404, {"message": "Not Found"}
    return 200, repository(repository_id)


def get_setup_ref(match: re.Match[str], body: dict[str, Any]) -> Reply:
    if match["repo"] not in setup_branches:
        return 404, {"message": "Not Found"}
    return 200, {"object": {"sha": SHA}}


def create_ref(match: re.Match[str], body: dict[str, Any]) -> Reply:
    # Any other ref is refused, so a write outside the setup branch fails the test.
    if body.get("ref") != SETUP_REF:
        return 422, {"message": "Only the setup branch may be written"}
    setup_branches.add(match["repo"])
    return 201, {"object": {"sha": SHA}}


def pull(match: re.Match[str], number: int) -> dict[str, Any]:
    url = f"https://github.com/{match['owner']}/{match['repo']}/pull/{number}"
    return {"number": number, "html_url": url}


def list_pulls(match: re.Match[str], body: dict[str, Any]) -> Reply:
    number = pulls.get(match["repo"])
    return 200, [] if number is None else [pull(match, number)]


def open_pull(match: re.Match[str], body: dict[str, Any]) -> Reply:
    number = pulls.setdefault(match["repo"], next(pull_numbers))
    return 201, pull(match, number)


ROUTES: list[tuple[str, str, Handler]] = [
    ("POST", r"/app/installations/\d+/access_tokens", mint_token),
    ("GET", r"/installation/repositories", list_repositories),
    ("GET", r"/repositories/(?P<id>\d+)", get_repository),
    (
        "GET",
        r"/repositories/\d+/pulls/\d+",
        lambda m, b: (200, {"state": "open", "merged": False}),
    ),
    (
        "GET",
        BASE + r"/git/ref/heads/main",
        lambda m, b: (200, {"object": {"sha": SHA}}),
    ),
    ("GET", BASE + r"/git/ref/heads/releaseguard/setup", get_setup_ref),
    (
        "GET",
        BASE + r"/git/commits/[0-9a-f]+",
        lambda m, b: (200, {"tree": {"sha": SHA}}),
    ),
    ("POST", BASE + r"/git/trees", lambda m, b: (201, {"sha": SHA})),
    ("POST", BASE + r"/git/commits", lambda m, b: (201, {"sha": SHA})),
    ("POST", BASE + r"/git/refs", create_ref),
    (
        "PATCH",
        BASE + r"/git/refs/heads/releaseguard/setup",
        lambda m, b: (200, {"object": {"sha": SHA}}),
    ),
    (
        "PATCH",
        BASE + r"/git/refs/.+",
        lambda m, b: (422, {"message": "Only the setup branch"}),
    ),
    ("GET", BASE + r"/pulls", list_pulls),
    ("POST", BASE + r"/pulls", open_pull),
    (
        "PATCH",
        BASE + r"/pulls/(?P<number>\d+)",
        lambda m, b: (200, pull(m, int(m["number"]))),
    ),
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
