"""The GitHub App client (SCRUM-44): App JWT, cached installation tokens, error classes and
bounded retries, against ``respx`` routes.
"""

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
import respx

from app.core.config import Settings
from app.models.enums import PullRequestState
from app.services.github_client import (
    API_VERSION,
    PULL_REQUEST_READ_PERMISSIONS,
    SETUP_PR_PERMISSIONS,
    TOKEN_REFRESH_MARGIN_SECONDS,
    GitHubAmbiguousError,
    GitHubAppClient,
    GitHubNeedsPermissionError,
    GitHubPermanentError,
    GitHubRepositoryNotInInstallationError,
    GitHubTransientError,
    OpenedPullRequest,
    SetupBranchRefusedError,
    SetupFile,
)
from app.services.integration_service import InstallationInfo, VerificationRefused
from tests.github_fakes import (
    API,
    APP_ID,
    CLIENT_ID,
    CLIENT_SECRET,
    INSTALLATION_TOKEN,
    USER_TOKEN,
    make_client,
    private_key_pem,
    public_key,
    repo_json,
    run_json,
    token_route,
)

INSTALLATION = 77


def test_the_app_jwt_is_short_lived_and_names_the_app() -> None:
    token = make_client(clock=lambda: 1_000_000.0).app_jwt()
    claims = jwt.decode(token, public_key(), algorithms=["RS256"], options={"verify_exp": False})
    assert claims["iss"] == str(APP_ID)
    assert claims["exp"] - claims["iat"] <= 600
    assert claims["iat"] < 1_000_000


async def test_an_installation_token_needs_an_explicit_permission_set() -> None:
    with pytest.raises(ValueError):
        await make_client().installation_token(INSTALLATION, {})


async def test_installation_tokens_are_cached_until_shortly_before_expiry(
    gh: respx.MockRouter,
) -> None:
    now = [datetime.now(UTC).timestamp()]
    client = make_client(clock=lambda: now[0])
    route = token_route(gh, INSTALLATION)

    assert await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS) == INSTALLATION_TOKEN
    assert await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS) == INSTALLATION_TOKEN
    assert route.call_count == 1
    assert route.calls[0].request.headers["Authorization"].startswith("Bearer ey")
    assert route.calls[0].request.headers["X-GitHub-Api-Version"] == API_VERSION

    now[0] += 3600 - TOKEN_REFRESH_MARGIN_SECONDS + 1
    await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS)
    assert route.call_count == 2


async def test_a_transient_error_is_retried_in_place(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = gh.get("/repos/octo/repo/actions/runs/5").mock(
        side_effect=[httpx.Response(502), httpx.Response(200, json=run_json(5, "deploy-x"))]
    )

    run = await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=5)

    assert run is not None and run.id == 5
    assert route.call_count == 2
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {INSTALLATION_TOKEN}"


async def test_retries_are_bounded(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = gh.get("/repos/octo/repo/actions/runs/5").mock(return_value=httpx.Response(503))

    with pytest.raises(GitHubTransientError):
        await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=5)
    assert route.call_count == 3


async def test_a_network_error_is_transient(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/repos/octo/repo/actions/runs/5").mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(GitHubTransientError):
        await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=5)


async def test_ping_is_one_app_authenticated_call_that_answers_none(gh: respx.MockRouter) -> None:
    route = gh.get("/app").mock(return_value=httpx.Response(200, json={"id": APP_ID}))

    assert await make_client().ping() is None

    assert route.call_count == 1
    assert route.calls[0].request.headers["authorization"].startswith("Bearer ")


@pytest.mark.parametrize("status", [401, 403, 503])
async def test_ping_answers_a_reason_code_and_never_retries(
    gh: respx.MockRouter, status: int
) -> None:
    route = gh.get("/app").mock(return_value=httpx.Response(status, json={"message": "ghs_x"}))

    assert await make_client().ping() == f"http_{status}"

    assert route.call_count == 1


async def test_ping_tells_a_timeout_from_another_network_error(gh: respx.MockRouter) -> None:
    gh.get("/app").mock(side_effect=httpx.ReadTimeout("slow"))
    assert await make_client().ping() == "timeout"

    gh.get("/app").mock(side_effect=httpx.ConnectError("refused"))
    assert await make_client().ping() == "network"


async def test_a_rate_limit_is_transient_and_other_refusals_are_permanent(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/repos/octo/repo/actions/runs/1").mock(
        return_value=httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
    )
    gh.get("/repos/octo/repo/actions/runs/2").mock(return_value=httpx.Response(403))
    client = make_client()

    with pytest.raises(GitHubTransientError):
        await client.get_run(INSTALLATION, owner="octo", repo="repo", run_id=1)
    with pytest.raises(GitHubPermanentError) as caught:
        await client.get_run(INSTALLATION, owner="octo", repo="repo", run_id=2)
    assert caught.value.status == 403


async def test_an_unknown_run_is_none(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/repos/octo/repo/actions/runs/9").mock(return_value=httpx.Response(404))
    assert await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=9) is None


async def test_errors_never_carry_the_response_body(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/repos/octo/repo/actions/runs/3").mock(
        return_value=httpx.Response(401, text="Bad credentials ghs_leaky")
    )
    with pytest.raises(GitHubPermanentError) as caught:
        await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=3)
    assert "ghs_leaky" not in str(caught.value)


async def test_dispatch_sends_ref_and_inputs_and_returns_the_run(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        return_value=httpx.Response(
            200,
            json={
                "workflow_run_id": 31,
                "run_url": f"{API}/repos/octo/repo/actions/runs/31",
                "html_url": "https://github.com/octo/repo/actions/runs/31",
            },
        )
    )

    run = await make_client().dispatch_workflow(
        INSTALLATION,
        owner="octo",
        repo="repo",
        workflow_file="deploy.yml",
        ref="main",
        inputs={"deployment_id": "d1"},
    )

    assert (run.workflow_run_id, run.html_url) == (
        31,
        "https://github.com/octo/repo/actions/runs/31",
    )
    assert json.loads(route.calls[0].request.content) == {
        "ref": "main",
        "inputs": {"deployment_id": "d1"},
    }


