"""The monitoring overlay keeps metrics private (SCRUM-98). Standard library only.

Text checks, with no PyYAML or Docker daemon: ci.yml's backend job and `check.py gate` run them.
"""

import json
import re
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
CADDYFILE = INFRA / "reverse-proxy" / "Caddyfile"
OVERLAY = INFRA / "docker-compose.monitoring.yml"
PROD = INFRA / "docker-compose.prod.yml"
DASHBOARD = INFRA / "monitoring" / "releaseguard-dashboard.json"


def _code(path: Path) -> str:
    """The file without its comment lines."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _services(path: Path) -> dict[str, str]:
    """Each service's block of a compose file, by name."""
    section = re.split(r"^(?=\S)", _code(path), flags=re.MULTILINE)
    services = next(part for part in section if part.startswith("services:"))
    blocks = re.split(r"^  ([\w-]+):[ \t]*$", services, flags=re.MULTILINE)
    return dict(zip(blocks[1::2], blocks[2::2], strict=True))


def _handles() -> dict[str, str]:
    """Caddy's ``handle`` blocks by path matcher ("" is the catch-all)."""
    found = re.findall(
        r"^\thandle ?(\S*) \{\n(.*?)^\t\}",
        _code(CADDYFILE),
        flags=re.MULTILINE | re.DOTALL,
    )
    return {matcher: body.strip() for matcher, body in found}


def test_the_proxy_never_publishes_metrics() -> None:
    handles = _handles()

    assert handles["/metrics"] == "respond 404"
    to_backend = {
        matcher for matcher, body in handles.items() if "backend:8000" in body
    }
    assert to_backend == {"/api/*", "/healthz"}
    # Every reverse_proxy to the backend is inside one of those blocks.
    assert _code(CADDYFILE).count("backend:8000") == 2


def test_prometheus_publishes_no_port() -> None:
    prometheus = _services(OVERLAY)["prometheus"]

    assert "ports:" not in prometheus
    assert "network_mode" not in prometheus


def test_grafana_is_on_loopback_only_and_needs_a_password() -> None:
    grafana = _services(OVERLAY)["grafana"]

    ports = re.search(r"^    ports:\n((?:      - .*\n?)+)", grafana, flags=re.MULTILINE)
    assert ports is not None
    assert ports.group(1).split() == ["-", '"127.0.0.1:${GRAFANA_PORT:-3001}:3000"']
    assert "GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:?" in grafana
    assert 'GF_AUTH_ANONYMOUS_ENABLED: "false"' in grafana
    assert 'GF_USERS_ALLOW_SIGN_UP: "false"' in grafana


def test_the_overlay_leaves_the_proxy_off_the_scrape_network() -> None:
    overlay = _services(OVERLAY)

    assert set(overlay) == {"backend", "prometheus", "grafana"}
    assert overlay["backend"].split() == ["networks:", "default:", "{}"]
    assert "default" not in _services(PROD)["proxy"]


def test_the_production_file_needs_no_monitoring_setting() -> None:
    prod = PROD.read_text(encoding="utf-8")

    assert "GRAFANA" not in prod
    assert not {"prometheus", "grafana"} & set(_services(PROD))


def test_the_dashboard_shows_deployments_and_the_job_queue() -> None:
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    expressions = " ".join(
        t["expr"] for panel in dashboard["panels"] for t in panel["targets"]
    )
    datasources = {panel["datasource"]["uid"] for panel in dashboard["panels"]}

    assert "releaseguard_deployments" in expressions
    assert "releaseguard_jobs" in expressions
    assert datasources == {"releaseguard-prometheus"}
    assert "uid: releaseguard-prometheus" in OVERLAY.read_text(encoding="utf-8")


def test_the_age_panels_never_show_an_old_value_as_current() -> None:
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    ages = [
        (panel, target)
        for panel in dashboard["panels"]
        for target in panel["targets"]
        if target["expr"].endswith("_age_seconds")
    ]

    assert len(ages) == 2
    for panel, target in ages:
        # A range query keeps the last value for the whole time window after scraping stops.
        assert target["instant"] is True
        assert panel["fieldConfig"]["defaults"]["noValue"] == "no data"


def test_the_production_command_makes_the_dashboard_readable() -> None:
    # deploy.sh checks out under umask 077, and Grafana (uid 472) reads the bind-mounted file.
    chmod = "chmod a+r infra/monitoring/releaseguard-dashboard.json"

    assert chmod in (INFRA / "README.md").read_text(encoding="utf-8")
    assert chmod in OVERLAY.read_text(encoding="utf-8")
