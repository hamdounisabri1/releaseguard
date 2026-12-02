"""The setup pull request's templates and renderer (SCRUM-118): golden files, the dispatch
contract on the parsed YAML, and the allowlist refusals. Regenerate the golden files only on
purpose: ``RG_UPDATE_GOLDEN=1 uv run pytest tests/test_setup_templates.py``.
"""

import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.services.setup_templates import (
    DEPLOY_WORKFLOW_PATH,
    SetupParams,
    SetupTemplateError,
    render_setup,
)

GOLDEN = Path(__file__).parent / "golden" / "setup"

PARAMS = SetupParams(
    repository_owner="Acme-Corp",
    repository_name="Task.Flow",
    environments=("development", "staging", "production"),
    site_origin="https://releaseguard.example.com:8443",
    oidc_audience="https://releaseguard.example.com",
    dispatch_actor="releaseguard-acme[bot]",
    deploy_method="ssh_compose",
)
CUSTOM = replace(PARAMS, deploy_method="custom")


def _check_golden(name: str, content: str) -> None:
    path = GOLDEN / name
    if os.environ.get("RG_UPDATE_GOLDEN") == "1":
        path.write_text(content, encoding="utf-8", newline="\n")
    assert content == path.read_bytes().decode("utf-8"), f"{name} differs from its golden file"


def _workflow(params: SetupParams) -> dict[Any, Any]:
    parsed = yaml.safe_load(render_setup(params).files[DEPLOY_WORKFLOW_PATH])
    assert isinstance(parsed, dict)
    return parsed


def _run_scripts(workflow: dict[Any, Any]) -> list[str]:
    return [
        step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step
    ]


# ---- golden files ----------------------------------------------------------------------------


def test_ssh_compose_deploy_matches_golden() -> None:
    _check_golden("deploy_ssh_compose.yml", render_setup(PARAMS).files[DEPLOY_WORKFLOW_PATH])


def test_custom_deploy_matches_golden() -> None:
    _check_golden("deploy_custom.yml", render_setup(CUSTOM).files[DEPLOY_WORKFLOW_PATH])


def test_register_job_matches_golden() -> None:
    _check_golden("register_job.yml", render_setup(PARAMS).ci_job)


# ---- the dispatch contract (github-actions.md) -----------------------------------------------


@pytest.mark.parametrize("params", [PARAMS, CUSTOM], ids=["ssh_compose", "custom"])
class TestDeployContract:
    def test_dispatch_only_with_the_four_inputs(self, params: SetupParams) -> None:
        workflow = _workflow(params)
        # PyYAML reads the key ``on`` as True (YAML 1.1).
        trigger: dict[str, Any] = workflow[True]
        assert list(trigger) == ["workflow_dispatch"]
        inputs = trigger["workflow_dispatch"]["inputs"]
        assert list(inputs) == ["release_id", "image_digest", "environment", "deployment_id"]
        assert inputs["environment"]["type"] == "choice"
        assert inputs["environment"]["options"] == list(params.environments)

    def test_run_name_and_permissions(self, params: SetupParams) -> None:
        workflow = _workflow(params)
        assert workflow["run-name"] == "deploy-${{ inputs.deployment_id }}"
        assert workflow["permissions"] == {}
        job = workflow["jobs"]["deploy"]
        assert job["environment"]["name"] == "${{ inputs.environment }}"
        assert job["permissions"] == {"packages": "read", "actions": "read"}

    def test_inputs_reach_shell_only_through_env(self, params: SetupParams) -> None:
        workflow = _workflow(params)
        scripts = _run_scripts(workflow)
        assert scripts
        assert all("${{" not in script for script in scripts)
        env = workflow["jobs"]["deploy"]["env"]
        assert env["IMAGE_DIGEST"] == "${{ inputs.image_digest }}"
        assert env["TARGET_ENV"] == "${{ inputs.environment }}"

    def test_actor_digest_and_age_guards(self, params: SetupParams) -> None:
        workflow = _workflow(params)
        env = workflow["jobs"]["deploy"]["env"]
        assert env["ALLOWED_ACTOR"] == "releaseguard-acme[bot]"
        assert env["TRIGGERING_ACTOR"] == "${{ github.triggering_actor }}"
        assert env["MAX_RUN_AGE_SECONDS"] == "1800"
        assert env["IMAGE_REPO"] == "ghcr.io/acme-corp/task.flow"
        validate = _run_scripts(workflow)[0]
        assert "^sha256:[0-9a-f]{64}$" in validate
        assert '[[ "$TRIGGERING_ACTOR" == "$ALLOWED_ACTOR" ]]' in validate
        assert "development|staging|production) ;;" in validate
        assert env["DEFAULT_BRANCH"] == "${{ github.event.repository.default_branch }}"
        assert '[[ "$GITHUB_REF" == "refs/heads/$DEFAULT_BRANCH" ]]' in validate
        text = "\n".join(_run_scripts(workflow))
        assert "MAX_RUN_AGE_SECONDS" in text
        assert 'ref="${IMAGE_REPO}@${IMAGE_DIGEST}"' in text or params.deploy_method == "custom"

    def test_no_actions_are_used(self, params: SetupParams) -> None:
        steps = _workflow(params)["jobs"]["deploy"]["steps"]
        assert all("uses" not in step for step in steps)


