"""Extension rules follow the community rules in the gateway table and the Caddyfile."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from extension_site import SAMPLE, VARIANTS, ExtensionSite
from starlette.routing import WebSocketRoute

from sixsentences_server.api import gateway
from sixsentences_server.api.gateway import (
    RULES,
    all_deployables,
    all_rules,
    deployable_for,
    render_caddy_routes,
)
from sixsentences_server.api.services import create_deployable_app, create_service_app
from sixsentences_server.extensions import ExtensionError

SERVICE = Path(__file__).resolve().parents[1]
CADDYFILE = SERVICE.parents[1] / "deploy" / "community" / "Caddyfile"
RENDER = SERVICE / "scripts" / "render_gateway.py"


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


def _render(site: ExtensionSite, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RENDER), *arguments],
        cwd=SERVICE,
        env=site.environment("sample"),
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def sample(extension_site: ExtensionSite) -> ExtensionSite:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable("sample")
    return extension_site


def test_without_extensions_the_table_is_the_community_table(
    extension_site: ExtensionSite,
) -> None:
    extension_site.enable()

    assert all_rules() == RULES
    assert all_deployables() == gateway.DEPLOYABLES
    assert deployable_for("GET", "/sample/notes") is None


def test_every_operation_with_an_extension_reaches_a_deployable_that_serves_it(
    settings: object, sample: object
) -> None:
    del settings, sample
    everything = _operations(create_service_app("all"))
    served = {name: _operations(create_deployable_app(name)) for name in all_deployables()}

    misrouted = []
    for method, path in sorted(everything):
        deployable = deployable_for("GET" if method == "WS" else method, _concrete(path))
        if deployable is None or (method, path) not in served[deployable]:
            misrouted.append((method, path, deployable))

    assert misrouted == []
    assert deployable_for("POST", "/sample/notes") == "sample"
    assert deployable_for("GET", "/auth/sample-greeting") == "identity"


def test_extension_rules_are_rendered_after_the_community_rules(sample: object) -> None:
    del sample
    community = CADDYFILE.read_text(encoding="utf-8").split(
        "\t\t# BEGIN generated routes (make gateway)\n", 1
    )[1]
    community = community.split("\t\t# END generated routes\n", 1)[0]
    rendered = render_caddy_routes()
    matcher = "\t\t@sample {\n\t\t\tpath_regexp ^/sample(/|$)\n\t\t}\n"
    proxy = rendered[rendered.index("\t\t\treverse_proxy @sample {") :].split("\t\t\trespond 404")[
        0
    ]

    assert "\t\t\t\t\tname sample\n" in proxy
    assert rendered.index(matcher) > rendered.index("\t\t@studies {")
    assert rendered.index(proxy) > rendered.index("\t\t\treverse_proxy @studies {")
    assert rendered.replace(matcher, "").replace(proxy, "") == community


def test_the_render_script_writes_and_checks_another_caddyfile(
    sample: ExtensionSite, tmp_path: Path
) -> None:
    overlay = tmp_path / "Caddyfile"
    overlay.write_text(CADDYFILE.read_text(encoding="utf-8"), encoding="utf-8")

    written = _render(sample, "--caddyfile", str(overlay))
    checked = _render(sample, "--caddyfile", str(overlay), "--check")
    community = _render(sample, "--check")

    assert written.returncode == 0, written.stderr
    assert written.stdout == f"{overlay} routes rendered (extensions: sample)\n"
    assert "path_regexp ^/sample(/|$)" in overlay.read_text(encoding="utf-8")
    assert checked.returncode == 0, checked.stderr
    assert community.returncode == 1
    assert community.stderr == (
        "deploy/community/Caddyfile is stale (extensions: sample); run make gateway\n"
    )


def test_the_render_script_names_a_missing_generated_block(
    sample: ExtensionSite, tmp_path: Path
) -> None:
    overlay = tmp_path / "Caddyfile"
    overlay.write_text(":80 {\n\trespond 404\n}\n", encoding="utf-8")

    result = _render(sample, "--caddyfile", str(overlay))

    assert result.returncode == 1
    assert "needs exactly one generated block" in result.stderr
    assert overlay.read_text(encoding="utf-8") == ":80 {\n\trespond 404\n}\n"


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("rule_clash", "names a gateway rule 'identity'"),
        ("stray_rule", r"sends '\^/stray\$' to the unknown deployable 'nowhere'"),
        ("unportable_rule", "gives gateway rule 'unportable' a pattern or method the Caddyfile"),
    ],
)
def test_an_invalid_gateway_rule_stops_rendering_and_startup(
    settings: object, extension_site: ExtensionSite, variant: str, message: str
) -> None:
    del settings
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(variant)

    for start in (all_rules, render_caddy_routes, lambda: create_deployable_app("platform")):
        with pytest.raises(ExtensionError, match=message):
            start()