async def test_a_failed_dispatch_is_never_retried_in_place(gh: respx.MockRouter) -> None:
    """A 502 may still have started the run: the job's next attempt looks it up instead."""
    token_route(gh, INSTALLATION)
    route = gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        return_value=httpx.Response(502)
    )
    with pytest.raises(GitHubTransientError):
        await make_client().dispatch_workflow(
            INSTALLATION,
            owner="octo",
            repo="repo",
            workflow_file="deploy.yml",
            ref="main",
            inputs={},
        )
    assert route.call_count == 1


async def test_a_dispatch_without_run_details_is_transient(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        return_value=httpx.Response(204)
    )
    with pytest.raises(GitHubTransientError):
        await make_client().dispatch_workflow(
            INSTALLATION,
            owner="octo",
            repo="repo",
            workflow_file="deploy.yml",
            ref="main",
            inputs={},
        )


async def test_stored_path_segments_are_encoded(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = gh.get(url__regex=r".*/actions/runs/7$").mock(return_value=httpx.Response(404))
    await make_client().get_run(INSTALLATION, owner="octo", repo="../../orgs/x", run_id=7)
    assert "/repos/octo/..%2F..%2Forgs%2Fx/actions/runs/7" in str(route.calls[0].request.url)


async def test_find_run_by_title_matches_the_run_name(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = gh.get("/repos/octo/repo/actions/workflows/deploy.yml/runs").mock(
        return_value=httpx.Response(
            200,
            json={
                "workflow_runs": [
                    run_json(1, "deploy-other"),
                    run_json(3, "deploy-mine", head_branch="evil"),
                    run_json(4, "deploy-mine", path=".github/workflows/other.yml"),
                    run_json(5, "deploy-mine", event="push"),
                    run_json(2, "deploy-mine"),
                ]
            },
        )
    )
    since = datetime(2026, 11, 30, 10, 0, tzinfo=UTC) + timedelta(hours=1)

    run = await make_client().find_run_by_title(
        INSTALLATION,
        owner="octo",
        repo="repo",
        workflow_file="deploy.yml",
        workflow_path=".github/workflows/deploy.yml",
        ref="main",
        title="deploy-mine",
        created_after=since,
    )

    assert run is not None and run.id == 2
    params = route.calls[0].request.url.params
    assert params["event"] == "workflow_dispatch"
    assert params["created"] == ">=2026-11-30T11:00:00Z"


# --- Installation ownership (SCRUM-113) -----------------------------------------------------


USER_ID = 501


def _installation(
    installation_id: int, login: str = "octo", *, kind: str = "User", account_id: int = USER_ID
) -> dict[str, object]:
    return {
        "id": installation_id,
        "account": {"login": login, "id": account_id, "type": kind},
        "permissions": {"actions": "write", "contents": "read"},
    }


def _repos(*admin: bool, total: int | None = None) -> httpx.Response:
    repositories = [
        {"id": i, "full_name": f"acme/r{i}", "permissions": {"admin": a, "push": True}}
        for i, a in enumerate(admin)
    ]
    count = len(repositories) if total is None else total
    return httpx.Response(200, json={"total_count": count, "repositories": repositories})


def _org_routes(
    gh: respx.MockRouter, user_view: httpx.Response, covered: int
) -> tuple[respx.Route, respx.Route]:
    """An organization's installation 77: the user's view of its repositories, and how many it
    covers (read with an installation token).
    """
    gh.get("/user/installations").mock(
        return_value=httpx.Response(
            200,
            json={
                "total_count": 1,
                "installations": [_installation(77, "acme", kind="Organization", account_id=9)],
            },
        )
    )
    user_repos = gh.get("/user/installations/77/repositories").mock(return_value=user_view)
    token_route(gh, 77)
    covered_route = gh.get("/installation/repositories").mock(
        return_value=httpx.Response(200, json={"total_count": covered, "repositories": []})
    )
    return user_repos, covered_route


def _ownership_routes(
    gh: respx.MockRouter,
    *,
    exchange: httpx.Response | None = None,
    pages: list[httpx.Response] | None = None,
) -> tuple[respx.Route, respx.Route, respx.Route]:
    exchange_route = gh.post("/login/oauth/access_token").mock(
        return_value=exchange
        or httpx.Response(200, json={"access_token": USER_TOKEN, "token_type": "bearer"})
    )
    list_route = gh.get("/user/installations").mock(
        side_effect=pages
        or [httpx.Response(200, json={"total_count": 1, "installations": [_installation(77)]})]
    )
    revoke_route = gh.delete(f"/applications/{CLIENT_ID}/token").mock(
        return_value=httpx.Response(204)
    )
    gh.get("/user").mock(return_value=httpx.Response(200, json={"id": USER_ID, "login": "octo"}))
    return exchange_route, list_route, revoke_route


async def test_an_installation_the_user_can_access_is_confirmed_and_the_token_revoked(
    gh: respx.MockRouter,
) -> None:
    exchange, listing, revoke = _ownership_routes(gh)

    result = await make_client().verify_user_installation("the-code", 77)

    assert isinstance(result, InstallationInfo)
    assert result.account_login == "octo"
    assert dict(result.permissions) == {"actions": "write", "contents": "read"}
    sent = json.loads(exchange.calls[0].request.content)
    assert sent == {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "code": "the-code"}
    assert exchange.calls[0].request.headers["Accept"] == "application/json"
    assert "Authorization" not in exchange.calls[0].request.headers
    assert listing.calls[0].request.headers["Authorization"] == f"Bearer {USER_TOKEN}"
    assert listing.calls[0].request.url.params["per_page"] == "100"
    # Revoked with the client's Basic credentials, never the user token as a bearer.
    revoke_request = revoke.calls[0].request
    basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert revoke_request.headers["Authorization"] == f"Basic {basic}"
    assert json.loads(revoke_request.content) == {"access_token": USER_TOKEN}
    assert USER_TOKEN not in repr(result)
    # Exchange, list, /user, revoke: no installation token for a personal account.
    assert gh.calls.call_count == 4


async def test_an_installation_on_a_later_page_is_found(gh: respx.MockRouter) -> None:
    first = [_installation(i) for i in range(1000, 1100)]
    _, listing, _ = _ownership_routes(
        gh,
        pages=[
            httpx.Response(200, json={"total_count": 101, "installations": first}),
            httpx.Response(200, json={"total_count": 101, "installations": [_installation(77)]}),
        ],
    )

    result = await make_client().verify_user_installation("the-code", 77)

    assert isinstance(result, InstallationInfo)
    assert [call.request.url.params["page"] for call in listing.calls] == ["1", "2"]


async def test_a_personal_installation_of_another_user_is_refused(gh: respx.MockRouter) -> None:
    # Listed for this user (they collaborate on one of its repositories), but not theirs.
    _, _, revoke = _ownership_routes(
        gh,
        pages=[
            httpx.Response(
                200, json={"total_count": 1, "installations": [_installation(77, account_id=7)]}
            )
        ],
    )

    result = await make_client().verify_user_installation("the-code", 77)

    assert result is VerificationRefused.NOT_INSTALLATION_ADMIN
    assert revoke.called


async def test_an_org_installation_is_confirmed_for_an_admin_of_every_repository(
    gh: respx.MockRouter,
) -> None:
    _ownership_routes(gh)
    user_repos, covered = _org_routes(gh, _repos(True, True), covered=2)
    client = make_client()

    result = await client.verify_user_installation("the-code", 77)

    assert isinstance(result, InstallationInfo) and result.account_login == "acme"
    assert user_repos.calls[0].request.headers["Authorization"] == f"Bearer {USER_TOKEN}"
    assert covered.calls[0].request.headers["Authorization"] == f"Bearer {INSTALLATION_TOKEN}"


@pytest.mark.parametrize(
    ("user_view", "covered"),
    [
        (_repos(True, False), 2),  # write but not admin on one repository
        (_repos(True), 2),  # can't even see one of the covered repositories
        (_repos(), 0),
    ],
)
async def test_an_org_installation_is_refused_unless_the_user_administers_all_of_it(
    gh: respx.MockRouter, user_view: httpx.Response, covered: int
) -> None:
    _ownership_routes(gh)
    _org_routes(gh, user_view, covered)
    client = make_client()

    result = await client.verify_user_installation("the-code", 77)

    assert result is VerificationRefused.NOT_INSTALLATION_ADMIN
    # The refused installation's token isn't kept, whatever its permission set.
    assert not [key for key in client._tokens if key[0] == 77]


async def test_an_installation_the_user_cant_access_is_refused(gh: respx.MockRouter) -> None:
    # Someone else's installation of our App: GitHub knows it, but not for this user.
    _, _, revoke = _ownership_routes(
        gh,
        pages=[
            httpx.Response(200, json={"total_count": 1, "installations": [_installation(5)]}),
        ],
    )

    result = await make_client().verify_user_installation("the-code", 77)

    assert result is VerificationRefused.NOT_IN_USER_INSTALLATIONS
    assert revoke.called


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"error": "bad_verification_code"}),
        httpx.Response(200, json={"error": "incorrect_client_credentials"}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="not json"),
        httpx.Response(401),
        httpx.Response(404),
    ],
)
async def test_a_refused_code_exchange_is_refused_without_a_token(
    gh: respx.MockRouter, answer: httpx.Response
) -> None:
    _, listing, revoke = _ownership_routes(gh, exchange=answer)

    result = await make_client().verify_user_installation("the-code", 77)

    assert result is VerificationRefused.CODE_EXCHANGE_FAILED
    assert not listing.called and not revoke.called


