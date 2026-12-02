"""Render the files ReleaseGuard's setup pull request adds to a user's repository (SCRUM-118).

Pure and offline: no GitHub, no database. Every value is checked against an allowlist **before**
anything is rendered, because a value lands in a workflow that runs with the user's secrets. A
refusal raises ``SetupTemplateError(field, code)`` and never carries the value. Templates are
``.tmpl`` files in ``app/templates/setup/`` with ``@RG_<NAME>@`` placeholders (which can't clash
with ``${{ }}``); a marker the renderer doesn't know, or one left over, fails the render.

The deploy workflow keeps the dispatch contract in ``.claude/rules/github-actions.md`` (four
inputs, ``run-name: deploy-<deployment_id>``, ``permissions: {}``, the digest regex, only the
App's bot may start it, a stale run is refused, no ``${{ }}`` inside ``run:``).
"""

import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Final

from app.core.security import normalize_origin

DEPLOY_WORKFLOW_PATH: Final = ".github/workflows/deploy.yml"
DEPLOY_METHODS: Final = ("ssh_compose", "custom")
MAX_ENVIRONMENTS: Final = 10

_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
# One OCI repository path component (distribution spec), checked on the lowercased name because
# that is what the image path uses: ``api_``, ``.github-app`` and ``a..b`` are not valid there.
_OCI_COMPONENT = re.compile(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*")
_ENVIRONMENT = re.compile(r"[a-z0-9][a-z0-9_-]{0,49}")
_ORIGIN = re.compile(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
_AUDIENCE = re.compile(r"[A-Za-z0-9._:/-]{1,255}")
_BOT = re.compile(r"[a-z0-9-]{1,39}\[bot\]")
_MARKER = re.compile(r"@RG_([A-Z_]+)@")

_DEPLOY_TEMPLATES: Final = {
    "ssh_compose": "deploy_ssh_compose.yml.tmpl",
    "custom": "deploy_custom.yml.tmpl",
}
_REGISTER_TEMPLATE: Final = "register_job.yml.tmpl"


class SetupTemplateError(ValueError):
    """A setup value was refused. Carries the field and a code, never the value itself."""

    def __init__(self, field: str, code: str) -> None:
        super().__init__(f"{field}: {code}")
        self.field = field
        self.code = code


@dataclass(frozen=True)
class SetupParams:
    repository_owner: str
    repository_name: str
    environments: tuple[str, ...]
    site_origin: str
    oidc_audience: str
    dispatch_actor: str
    deploy_method: str


@dataclass(frozen=True)
class RenderedSetup:
    files: dict[str, str]  # repository path -> file content
    ci_job: str  # the register job, to add under ``jobs:`` of the user's CI workflow


def _require(field: str, value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str):
        raise SetupTemplateError(field, "invalid_type")
    if not pattern.fullmatch(value):
        raise SetupTemplateError(field, "invalid")
    return value


def _validate(params: SetupParams) -> None:
    _require("repository_owner", params.repository_owner, _OWNER)
    name = _require("repository_name", params.repository_name, _NAME)
    if not _OCI_COMPONENT.fullmatch(name.lower()):
        raise SetupTemplateError("repository_name", "invalid")

    environments = params.environments
    if not isinstance(environments, tuple) or not 1 <= len(environments) <= MAX_ENVIRONMENTS:
        raise SetupTemplateError("environments", "invalid_count")
    for environment in environments:
        _require("environments", environment, _ENVIRONMENT)
    if len(set(environments)) != len(environments):
        raise SetupTemplateError("environments", "duplicate")

    origin = _require("site_origin", params.site_origin, _ORIGIN)
    # A bare, canonical origin: normalize_origin drops a default port, lowercases and refuses a
    # path, query or credentials, and it must change nothing.
    if normalize_origin(origin) != origin:
        raise SetupTemplateError("site_origin", "invalid")

    _require("oidc_audience", params.oidc_audience, _AUDIENCE)
    _require("dispatch_actor", params.dispatch_actor, _BOT)
    if params.deploy_method not in DEPLOY_METHODS:
        raise SetupTemplateError("deploy_method", "unknown_method")


def _template(filename: str) -> str:
    return files("app").joinpath("templates", "setup", filename).read_text(encoding="utf-8")


def _fill(text: str, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise SetupTemplateError("template", "unknown_marker")
        return values[name]

    rendered = _MARKER.sub(replace, text)
    if _MARKER.search(rendered):
        raise SetupTemplateError("template", "unfilled_marker")
    return rendered


def render_setup(params: SetupParams) -> RenderedSetup:
    """Validate ``params``, then render ``deploy.yml`` and the register job for the user's CI."""
    _validate(params)
    owner = params.repository_owner
    name = params.repository_name
    values = {
        "REPOSITORY": f"{owner}/{name}",
        "ENVIRONMENT_OPTIONS": ", ".join(f'"{env}"' for env in params.environments),
        "ENVIRONMENT_CASE": "|".join(params.environments),
        "IMAGE_REPO": f"ghcr.io/{owner.lower()}/{name.lower()}",
        "DISPATCH_ACTOR": params.dispatch_actor,
        "SITE_ORIGIN": params.site_origin,
        "OIDC_AUDIENCE": params.oidc_audience,
    }
    deploy = _fill(_template(_DEPLOY_TEMPLATES[params.deploy_method]), values)
    register = _fill(_template(_REGISTER_TEMPLATE), values)
    return RenderedSetup(files={DEPLOY_WORKFLOW_PATH: deploy}, ci_job=register)
