"""Gateway routing: which deployable answers a request, and the Caddy config for it.

The table is the single source for the proxy configuration. ``render_caddy_routes``
turns it into the ``route`` block of ``deploy/community/Caddyfile``, and the test
suite checks that every route of the all-in-one application reaches a deployable
that serves it.
"""

import re
from dataclasses import dataclass, field

# Deployables and the service packages each one serves. Review and assistant share
# the run aggregate (chat turns live on runs), so they deploy together for now.
DEPLOYABLES: dict[str, tuple[str, ...]] = {
    "identity": ("identity",),
    "library": ("library",),
    "research": ("review", "assistant"),
    "writing": ("writing",),
    "datahub": ("datahub",),
    "studies": ("studies",),
    "platform": ("platform",),
}

SERVICE_PORT = 8000


@dataclass(frozen=True)
class GatewayRule:
    """One ordered rule; the first rule matching method and path wins."""

    name: str
    pattern: str
    deployable: str
    methods: frozenset[str] = field(default_factory=frozenset)

    def matches(self, method: str, path: str) -> bool:
        """Whether a request with this method and API path is routed by this rule."""
        if self.methods and method.upper() not in self.methods:
            return False
        return re.search(self.pattern, path) is not None


RULES: tuple[GatewayRule, ...] = (
    GatewayRule("platform_health", r"^/health(/ready)?$", "platform"),
    GatewayRule("platform_openapi", r"^/public-api/openapi\.json$", "platform"),
    GatewayRule("platform_usage", r"^/usage/estimate$", "platform"),
    GatewayRule("platform_export", r"^/auth/account/export$", "platform", frozenset({"POST"})),
    GatewayRule("platform_erasure", r"^/auth/account$", "platform", frozenset({"DELETE"})),
    GatewayRule(
        "identity",
        r"^/(auth|webhooks)(/|$)|^/orgs/current/users(/|$)"
        r"|^/browser-capture/(pair|pair/exchange|device/revoke|devices)(/|$)",
        "identity",
    ),
    GatewayRule("identity_projects", r"^/projects$", "identity"),
    GatewayRule(
        "identity_project", r"^/projects/[^/]+$", "identity", frozenset({"PATCH", "DELETE"})
    ),
    GatewayRule("datahub_analyses", r"^/projects/[^/]+/analyses$", "datahub", frozenset({"POST"})),
    GatewayRule("library_runs", r"^/runs/[^/]+/(documents$|reference-connectors/)", "library"),
    GatewayRule(
        "research",
        r"^/(runs|agent/turns|companion/paper-chats)(/|$)|^/projects/|^/public/runs/"
        r"|^/screening-methods$|^/models$|^/mcp$",
        "research",
    ),
    GatewayRule(
        "library",
        r"^/(documents|library|imports|reference-connectors|zotero|browser-capture)(/|$)"
        r"|^/orgs/current/documents$",
        "library",
    ),
    GatewayRule("writing", r"^/(writer|knowledge)(/|$)|^/public/writer/", "writing"),
    GatewayRule(
        "datahub",
        r"^/(datasets|figures|repository-connections|repository-analyses|analyses)(/|$)",
        "datahub",
    ),
    GatewayRule(
        "studies", r"^/(surveys|interviews|voice)(/|$)|^/public/(surveys|talk)/", "studies"
    ),
)


def deployable_for(method: str, path: str) -> str | None:
    """Return the deployable that answers ``method path``, or None if no rule matches."""
    for rule in RULES:
        if rule.matches(method, path):
            return rule.deployable
    return None


UPSTREAM_REFRESH = "5s"


def render_caddy_routes(indent: str = "\t\t") -> str:
    """Render the table as Caddy named matchers plus one ordered ``route`` block.

    Every route resolves its deployable through DNS on a short refresh, so the
    gateway balances across however many replicas Compose runs and picks up a
    scaled service without a reload.
    """
    matchers = []
    proxies = []
    for rule in RULES:
        lines = [f"{indent}@{rule.name} {{"]
        if rule.methods:
            lines.append(f"{indent}\tmethod {' '.join(sorted(rule.methods))}")
        lines.append(f"{indent}\tpath_regexp {rule.pattern}")
        lines.append(f"{indent}}}")
        matchers.append("\n".join(lines))
        proxies.append(
            f"{indent}\treverse_proxy @{rule.name} {{\n"
            f"{indent}\t\tdynamic a {{\n"
            f"{indent}\t\t\tname {rule.deployable}\n"
            f"{indent}\t\t\tport {SERVICE_PORT}\n"
            f"{indent}\t\t\trefresh {UPSTREAM_REFRESH}\n"
            f"{indent}\t\t\tversions ipv4\n"
            f"{indent}\t\t}}\n"
            f"{indent}\t\timport api_upstream\n"
            f"{indent}\t}}"
        )
    return (
        "\n".join(matchers)
        + f"\n{indent}route {{\n"
        + "\n".join(proxies)
        + f"\n{indent}\trespond 404\n{indent}}}\n"
    )