async def test_an_ambiguous_code_exchange_is_not_resent(gh: respx.MockRouter) -> None:
    # The code is single use: a 5xx may have consumed it, so the client doesn't send it again.
    exchange, _, _ = _ownership_routes(gh, exchange=httpx.Response(502))

    with pytest.raises(GitHubAmbiguousError):
        await make_client().verify_user_installation("the-code", 77)
    assert exchange.call_count == 1


@pytest.mark.parametrize(
    "pages",
    [
        [httpx.Response(503)] * 3,  # GitHub down after the exchange
        [httpx.Response(200, text="<html>proxy error</html>")],
        [httpx.Response(200, json={"total_count": 1, "installations": [{"id": 77}]})],
    ],
)
async def test_after_the_exchange_a_failure_ends_the_check_and_still_revokes(
    gh: respx.MockRouter, pages: list[httpx.Response]
) -> None:
    # The code is spent, so nothing is raised for a retry that could only fail its exchange.
    exchange, _, revoke = _ownership_routes(gh, pages=pages)

    result = await make_client().verify_user_installation("the-code", 77)

    assert result is VerificationRefused.GITHUB_UNREACHABLE
    assert exchange.call_count == 1
    assert revoke.called


async def test_a_refused_list_is_refused_and_a_failed_revoke_doesnt_matter(
    gh: respx.MockRouter,
) -> None:
    _, _, revoke = _ownership_routes(gh, pages=[httpx.Response(403)])
    revoke.mock(return_value=httpx.Response(422))

    result = await make_client().verify_user_installation("the-code", 77)

    assert result is VerificationRefused.NOT_IN_USER_INSTALLATIONS


async def test_ownership_checks_need_the_oauth_client() -> None:
    client = make_client(client_id=None, client_secret=None)
    assert not client.can_verify_users
    with pytest.raises(RuntimeError):
        await client.verify_user_installation("the-code", 77)


def test_the_client_is_off_until_the_app_is_configured() -> None:
    # Explicit values: a developer's .env may configure the App.
    settings = Settings(
        site_origin="http://testserver",
        database_url="postgresql://x",
        github_app_id=None,
        github_app_private_key_path=None,
    )
    assert GitHubAppClient.from_settings(settings) is None
    blank = Settings(
        site_origin="http://testserver",
        database_url="postgresql://x",
        github_app_id="",  # type: ignore[arg-type]
        github_app_private_key_path=" ",
    )
    assert blank.github_app_id is None and blank.github_app_private_key_path is None


