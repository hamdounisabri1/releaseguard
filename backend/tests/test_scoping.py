"""Workspace scoping by construction: every public function in a tenant repository takes
``workspace_id`` right after the session, so no unscoped tenant query can exist.
"""

import importlib
import inspect
import pkgutil

import app.repositories

# Each entry needs a reason; nothing else belongs on this list.
UNSCOPED_REPOSITORIES = {
    # Lookups that run before the caller's workspace is known (login, session cookie, and the
    # claim of an invite link, whose row names the workspace).
    "app.repositories.identity",
    # The worker's claim/finish queries: it serves every workspace, and each job carries its own
    # workspace_id for the scoped repositories its handler calls.
    "app.repositories.job_queue",
    # POST /releases/ci: a CI caller has no session; its verified token's repository_id names the
    # application (and so the workspace).
    "app.repositories.ci_identity",
    # GitHub webhooks and the reconcile and approval expiry sweeps: a run names its deployment
    # (run-name), and the deployment row names the workspace; the sweeps serve every workspace;
    # writes after the lookup use the scoped repositories.
    "app.repositories.run_tracking",
    # `instance_settings` belongs to the installation (the GitHub App's credentials, the AI key),
    # not to a workspace: it has no workspace_id (ADR-0009).
    "app.repositories.instance_settings",
    # `github_app_registrations` is the installation's own App-creation attempt (manifest flow),
    # claimed by the session's state hash; it has no tenant data of its own.
    "app.repositories.github_app_registrations",
    # `worker_heartbeats` is one row per worker process of the installation (SCRUM-131): no
    # workspace_id, written by the worker and read by the system status endpoint.
    "app.repositories.system_status",
    # Installation-wide counts for the private ``GET /metrics`` (SCRUM-98): numbers and one
    # timestamp only, never a row, a name or a workspace id.
    "app.repositories.metrics",
}


def _tenant_repositories() -> list[str]:
    names = [
        f"{app.repositories.__name__}.{module.name}"
        for module in pkgutil.iter_modules(app.repositories.__path__)
    ]
    return [name for name in names if name not in UNSCOPED_REPOSITORIES]


def test_there_are_tenant_repositories_to_check() -> None:
    assert "app.repositories.audit" in _tenant_repositories()


def test_every_tenant_repository_function_takes_workspace_id() -> None:
    offenders = []
    for module_name in _tenant_repositories():
        module = importlib.import_module(module_name)
        for name, function in inspect.getmembers(module, inspect.isfunction):
            if name.startswith("_") or function.__module__ != module_name:
                continue
            parameters = list(inspect.signature(function).parameters)
            if parameters[:2] != ["db", "workspace_id"]:
                offenders.append(f"{module_name}.{name}{tuple(parameters)}")

    assert offenders == []
