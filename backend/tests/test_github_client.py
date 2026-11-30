"""The GitHub App client (SCRUM-44): App JWT, cached installation tokens, error classes and
bounded retries, against ``respx`` routes.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
import respx

from app.core.config import Settings
from app.services.github_client import (
    API_VERSION,
    TOKEN_REFRESH_MARGIN_SECONDS,
    GitHubAmbiguousError,
    GitHubAppClient,
    GitHubPermanentError,
    GitHubTransientError,
)
from tests.github_fakes import (
    API,
    APP_ID,
    INSTALLATION_TOKEN,
    make_client,
    private_key_pem,
    public_key,
    run_json,
    token_route,
)

INSTALLATION = 77


@pytest.fixture
def gh() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


def test_the_app_jwt_is_short_lived_and_names_the_app() -> None:
    token = make_client(clock=lambda: 1_000_000.0).app_jwt()
    claims = jwt.decode(token, public_key(), algorithms=["RS256"], options={"verify_exp": False})
    assert claims["iss"] == str(APP_ID)
    assert claims["exp"] - claims["iat"] <= 600
    assert claims["iat"] < 1_000_000


async def test_installation_tokens_are_cached_until_shortly_before_expiry(
    gh: respx.MockRouter,
) -> None:
    now = [datetime.now(UTC).timestamp()]
    client = make_client(clock=lambda: now[0])
    route = token_route(gh, INSTALLATION)

    assert await client.installation_token(INSTALLATION) == INSTALLATION_TOKEN
    assert await client.installation_token(INSTALLATION) == INSTALLATION_TOKEN
    assert route.call_count == 1
    assert route.calls[0].request.headers["Authorization"].startswith("Bearer ey")
    assert route.calls[0].request.headers["X-GitHub-Api-Version"] == API_VERSION

    now[0] += 3600 - TOKEN_REFRESH_MARGIN_SECONDS + 1
    await client.installation_token(INSTALLATION)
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


async def test_get_installation(gh: respx.MockRouter) -> None:
    gh.get("/app/installations/1").mock(
        return_value=httpx.Response(
            200, json={"account": {"login": "octo"}, "permissions": {"actions": "write"}}
        )
    )
    gh.get("/app/installations/2").mock(return_value=httpx.Response(404))
    client = make_client()

    info = await client.get_installation(1)
    assert info is not None
    assert (info.account_login, dict(info.permissions)) == ("octo", {"actions": "write"})
    assert await client.get_installation(2) is None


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
    assert set(build_registry(settings, None)) == {JobKind.VERIFY_DEPLOYMENT}
    assert set(build_registry(settings, make_client())) == {
        JobKind.VERIFY_DEPLOYMENT,
        JobKind.VERIFY_GITHUB_INSTALLATION,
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