def test_an_unreadable_key_file_leaves_the_client_off(tmp_path: Path) -> None:
    settings = Settings(
        site_origin="http://testserver",
        database_url="postgresql://x",
        github_app_id=1,
        github_app_private_key_path=str(tmp_path / "missing.pem"),
    )
    assert GitHubAppClient.from_settings(settings) is None
    key = tmp_path / "app.pem"
    key.write_text(private_key_pem(), encoding="utf-8")
    configured = settings.model_copy(update={"github_app_private_key_path": str(key)})
    assert GitHubAppClient.from_settings(configured) is not None


def test_the_worker_runs_github_jobs_only_with_a_configured_app() -> None:
    from app.schemas.jobs import JobKind
    from app.worker.registry import build_registry

    settings = Settings(site_origin="http://testserver", database_url="postgresql://x")
    # Jobs that need no GitHub access (verification, scheduled health checks) always run.
    # The manifest conversion talks to GitHub with no App token, so it runs without an App too.
    assert set(build_registry(settings, None)) == {
        JobKind.VERIFY_DEPLOYMENT,
        JobKind.HEALTH_CHECK,
        JobKind.CONVERT_GITHUB_APP_MANIFEST,
    }
    # Without the OAuth client, installation checks wait (they can't prove ownership).
    assert JobKind.VERIFY_GITHUB_INSTALLATION not in build_registry(
        settings, make_client(client_secret=None)
    )
    assert set(build_registry(settings, make_client())) == {
        JobKind.VERIFY_DEPLOYMENT,
        JobKind.HEALTH_CHECK,
        JobKind.CONVERT_GITHUB_APP_MANIFEST,
        JobKind.VERIFY_GITHUB_INSTALLATION,
        JobKind.SYNC_GITHUB_REPOSITORIES,
        JobKind.OPEN_SETUP_PR,
        JobKind.REFRESH_SETUP_PR,
        JobKind.DISPATCH_DEPLOYMENT,
        JobKind.RECONCILE_RUN,
    }


async def test_a_dispatch_is_retried_in_place_only_when_it_was_never_sent(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    route = gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        side_effect=[
            httpx.ConnectError("refused"),
            httpx.Response(429),
            httpx.Response(
                200,
                json={"workflow_run_id": 1, "run_url": "u", "html_url": "https://github.com/r"},
            ),
        ]
    )
    run = await make_client().dispatch_workflow(
        INSTALLATION, owner="octo", repo="repo", workflow_file="deploy.yml", ref="main", inputs={}
    )
    assert run.workflow_run_id == 1
    assert route.call_count == 3


@pytest.mark.parametrize(
    "outcome",
    [httpx.Response(502), httpx.ReadTimeout("slow"), httpx.Response(204)],
    ids=["5xx", "read-timeout", "no-run-details"],
)
async def test_a_dispatch_that_may_have_reached_github_is_ambiguous(
    gh: respx.MockRouter, outcome: httpx.Response | Exception
) -> None:
    token_route(gh, INSTALLATION)
    route = gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        side_effect=[outcome]
    )
    with pytest.raises(GitHubAmbiguousError):
        await make_client().dispatch_workflow(
            INSTALLATION,
            owner="octo",
            repo="repo",
            workflow_file="deploy.yml",
            ref="main",
            inputs={},
        )
    assert route.call_count == 1


async def test_a_refused_installation_token_is_not_a_missing_run(gh: respx.MockRouter) -> None:
    gh.post(f"/app/installations/{INSTALLATION}/access_tokens").mock(
        return_value=httpx.Response(404)
    )
    with pytest.raises(GitHubPermanentError):
        await make_client().get_run(INSTALLATION, owner="octo", repo="repo", run_id=1)


# --- Repository listing (SCRUM-114) ----------------------------------------------------------


