"""Gateway routing: which deployable answers a request, and the Caddy config for it.

The table is the single source for the proxy configuration. ``render_caddy_routes``
turns it into the ``route`` block of ``deploy/community/Caddyfile``, and the test
suite checks that every route of the all-in-one application reaches a deployable
that serves it. Enabled extensions add deployables and rules after the community
ones (``all_deployables``, ``all_rules``); without extensions both are the
community tables.
"""

import re
from dataclasses import dataclass, field

from sixsentences_server import extensions
from sixsentences_server.extensions import ExtensionError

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


ALL_IN_ONE = "all"
_DEPLOYABLE_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
_RULE_NAME = re.compile(r"[a-z][a-z0-9_]*")
_METHOD = re.compile(r"[A-Z]+")
_UNPORTABLE_PATTERN = re.compile(r"""[\s"`{}#]|\(\?(?:[=!]|<[=!]|P=)|\\[1-9]""")


def all_deployables() -> dict[str, tuple[str, ...]]:
    """The community deployables, then those the enabled extensions declare.

    An extension deployable holds no community service package: it serves its
    health checks and the extension routers mounted on it. Its name becomes a
    host name and a ``SIX_SERVICE`` value, so it must be new and DNS-safe.
    """
    found = dict(DEPLOYABLES)
    owners = dict.fromkeys(DEPLOYABLES, "the community")
    for extension in extensions.loaded():
        for name in extension.deployables:
            if name in owners:
                raise ExtensionError(
                    f"extension {extension.name!r} declares the deployable {name!r}, "
                    f"which {owners[name]} already declares"
                )
            if name == ALL_IN_ONE or not _DEPLOYABLE_NAME.fullmatch(name):
                raise ExtensionError(
                    f"extension {extension.name!r} declares the deployable {name!r}; use "
                    f"lower-case letters, digits and hyphens, and not {ALL_IN_ONE!r}"
                )
            owners[name] = f"extension {extension.name!r}"
            found[name] = ()
    return found


def all_rules() -> tuple[GatewayRule, ...]:
    """The community rules, then the rules of each enabled extension in listed order.

    The first matching rule wins, so an extension rule routes only paths that no
    community rule claims.
    """
    deployables = all_deployables()
    names = {rule.name for rule in RULES}
    rules = list(RULES)
    for extension in extensions.loaded():
        for rule in extension.gateway_rules:
            _check_rule(extension.name, rule, names, deployables)
            names.add(rule.name)
            rules.append(rule)
    return tuple(rules)


def _check_rule(
    owner: str, rule: object, taken: set[str], deployables: dict[str, tuple[str, ...]]
) -> None:
    """Refuse a rule that the generated Caddy configuration cannot express.

    Caddy matches with RE2 and reads the pattern as one Caddyfile token, so a
    pattern keeps to what both Python and RE2 understand and needs no quoting.
    """
    if not isinstance(rule, GatewayRule):
        raise ExtensionError(f"extension {owner!r} lists {rule!r} as a gateway rule")
    if rule.name in taken or not _RULE_NAME.fullmatch(rule.name):
        raise ExtensionError(
            f"extension {owner!r} names a gateway rule {rule.name!r}; rule names are "
            "unique and use lower-case letters, digits and underscores"
        )
    if rule.deployable not in deployables:
        raise ExtensionError(
            f"extension {owner!r} sends {rule.pattern!r} to the unknown deployable "
            f"{rule.deployable!r}"
        )
    if _UNPORTABLE_PATTERN.search(rule.pattern) or not all(
        _METHOD.fullmatch(method) for method in rule.methods
    ):
        raise ExtensionError(
            f"extension {owner!r} gives gateway rule {rule.name!r} a pattern or method the "
            "Caddyfile cannot carry: patterns have no whitespace, quotes, braces, '#', "
            "lookaround or backreference, and methods are upper-case HTTP methods"
        )
    try:
        re.compile(rule.pattern)
    except re.error as exc:
        raise ExtensionError(
            f"extension {owner!r} gives gateway rule {rule.name!r} an invalid pattern: {exc}"
        ) from exc


def deployable_for(method: str, path: str) -> str | None:
    """Return the deployable that answers ``method path``, or None if no rule matches."""
    for rule in all_rules():
        if rule.matches(method, path):
            return rule.deployable
    return None


UPSTREAM_REFRESH = "5s"


def render_caddy_routes(indent: str = "\t\t") -> str:
    """Render ``all_rules()`` as Caddy named matchers plus one ordered ``route`` block.

    Every route resolves its deployable through DNS on a short refresh, so the
    gateway balances across however many replicas Compose runs and picks up a
    scaled service without a reload.
    """
    matchers = []
    proxies = []
    for rule in all_rules():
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