def test_custom_deploy_step_fails_on_purpose() -> None:
    rendered = render_setup(CUSTOM).files[DEPLOY_WORKFLOW_PATH]
    assert "# RELEASEGUARD: replace this step" in rendered
    steps = _workflow(CUSTOM)["jobs"]["deploy"]["steps"]
    placeholder = next(step for step in steps if step["name"].startswith("Deploy"))
    assert placeholder["run"].rstrip().endswith("exit 1")
    # The ssh_compose method has no placeholder.
    assert "RELEASEGUARD: replace" not in render_setup(PARAMS).files[DEPLOY_WORKFLOW_PATH]


def test_register_job_contract() -> None:
    ci_job = render_setup(PARAMS).ci_job
    job = yaml.safe_load(ci_job)["register"]
    assert job["permissions"] == {"id-token": "write"}
    assert job["env"]["RELEASEGUARD_URL"] == "https://releaseguard.example.com:8443"
    assert job["env"]["AUDIENCE"] == "https://releaseguard.example.com"
    assert job["env"]["IMAGE_DIGEST"] == "${{ needs.image.outputs.image_digest }}"
    assert "# RELEASEGUARD: set needs" in ci_job
    # Only the default branch and tags register a release.
    assert job["if"] == (
        "github.event_name == 'push' && (github.ref == format('refs/heads/{0}', "
        "github.event.repository.default_branch) || startsWith(github.ref, 'refs/tags/'))"
    )
    scripts = [step["run"] for step in job["steps"]]
    assert all("${{" not in script for script in scripts)
    assert "/api/v1/releases/ci" in scripts[0]


def test_rendering_is_deterministic_and_lf_only() -> None:
    first, second = render_setup(PARAMS), render_setup(PARAMS)
    assert first == second
    assert "\r" not in first.files[DEPLOY_WORKFLOW_PATH]
    assert "@RG_" not in first.files[DEPLOY_WORKFLOW_PATH] + first.ci_job


# ---- refusals: nothing is rendered, and the error never repeats the value --------------------

HOSTILE_ENVIRONMENTS = [
    "stag${{ secrets.X }}",
    "it's",
    'say"hi"',
    "line\nbreak",
    "has space",
    "Production",
    "a;b",
    "",
    "-leading",
    "x" * 51,
    "a\n",
]


@pytest.mark.parametrize("environment", HOSTILE_ENVIRONMENTS)
def test_a_hostile_environment_name_is_refused(environment: str) -> None:
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(replace(PARAMS, environments=("staging", environment)))
    assert refused.value.field == "environments"
    assert refused.value.code == "invalid"
    assert environment not in str(refused.value) or environment == ""
    assert "secrets" not in str(refused.value)