def _repository_pages(gh: respx.MockRouter, total: int) -> respx.Route:
    def answer(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        first = (page - 1) * 100 + 1
        numbers = range(first, min(first + 100, total + 1))
        return httpx.Response(
            200, json={"total_count": total, "repositories": [repo_json(n) for n in numbers]}
        )

    return gh.get("/installation/repositories").mock(side_effect=answer)


async def test_every_page_of_the_installations_repositories_is_read(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    route = _repository_pages(gh, 230)

    repositories = await make_client().list_installation_repositories(INSTALLATION)

    assert [r.github_repository_id for r in repositories] == list(range(1, 231))
    assert [call.request.url.params["page"] for call in route.calls] == ["1", "2", "3"]
    assert route.calls[0].request.url.params["per_page"] == "100"
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {INSTALLATION_TOKEN}"
    first = repositories[0]
    assert (first.owner, first.name, first.default_branch) == ("octo", "repo-1", "main")
    assert (first.private, first.archived) == (False, False)


async def test_a_full_last_page_is_not_followed_by_another_request(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    route = _repository_pages(gh, 200)

    assert len(await make_client().list_installation_repositories(INSTALLATION)) == 200
    assert route.call_count == 2


async def test_an_installation_without_repositories_is_an_empty_list(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    _repository_pages(gh, 0)
    assert await make_client().list_installation_repositories(INSTALLATION) == []


async def test_private_and_archived_flags_are_kept(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(
        return_value=httpx.Response(
            200,
            json={
                "total_count": 1,
                "repositories": [repo_json(5, private=True, archived=True, default_branch="trunk")],
            },
        )
    )
    (repository,) = await make_client().list_installation_repositories(INSTALLATION)
    assert (repository.private, repository.archived, repository.default_branch) == (
        True,
        True,
        "trunk",
    )


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_a_refused_listing_is_permanent_and_carries_no_body(
    gh: respx.MockRouter, status: int
) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(
        return_value=httpx.Response(status, text="denied ghs_leaky")
    )

    with pytest.raises(GitHubPermanentError) as caught:
        await make_client().list_installation_repositories(INSTALLATION)

    assert caught.value.status == status
    assert "ghs_leaky" not in str(caught.value) and INSTALLATION_TOKEN not in str(caught.value)


async def test_a_401_drops_the_cached_installation_token(gh: respx.MockRouter) -> None:
    tokens = token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(return_value=httpx.Response(401))
    client = make_client()

    with pytest.raises(GitHubPermanentError):
        await client.list_installation_repositories(INSTALLATION)
    with pytest.raises(GitHubPermanentError):
        await client.list_installation_repositories(INSTALLATION)

    assert tokens.call_count == 2  # the second call asked for a new token


async def test_a_timeout_listing_repositories_is_transient(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(side_effect=httpx.ReadTimeout("slow"))

    with pytest.raises(GitHubTransientError) as caught:
        await make_client().list_installation_repositories(INSTALLATION)

    assert INSTALLATION_TOKEN not in str(caught.value)


async def test_the_page_cap_is_enforced_instead_of_returning_a_partial_list(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    route = _repository_pages(gh, 6000)  # 60 pages, more than the 50 it will read

    with pytest.raises(GitHubPermanentError):
        await make_client().list_installation_repositories(INSTALLATION)

    assert route.call_count == 50


async def test_a_malformed_listing_is_refused_not_stored_partly(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(
        return_value=httpx.Response(
            200, json={"total_count": 2, "repositories": [repo_json(1), {"id": 2}]}
        )
    )
    with pytest.raises(GitHubPermanentError):
        await make_client().list_installation_repositories(INSTALLATION)


def _pages(gh: respx.MockRouter, total: int, pages: list[list[dict[str, object]]]) -> respx.Route:
    """The listing, page by page: ``pages[n - 1]`` is what page ``n`` answers."""

    def answer(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        items = pages[page - 1] if page <= len(pages) else []
        return httpx.Response(200, json={"total_count": total, "repositories": items})

    return gh.get("/installation/repositories").mock(side_effect=answer)


def _numbers(first: int, last: int) -> list[dict[str, object]]:
    return [repo_json(n) for n in range(first, last + 1)]


async def test_a_short_page_before_total_count_is_transient_not_partial(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    # total_count 250, but page 3 holds 49: the listing shifted while we paged.
    _pages(gh, 250, [_numbers(1, 100), _numbers(101, 200), _numbers(201, 249)])

    with pytest.raises(GitHubTransientError):
        await make_client().list_installation_repositories(INSTALLATION)


async def test_more_repositories_than_total_count_is_transient(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    _pages(gh, 150, [_numbers(1, 100), _numbers(101, 160)])

    with pytest.raises(GitHubTransientError):
        await make_client().list_installation_repositories(INSTALLATION)


async def test_a_repository_listed_twice_is_transient(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    _pages(gh, 150, [_numbers(1, 100), _numbers(100, 149)])  # 100 on both pages

    with pytest.raises(GitHubTransientError):
        await make_client().list_installation_repositories(INSTALLATION)


@pytest.mark.parametrize("missing", ["default_branch", "private", "archived", "name", "owner"])
async def test_an_item_missing_a_field_is_malformed_never_defaulted(
    gh: respx.MockRouter, missing: str
) -> None:
    token_route(gh, INSTALLATION)
    item = repo_json(1)
    del item[missing]
    _pages(gh, 1, [[item]])

    with pytest.raises(GitHubPermanentError):
        await make_client().list_installation_repositories(INSTALLATION)


async def test_an_empty_default_branch_is_malformed(gh: respx.MockRouter) -> None:
    token_route(gh, INSTALLATION)
    _pages(gh, 1, [[repo_json(1, default_branch="")]])

    with pytest.raises(GitHubPermanentError):
        await make_client().list_installation_repositories(INSTALLATION)


# --- Least-privilege installation tokens --------------------------------------------------------

DISPATCH_PERMISSIONS = {"actions": "write", "metadata": "read"}


def _token_bodies(route: respx.Route) -> list[dict[str, object]]:
    return [json.loads(call.request.content) for call in route.calls]


async def test_dispatch_asks_for_actions_write_and_metadata_read_only(
    gh: respx.MockRouter,
) -> None:
    tokens = token_route(gh, INSTALLATION)
    gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        return_value=httpx.Response(
            200, json={"workflow_run_id": 1, "html_url": "https://github.com/octo/repo/actions/1"}
        )
    )

    await make_client().dispatch_workflow(
        INSTALLATION, owner="octo", repo="repo", workflow_file="deploy.yml", ref="main", inputs={}
    )

    assert _token_bodies(tokens) == [{"permissions": DISPATCH_PERMISSIONS}]


async def test_run_lookups_use_the_same_narrow_token_as_dispatch(gh: respx.MockRouter) -> None:
    tokens = token_route(gh, INSTALLATION)
    gh.get("/repos/octo/repo/actions/runs/5").mock(
        return_value=httpx.Response(200, json=run_json(5, "deploy-x"))
    )
    gh.get("/repos/octo/repo/actions/workflows/deploy.yml/runs").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )
    client = make_client()

    await client.get_run(INSTALLATION, owner="octo", repo="repo", run_id=5)
    await client.find_run_by_title(
        INSTALLATION,
        owner="octo",
        repo="repo",
        workflow_file="deploy.yml",
        workflow_path=".github/workflows/deploy.yml",
        ref="main",
        title="deploy-x",
        created_after=datetime.now(UTC),
    )

    assert _token_bodies(tokens) == [{"permissions": DISPATCH_PERMISSIONS}]  # one, shared


async def test_the_repository_listing_asks_for_metadata_read_only(gh: respx.MockRouter) -> None:
    tokens = token_route(gh, INSTALLATION)
    _repository_pages(gh, 3)

    await make_client().list_installation_repositories(INSTALLATION)

    (body,) = _token_bodies(tokens)
    assert body == {"permissions": {"metadata": "read"}}


@pytest.mark.parametrize(
    "path", ["dispatch", "runs", "listing"], ids=["dispatch", "run lookup", "repository listing"]
)
async def test_no_call_asks_for_contents_workflows_or_pull_requests(
    gh: respx.MockRouter, path: str
) -> None:
    tokens = token_route(gh, INSTALLATION)
    gh.post("/repos/octo/repo/actions/workflows/deploy.yml/dispatches").mock(
        return_value=httpx.Response(200, json={"workflow_run_id": 1, "html_url": "u"})
    )
    gh.get("/repos/octo/repo/actions/runs/5").mock(
        return_value=httpx.Response(200, json=run_json(5, "deploy-x"))
    )
    _repository_pages(gh, 1)
    client = make_client()
    if path == "dispatch":
        await client.dispatch_workflow(
            INSTALLATION,
            owner="octo",
            repo="repo",
            workflow_file="deploy.yml",
            ref="main",
            inputs={},
        )
    elif path == "runs":
        await client.get_run(INSTALLATION, owner="octo", repo="repo", run_id=5)
    else:
        await client.list_installation_repositories(INSTALLATION)

    (body,) = _token_bodies(tokens)
    assert set(body["permissions"]) <= {"actions", "metadata"}  # type: ignore[call-overload]


async def test_two_permission_sets_get_two_cached_tokens(gh: respx.MockRouter) -> None:
    tokens = token_route(gh, INSTALLATION)
    client = make_client()

    await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS)
    await client.installation_token(INSTALLATION, {"metadata": "read"})
    await client.installation_token(INSTALLATION, {"metadata": "read", "actions": "write"})
    await client.installation_token(INSTALLATION, {"metadata": "read"})

    assert tokens.call_count == 2  # the third is the dispatch set again, in another order
    assert _token_bodies(tokens) == [
        {"permissions": DISPATCH_PERMISSIONS},
        {"permissions": {"metadata": "read"}},
    ]


async def test_a_401_evicts_only_the_token_that_was_refused(gh: respx.MockRouter) -> None:
    tokens = token_route(gh, INSTALLATION)
    gh.get("/installation/repositories").mock(return_value=httpx.Response(401))
    client = make_client()
    await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS)  # call 1

    with pytest.raises(GitHubPermanentError):
        await client.list_installation_repositories(INSTALLATION)  # call 2 (metadata set)
    with pytest.raises(GitHubPermanentError):
        await client.list_installation_repositories(INSTALLATION)  # call 3: re-minted

    assert tokens.call_count == 3
    await client.installation_token(INSTALLATION, DISPATCH_PERMISSIONS)  # still cached
    assert tokens.call_count == 3


# --- setup pull request (SCRUM-119) ---------------------------------------------------------

SETUP_REPO_ID = 9001
SETUP_FILES = [SetupFile(".github/workflows/deploy.yml", "name: deploy\n")]
REPO = "/repos/octo/repo"


def _repository(**overrides: object) -> dict[str, object]:
    """``GET /repositories/{id}`` for the setup repository."""
    return {
        "id": SETUP_REPO_ID,
        "name": "repo",
        "owner": {"login": "octo"},
        "default_branch": "main",
    } | overrides


def _setup_routes(
    gh: respx.MockRouter,
    *,
    default_branch: str = "main",
    branch_exists: bool = False,
    open_pulls: list[dict[str, object]] | None = None,
) -> dict[str, respx.Route]:
    routes = {
        "token": token_route(gh, INSTALLATION),
        "repo": gh.get(f"/repositories/{SETUP_REPO_ID}").mock(
            return_value=httpx.Response(200, json=_repository(default_branch=default_branch))
        ),
        "base_ref": gh.get(f"{REPO}/git/ref/heads/{default_branch}").mock(
            return_value=httpx.Response(200, json={"object": {"sha": "basesha"}})
        ),
        "base_commit": gh.get(f"{REPO}/git/commits/basesha").mock(
            return_value=httpx.Response(200, json={"tree": {"sha": "basetree"}})
        ),
        "tree": gh.post(f"{REPO}/git/trees").mock(
            return_value=httpx.Response(201, json={"sha": "newtree"})
        ),
        "commit": gh.post(f"{REPO}/git/commits").mock(
            return_value=httpx.Response(201, json={"sha": "newcommit"})
        ),
        "setup_ref": gh.get(f"{REPO}/git/ref/heads/releaseguard/setup").mock(
            return_value=httpx.Response(200 if branch_exists else 404, json={})
        ),
        "create_ref": gh.post(f"{REPO}/git/refs").mock(return_value=httpx.Response(201, json={})),
        "update_ref": gh.patch(f"{REPO}/git/refs/heads/releaseguard/setup").mock(
            return_value=httpx.Response(200, json={})
        ),
        "list_pulls": gh.get(f"{REPO}/pulls").mock(
            return_value=httpx.Response(200, json=open_pulls or [])
        ),
        "create_pull": gh.post(f"{REPO}/pulls").mock(
            return_value=httpx.Response(
                201, json={"number": 12, "html_url": "https://github.com/octo/repo/pull/12"}
            )
        ),
    }
    if open_pulls:
        number = open_pulls[0]["number"]
        routes["update_pull"] = gh.patch(f"{REPO}/pulls/{number}").mock(
            return_value=httpx.Response(
                200,
                json={"number": number, "html_url": f"https://github.com/octo/repo/pull/{number}"},
            )
        )
    return routes


async def _open_setup(client: GitHubAppClient | None = None) -> OpenedPullRequest:
    return await (client or make_client()).open_setup_pull_request(
        INSTALLATION,
        repository_id=SETUP_REPO_ID,
        owner="octo",
        files=SETUP_FILES,
        commit_message="ci: add the ReleaseGuard deploy workflow",
        title="Set up ReleaseGuard deployments",
        body="body",
    )


def _writes(gh: respx.MockRouter) -> list[str]:
    """Every write sent to a ref or pull request route."""
    return [
        f"{call.request.method} {call.request.url.path}"
        for call in gh.calls
        if call.request.method in {"POST", "PATCH", "PUT", "DELETE"}
        and ("/git/refs" in call.request.url.path or "/pulls" in call.request.url.path)
    ]


async def test_the_setup_token_is_scoped_to_the_repository_with_exactly_the_setup_permissions(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(gh)

    await _open_setup()

    assert _token_bodies(routes["token"]) == [
        {"permissions": dict(SETUP_PR_PERMISSIONS), "repository_ids": [SETUP_REPO_ID]}
    ]
    assert dict(SETUP_PR_PERMISSIONS) == {
        "contents": "write",
        "pull_requests": "write",
        "workflows": "write",
        "metadata": "read",
    }


async def test_the_setup_token_is_cached_apart_from_the_narrow_tokens(
    gh: respx.MockRouter,
) -> None:
    tokens = token_route(gh, INSTALLATION)
    client = make_client()

    await client.installation_token(INSTALLATION, SETUP_PR_PERMISSIONS, repository_ids=[1])
    await client.installation_token(INSTALLATION, SETUP_PR_PERMISSIONS, repository_ids=[2])
    await client.installation_token(INSTALLATION, SETUP_PR_PERMISSIONS, repository_ids=[1])
    await client.installation_token(INSTALLATION, SETUP_PR_PERMISSIONS)

    assert tokens.call_count == 3  # one per repository set, plus the unscoped one
    with pytest.raises(ValueError, match="empty repository set"):
        await client.installation_token(INSTALLATION, SETUP_PR_PERMISSIONS, repository_ids=[])


async def test_opening_commits_the_files_to_the_setup_branch_and_opens_a_pull_request(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(gh)

    opened = await _open_setup()

    assert opened == OpenedPullRequest(12, "https://github.com/octo/repo/pull/12", "main")
    tree = json.loads(routes["tree"].calls[0].request.content)
    assert tree == {
        "base_tree": "basetree",
        "tree": [
            {
                "path": ".github/workflows/deploy.yml",
                "mode": "100644",
                "type": "blob",
                "content": "name: deploy\n",
            }
        ],
    }
    commit = json.loads(routes["commit"].calls[0].request.content)
    assert commit["tree"] == "newtree" and commit["parents"] == ["basesha"]
    assert json.loads(routes["create_ref"].calls[0].request.content) == {
        "ref": "refs/heads/releaseguard/setup",
        "sha": "newcommit",
    }
    assert routes["update_ref"].call_count == 0
    pull = json.loads(routes["create_pull"].calls[0].request.content)
    assert (pull["head"], pull["base"]) == ("releaseguard/setup", "main")
    assert dict(routes["list_pulls"].calls[0].request.url.params) == {
        "head": "octo:releaseguard/setup",
        "state": "open",
    }
    # Every request carried the scoped token, and the default branch was only read.
    assert _writes(gh) == [f"POST {REPO}/git/refs", f"POST {REPO}/pulls"]


async def test_an_existing_setup_branch_is_force_updated(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh, branch_exists=True)

    await _open_setup()

    assert routes["create_ref"].call_count == 0
    assert json.loads(routes["update_ref"].calls[0].request.content) == {
        "sha": "newcommit",
        "force": True,
    }


async def test_an_open_setup_pull_request_is_updated_not_opened_twice(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(gh, branch_exists=True, open_pulls=[{"number": 7}])

    opened = await _open_setup()

    assert opened.number == 7 and opened.url.endswith("/pull/7")
    assert routes["create_pull"].call_count == 0
    assert json.loads(routes["update_pull"].calls[0].request.content) == {
        "title": "Set up ReleaseGuard deployments",
        "body": "body",
        "base": "main",
    }


async def test_a_pull_request_opened_meanwhile_is_found_after_a_422(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh)
    routes["list_pulls"].side_effect = [
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[{"number": 8}]),
    ]
    routes["create_pull"].mock(return_value=httpx.Response(422, json={}))
    gh.patch(f"{REPO}/pulls/8").mock(
        return_value=httpx.Response(200, json={"number": 8, "html_url": "u8"})
    )

    assert (await _open_setup()).number == 8


@pytest.mark.parametrize("default_branch", ["releaseguard/setup", "ReleaseGuard/Setup"])
async def test_a_default_branch_named_like_the_setup_branch_is_refused_before_any_write(
    gh: respx.MockRouter, default_branch: str
) -> None:
    _setup_routes(gh, default_branch=default_branch)

    with pytest.raises(SetupBranchRefusedError):
        await _open_setup()

    assert _writes(gh) == []
    assert not [c for c in gh.calls if "/repos/" in c.request.url.path]  # only the repository read


async def test_another_repository_behind_the_name_is_refused(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh)
    routes["repo"].mock(return_value=httpx.Response(200, json=_repository(id=1)))

    with pytest.raises(GitHubPermanentError):
        await _open_setup()

    assert _writes(gh) == []


@pytest.mark.parametrize("status", [403, 422])
async def test_a_refused_setup_token_needs_permission(gh: respx.MockRouter, status: int) -> None:
    gh.post(f"/app/installations/{INSTALLATION}/access_tokens").mock(
        return_value=httpx.Response(status, json={})
    )

    with pytest.raises(GitHubNeedsPermissionError):
        await _open_setup()


async def test_a_403_on_a_write_needs_permission(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh)
    routes["tree"].mock(return_value=httpx.Response(403, json={}))

    with pytest.raises(GitHubNeedsPermissionError):
        await _open_setup()

    assert _writes(gh) == []


async def test_a_rate_limited_403_is_transient_not_a_permission(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh)
    routes["tree"].mock(
        return_value=httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={})
    )

    with pytest.raises(GitHubTransientError):
        await _open_setup()


async def test_a_5xx_during_the_setup_is_transient(gh: respx.MockRouter) -> None:
    routes = _setup_routes(gh)
    routes["repo"].mock(return_value=httpx.Response(502))

    with pytest.raises(GitHubTransientError):
        await _open_setup()

    assert routes["repo"].call_count == 3  # retried in place, then left to the job's backoff


async def test_a_renamed_repository_is_set_up_under_its_current_name(
    gh: respx.MockRouter,
) -> None:
    token_route(gh, INSTALLATION)
    gh.get(f"/repositories/{SETUP_REPO_ID}").mock(
        return_value=httpx.Response(200, json=_repository(name="renamed", owner={"login": "Octo"}))
    )
    new = "/repos/Octo/renamed"
    gh.get(f"{new}/git/ref/heads/main").mock(
        return_value=httpx.Response(200, json={"object": {"sha": "b"}})
    )
    gh.get(f"{new}/git/commits/b").mock(
        return_value=httpx.Response(200, json={"tree": {"sha": "t"}})
    )
    gh.post(f"{new}/git/trees").mock(return_value=httpx.Response(201, json={"sha": "t2"}))
    gh.post(f"{new}/git/commits").mock(return_value=httpx.Response(201, json={"sha": "c2"}))
    gh.get(f"{new}/git/ref/heads/releaseguard/setup").mock(return_value=httpx.Response(404))
    refs = gh.post(f"{new}/git/refs").mock(return_value=httpx.Response(201, json={}))
    pulls = gh.get(f"{new}/pulls").mock(return_value=httpx.Response(200, json=[]))
    gh.post(f"{new}/pulls").mock(
        return_value=httpx.Response(201, json={"number": 5, "html_url": "u5"})
    )

    opened = await _open_setup()

    assert opened.number == 5 and refs.call_count == 1
    assert pulls.calls[0].request.url.params["head"] == "Octo:releaseguard/setup"
    assert not [c for c in gh.calls if c.request.url.path.startswith(REPO)]


async def test_a_repository_moved_to_another_owner_is_refused_before_any_write(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(gh)
    routes["repo"].mock(
        return_value=httpx.Response(200, json=_repository(owner={"login": "someone-else"}))
    )

    with pytest.raises(GitHubRepositoryNotInInstallationError):
        await _open_setup()

    assert not [c for c in gh.calls if "/repos/" in c.request.url.path]


async def test_an_open_pull_request_on_a_renamed_default_branch_is_retargeted(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(
        gh, default_branch="trunk", branch_exists=True, open_pulls=[{"number": 9}]
    )

    opened = await _open_setup()

    assert (opened.number, opened.base) == (9, "trunk")
    assert "base" not in routes["list_pulls"].calls[0].request.url.params
    assert json.loads(routes["update_pull"].calls[0].request.content)["base"] == "trunk"
    assert routes["create_pull"].call_count == 0


async def test_a_secondary_rate_limit_403_is_transient_not_a_permission(
    gh: respx.MockRouter,
) -> None:
    routes = _setup_routes(gh)
    routes["tree"].mock(return_value=httpx.Response(403, headers={"retry-after": "60"}, json={}))

    with pytest.raises(GitHubTransientError):
        await _open_setup()


async def test_a_token_refused_for_the_repository_is_not_a_permission_request(
    gh: respx.MockRouter,
) -> None:
    gh.post(f"/app/installations/{INSTALLATION}/access_tokens").mock(
        return_value=httpx.Response(
            422,
            json={
                "message": "There is at least one repository that does not exist or is not "
                "accessible to the parent installation."
            },
        )
    )

    with pytest.raises(GitHubRepositoryNotInInstallationError) as caught:
        await _open_setup()

    assert "accessible" not in str(caught.value)  # GitHub's message is matched, never kept


async def test_a_token_refused_for_permissions_needs_permission(gh: respx.MockRouter) -> None:
    gh.post(f"/app/installations/{INSTALLATION}/access_tokens").mock(
        return_value=httpx.Response(
            422, json={"message": "The permissions requested are not granted to this installation."}
        )
    )

    with pytest.raises(GitHubNeedsPermissionError):
        await _open_setup()


# --- the setup pull request's state (SCRUM-120) -------------------------------------------


def _pull_state(gh: respx.MockRouter, answer: httpx.Response) -> dict[str, respx.Route]:
    return {
        "token": token_route(gh, INSTALLATION),
        "pull": gh.get(f"/repositories/{SETUP_REPO_ID}/pulls/12").mock(return_value=answer),
    }


async def _read_state() -> PullRequestState:
    return await make_client().get_pull_request_state(
        INSTALLATION, repository_id=SETUP_REPO_ID, number=12
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"state": "open", "merged": False}, PullRequestState.OPEN),
        ({"state": "closed", "merged": False}, PullRequestState.CLOSED),
        ({"state": "closed", "merged": True}, PullRequestState.MERGED),
    ],
)
async def test_the_pull_request_state_is_open_closed_or_merged(
    gh: respx.MockRouter, body: dict[str, object], expected: PullRequestState
) -> None:
    _pull_state(gh, httpx.Response(200, json=body))

    assert await _read_state() == expected


async def test_the_state_is_read_with_a_read_only_token_for_the_one_repository(
    gh: respx.MockRouter,
) -> None:
    routes = _pull_state(gh, httpx.Response(200, json={"state": "open", "merged": False}))

    await _read_state()

    assert _token_bodies(routes["token"]) == [
        {"permissions": dict(PULL_REQUEST_READ_PERMISSIONS), "repository_ids": [SETUP_REPO_ID]}
    ]
    assert dict(PULL_REQUEST_READ_PERMISSIONS) == {"pull_requests": "read", "metadata": "read"}
    assert routes["pull"].call_count == 1


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_a_refused_state_read_is_a_permanent_error(gh: respx.MockRouter, status: int) -> None:
    _pull_state(gh, httpx.Response(status, json={"message": "no"}))

    with pytest.raises(GitHubPermanentError) as caught:
        await _read_state()

    assert caught.value.status == status


async def test_a_refused_token_for_the_state_read_is_a_permanent_error(
    gh: respx.MockRouter,
) -> None:
    gh.post(f"/app/installations/{INSTALLATION}/access_tokens").mock(
        return_value=httpx.Response(403, json={"message": "no"})
    )

    with pytest.raises(GitHubPermanentError):
        await _read_state()


async def test_a_server_error_on_the_state_read_is_transient(gh: respx.MockRouter) -> None:
    _pull_state(gh, httpx.Response(503))

    with pytest.raises(GitHubTransientError):
        await _read_state()


@pytest.mark.parametrize("body", [{}, {"state": "weird", "merged": False}, [1]])
async def test_a_malformed_state_answer_is_a_permanent_error(
    gh: respx.MockRouter, body: object
) -> None:
    _pull_state(gh, httpx.Response(200, json=body))

    with pytest.raises(GitHubPermanentError):
        await _read_state()
