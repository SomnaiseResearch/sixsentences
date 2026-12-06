"""The gateway table routes every API operation to a deployable that serves it."""

import re
from pathlib import Path

import pytest
from starlette.routing import WebSocketRoute

from sixsentences_server.api import gateway
from sixsentences_server.api.gateway import DEPLOYABLES, RULES, deployable_for, render_caddy_routes
from sixsentences_server.api.services import SERVICES, create_deployable_app, create_service_app

CADDYFILE = Path(__file__).resolve().parents[3] / "deploy" / "community" / "Caddyfile"
BEGIN = "\t\t# BEGIN generated routes (make gateway)\n"
END = "\t\t# END generated routes\n"


def _operations(app: object) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        if isinstance(route, WebSocketRoute):
            found.add(("WS", route.path))
        for method in getattr(route, "methods", None) or ():
            found.add((method, route.path))
    return found


def _concrete(path: str) -> str:
    path = re.sub(r"\{[^}:]+:path\}", "a/b", path)
    return re.sub(r"\{[^}]+\}", "x1", path)


def test_every_operation_reaches_a_deployable_that_serves_it(settings: object) -> None:
    del settings
    everything = _operations(create_service_app("all"))
    served = {name: _operations(create_deployable_app(name)) for name in DEPLOYABLES}

    misrouted = []
    for method, path in sorted(everything):
        deployable = deployable_for("GET" if method == "WS" else method, _concrete(path))
        if deployable is None or (method, path) not in served[deployable]:
            misrouted.append((method, path, deployable))

    assert misrouted == []


def test_deployables_cover_every_service_exactly_once() -> None:
    packages = [package for group in DEPLOYABLES.values() for package in group]
    assert sorted(packages) == sorted(SERVICES)
    assert len(packages) == len(set(packages))
    assert {rule.deployable for rule in RULES} == set(DEPLOYABLES)


@pytest.mark.parametrize("name", sorted(DEPLOYABLES))
def test_every_deployable_answers_its_own_health_checks(settings: object, name: str) -> None:
    del settings
    operations = _operations(create_deployable_app(name))
    assert ("GET", "/health") in operations
    assert ("GET", "/health/ready") in operations


def test_committed_caddyfile_matches_the_table() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    generated = text.split(BEGIN, 1)[1].split(END, 1)[0]
    assert generated == render_caddy_routes()


def test_unknown_deployables_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown deployable"):
        create_deployable_app("billing")


def test_every_route_balances_over_the_replicas_of_its_deployable() -> None:
    rendered = gateway.render_caddy_routes()
    proxies = rendered.count("reverse_proxy @")
    assert proxies == len(gateway.RULES)
    assert rendered.count("dynamic a {") == proxies
    assert rendered.count(f"refresh {gateway.UPSTREAM_REFRESH}") == proxies
    assert f":{gateway.SERVICE_PORT} {{" not in rendered
    caddyfile = CADDYFILE.read_text(encoding="utf-8")
    snippet = caddyfile.split("(api_upstream) {", 1)[1].split("\n}\n", 1)[0]
    for setting in ("lb_policy least_conn", "lb_try_duration 10s", "lb_try_interval 250ms"):
        assert setting in snippet