@pytest.mark.parametrize(
    "environments",
    [(), ("staging", "staging"), tuple(f"env{i}" for i in range(11))],
    ids=["empty", "duplicate", "eleven"],
)
def test_environment_count_and_uniqueness(environments: tuple[str, ...]) -> None:
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(replace(PARAMS, environments=environments))
    assert refused.value.field == "environments"


def test_ten_environments_are_accepted() -> None:
    names = tuple(f"env{i}" for i in range(10))
    assert _workflow(replace(PARAMS, environments=names))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repository_owner", "-bad"),
        ("repository_owner", "a" * 40),
        ("repository_owner", "own er"),
        ("repository_owner", "own${{x}}"),
        ("repository_name", "na me"),
        ("repository_name", "n/m"),
        ("repository_name", ".."),
        ("repository_name", "api_"),
        ("repository_name", ".github-app"),
        ("repository_name", "a..b"),
        ("repository_name", "-x"),
        ("repository_name", "x."),
        ("repository_name", "x" * 101),
        ("repository_name", "n\nm"),
        ("site_origin", "http://releaseguard.example.com"),
        ("site_origin", "https://releaseguard.example.com/api"),
        ("site_origin", "https://releaseguard.example.com/"),
        ("site_origin", "https://user@releaseguard.example.com"),
        ("site_origin", "https://${{x}}.example.com"),
        ("site_origin", "https://releaseguard.example.com:443"),
        ("site_origin", "https://Releaseguard.Example.com"),
        ("oidc_audience", ""),
        ("oidc_audience", 'aud"ience'),
        ("oidc_audience", "aud ience"),
        ("oidc_audience", "a" * 256),
        ("dispatch_actor", "releaseguard"),
        ("dispatch_actor", "Release-Guard[bot]"),
        ("dispatch_actor", 'x"[bot]'),
        ("dispatch_actor", "x[bot]\n"),
    ],
)
def test_a_bad_value_is_refused_without_echoing_it(field: str, value: str) -> None:
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(replace(PARAMS, **{field: value}))  # type: ignore[arg-type]
    assert refused.value.field == field
    assert refused.value.code == "invalid"
    message = str(refused.value)
    assert value.strip() == "" or value.strip() not in message


@pytest.mark.parametrize("method", ["", "SSH_COMPOSE", "ssh", "kubernetes", "custom "])
def test_an_unknown_deploy_method_is_refused(method: str) -> None:
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(replace(PARAMS, deploy_method=method))
    assert (refused.value.field, refused.value.code) == ("deploy_method", "unknown_method")
    assert method.strip() == "" or method not in str(refused.value)


def test_a_non_string_value_is_refused() -> None:
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(replace(PARAMS, repository_owner=123))  # type: ignore[arg-type]
    assert refused.value.code == "invalid_type"


def test_every_marker_in_the_templates_is_known() -> None:
    from app.services import setup_templates

    markers = set()
    for name in (*setup_templates._DEPLOY_TEMPLATES.values(), setup_templates._REGISTER_TEMPLATE):
        markers |= set(re.findall(r"@RG_([A-Z_]+)@", setup_templates._template(name)))
    assert markers == {
        "REPOSITORY",
        "ENVIRONMENT_OPTIONS",
        "ENVIRONMENT_CASE",
        "IMAGE_REPO",
        "DISPATCH_ACTOR",
        "SITE_ORIGIN",
        "OIDC_AUDIENCE",
    }


def test_an_unknown_or_left_over_marker_fails_the_render(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import setup_templates

    monkeypatch.setattr(setup_templates, "_template", lambda _name: "x: @RG_NOPE@\n")
    with pytest.raises(SetupTemplateError) as refused:
        render_setup(PARAMS)
    assert refused.value.code == "unknown_marker"
