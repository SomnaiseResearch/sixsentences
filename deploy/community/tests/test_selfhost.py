"""Structural tests for the simple self-hosted deployment."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
COMMUNITY = ROOT / "deploy" / "community"
COMPOSE = ROOT / "compose.yaml"


def read_env(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line or raw_line.startswith("#"):
            continue
        key, separator, value = raw_line.partition("=")
        if separator:
            result[key] = value
    return result


PROFILES = ("services", "all-in-one")
AUTOSCALE = "services,autoscale"
_MODELS: dict[str, dict[str, Any]] = {}


def compose_model(case: unittest.TestCase, profile: str) -> dict[str, Any]:
    """The Compose model Docker resolves for one profile of a local deployment."""
    if shutil.which("docker") is None:
        case.skipTest("docker is not installed")
    if profile not in _MODELS:
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / "selfhost.env"
            subprocess.run(
                ["bash", str(COMMUNITY / "init-env.sh"), "--local", "--output", str(env_file)],
                check=True,
                capture_output=True,
            )
            text = env_file.read_text(encoding="utf-8").replace(
                "COMPOSE_PROFILES=services", f"COMPOSE_PROFILES={profile}"
            )
            env_file.write_text(text, encoding="utf-8")
            resolved = subprocess.run(
                ["docker", "compose", "--env-file", str(env_file), "--file", str(COMPOSE),
                 "config", "--format", "json"],
                check=True,
                capture_output=True,
                text=True,
                env={key: value for key, value in os.environ.items() if not key.startswith("COMPOSE_")},
            )
        _MODELS[profile] = json.loads(resolved.stdout)
    return _MODELS[profile]


def application_services(services: dict[str, Any]) -> list[str]:
    return [
        name for name in services if name not in {"postgres", "migrate", "latex", "web", "proxy"}
    ]


def service_block(source: str, name: str) -> str:
    """Return the body of one top-level Compose service definition."""
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  \S|^\S|\Z)", source)
    if match is None:
        raise AssertionError(f"compose.yaml defines no {name} service")
    return match.group(1)


def dockerfile_args(path: Path) -> dict[str, str]:
    return dict(re.findall(r"(?m)^ARG (TECTONIC_[A-Z0-9_]+)=(\S+)$", path.read_text(encoding="utf-8")))


class SelfHostDeploymentTests(unittest.TestCase):
    def test_latex_service_is_internal_hardened_and_cached(self) -> None:
        source = COMPOSE.read_text(encoding="utf-8")
        latex = service_block(source, "latex")
        self.assertIn("image: ${SIX_LATEX_IMAGE:-sixsentences-community-latex:local}", latex)
        self.assertIn("context: ./services/latex", latex)
        for setting in (
            "read_only: true",
            "init: true",
            "no-new-privileges:true",
            "cap_drop:\n      - ALL",
            "logging: *default-logging",
            "- latex_cache:/cache",
            "- /tmp:size=",
            '"/usr/local/bin/latex-service", "healthcheck"',
        ):
            self.assertIn(setting, latex)
        self.assertNotIn("ports:", latex)
        self.assertNotIn("profiles:", latex)
        networks = latex.split("    networks:\n", 1)[1]
        self.assertIn("backend:", networks)
        self.assertIn("egress:\n        gw_priority: 1", networks)
        self.assertNotIn("frontend", networks)
        self.assertRegex(source.split("\nvolumes:\n", 1)[1], r"(?m)^  latex_cache:$")

    def test_services_and_workers_reach_latex_without_waiting_for_it(self) -> None:
        for profile in PROFILES:
            services = compose_model(self, profile)["services"]
            self.assertIn("latex", services)
            for name in application_services(services):
                with self.subTest(profile=profile, service=name):
                    service = services[name]
                    self.assertEqual(
                        service["environment"]["SIX_LATEX_SERVICE_URL"], "http://latex:8080"
                    )
                    self.assertNotIn("latex", service.get("depends_on", {}))
            self.assertNotIn("SIX_LATEX_SERVICE_URL", services["migrate"]["environment"])

    def test_latex_image_pins_its_bases_and_the_api_tectonic_release(self) -> None:
        dockerfile = ROOT / "services" / "latex" / "Dockerfile"
        source = dockerfile.read_text(encoding="utf-8")
        bases = re.findall(r"(?m)^FROM (?:--platform=\S+ )?(\S+)", source)
        self.assertGreaterEqual(len(bases), 2)
        for base in bases:
            self.assertRegex(base, r"@sha256:[0-9a-f]{64}$")
        self.assertIn("sha256sum --check --strict", source)
        self.assertIn("CGO_ENABLED=0", source)
        self.assertIn("-trimpath", source)
        self.assertRegex(source, r"(?m)^USER latex$")
        self.assertRegex(source, r"(?m)^HEALTHCHECK ")
        tectonic = dockerfile_args(dockerfile)
        self.assertEqual(
            set(tectonic), {"TECTONIC_VERSION", "TECTONIC_SHA256_AMD64", "TECTONIC_SHA256_ARM64"}
        )
        self.assertRegex(tectonic["TECTONIC_SHA256_AMD64"], r"^[0-9a-f]{64}$")
        self.assertRegex(tectonic["TECTONIC_SHA256_ARM64"], r"^[0-9a-f]{64}$")

    def test_api_image_leaves_tex_to_the_latex_service(self) -> None:
        source = (ROOT / "services" / "api" / "Dockerfile").read_text(encoding="utf-8").lower()
        instructions = "\n".join(
            line for line in source.splitlines() if not line.lstrip().startswith("#")
        )
        for toolchain in ("tectonic", "texlive", "synctex"):
            self.assertNotIn(toolchain, instructions)
        self.assertIn("ffmpeg", instructions)

    def test_compose_keeps_state_internal_in_both_profiles(self) -> None:
        source = COMPOSE.read_text(encoding="utf-8")
        for volume in ("postgres_data", "app_data", "privacy_data", "caddy_data"):
            self.assertIn(f"{volume}:", source)
        self.assertIn("internal: true", source)
        self.assertIn("POSTGRES_PASSWORD:?", source)
        self.assertIn("SIX_CONNECTOR_ENCRYPTION_KEY:?", source)
        for profile in PROFILES:
            with self.subTest(profile=profile):
                services = compose_model(self, profile)["services"]
                postgres = services["postgres"]
                self.assertNotIn("ports", postgres)
                self.assertEqual(set(postgres["networks"]), {"backend"})
                for name in application_services(services):
                    self.assertNotIn("ports", services[name])
                    self.assertEqual(set(services[name]["networks"]), {"backend", "egress"}, name)
                    self.assertEqual(services[name]["networks"]["egress"]["gw_priority"], 1)
                self.assertIn("ports", services["proxy"])

    def test_profiles_select_one_process_per_service_or_one_for_all(self) -> None:
        expected = {
            "services": {
                "identity", "library", "research", "writing", "datahub", "studies", "platform",
                "worker-chat", "worker-research", "worker-background",
            },
            "all-in-one": {"api", "worker"},
        }
        for profile, application in expected.items():
            with self.subTest(profile=profile):
                services = compose_model(self, profile)["services"]
                self.assertEqual(
                    set(services), {"postgres", "migrate", "latex", "web", "proxy", *application}
                )
                for name in application:
                    if name.startswith("worker"):
                        continue
                    expected_service = "all" if name == "api" else name
                    self.assertEqual(services[name]["environment"]["SIX_SERVICE"], expected_service)
        api = compose_model(self, "all-in-one")["services"]["api"]
        self.assertEqual(
            set(api["networks"]["backend"]["aliases"]),
            {"identity", "library", "research", "writing", "datahub", "studies", "platform"},
        )

    def test_api_services_check_the_legal_versions_the_web_build_shows(self) -> None:
        for profile in PROFILES:
            with self.subTest(profile=profile):
                services = compose_model(self, profile)["services"]
                shown = services["web"]["build"]["args"]
                api_services = [
                    name for name, service in services.items()
                    if "SIX_SERVICE" in service.get("environment", {})
                ]
                self.assertTrue(api_services)
                for name in api_services:
                    environment = services[name]["environment"]
                    for document in ("TERMS", "PRIVACY", "DPA"):
                        self.assertEqual(
                            environment[f"SIX_{document}_VERSION"],
                            shown[f"NEXT_PUBLIC_{document}_VERSION"],
                            (name, document),
                        )

    def test_autoscaler_runs_only_in_the_autoscale_profile(self) -> None:
        for profile in PROFILES:
            with self.subTest(profile=profile):
                self.assertNotIn("autoscaler", compose_model(self, profile)["services"])
        services = compose_model(self, AUTOSCALE)["services"]
        self.assertEqual(
            set(services) - set(compose_model(self, "services")["services"]), {"autoscaler"}
        )
        self.assertEqual(services["autoscaler"]["profiles"], ["autoscale"])
        block = service_block(COMPOSE.read_text(encoding="utf-8"), "autoscaler")
        self.assertIn("profiles: [autoscale]", block)
        self.assertIn("context: ./services/autoscaler", block)
        self.assertIn(
            "image: ${SIX_AUTOSCALER_IMAGE:-sixsentences-community-autoscaler:local}", block
        )

    def test_autoscaler_is_hardened_internal_and_holds_the_docker_socket(self) -> None:
        autoscaler = compose_model(self, AUTOSCALE)["services"]["autoscaler"]
        self.assertEqual(autoscaler["cap_drop"], ["ALL"])
        self.assertNotIn("cap_add", autoscaler)
        self.assertIs(autoscaler["read_only"], True)
        self.assertIn("no-new-privileges:true", autoscaler["security_opt"])
        self.assertNotIn("privileged", autoscaler)
        self.assertEqual(set(autoscaler["networks"]), {"backend"})
        self.assertNotIn("ports", autoscaler)
        self.assertEqual(autoscaler["restart"], "unless-stopped")
        self.assertEqual(autoscaler["logging"]["driver"], "json-file")
        self.assertEqual(
            [(volume["type"], volume["source"], volume["target"]) for volume in autoscaler["volumes"]],
            [("bind", "/var/run/docker.sock", "/var/run/docker.sock")],
        )
        self.assertTrue(any(mount.startswith("/tmp:") for mount in autoscaler["tmpfs"]))
        self.assertEqual(
            autoscaler["healthcheck"]["test"], ["CMD", "/usr/local/bin/autoscaler", "healthcheck"]
        )
        environment = autoscaler["environment"]
        self.assertEqual(environment["SIX_JOBS_WORKER_CONCURRENCY"], "2")
        self.assertTrue(all(name.startswith(("AUTOSCALER_", "SIX_JOBS_")) for name in environment))
        self.assertFalse(
            {"POSTGRES_PASSWORD", "SIX_DATABASE_URL", "SIX_CONNECTOR_ENCRYPTION_KEY"} & set(environment)
        )

    def test_autoscaler_image_pins_its_bases_and_builds_a_static_binary(self) -> None:
        source = (ROOT / "services" / "autoscaler" / "Dockerfile").read_text(encoding="utf-8")
        bases = re.findall(r"(?m)^FROM (?:--platform=\S+ )?(\S+)", source)
        self.assertEqual(len(bases), 2)
        for base in bases:
            self.assertRegex(base, r"@sha256:[0-9a-f]{64}$")
        self.assertTrue(bases[1].startswith("gcr.io/distroless/static-"), bases[1])
        self.assertIn("CGO_ENABLED=0", source)
        self.assertIn("-trimpath", source)
        self.assertRegex(source, r"(?m)^HEALTHCHECK .*\n\s+CMD \[\"/usr/local/bin/autoscaler\", \"healthcheck\"\]")
        self.assertNotRegex(source, r"(?m)^USER ")

    def test_proxy_listens_on_the_configured_bind_address(self) -> None:
        source = COMPOSE.read_text(encoding="utf-8")
        proxy = source.split("\n  proxy:\n", 1)[1]
        ports = proxy.split("    ports:\n", 1)[1].split("    volumes:", 1)[0]
        mappings = [line.strip() for line in ports.splitlines() if line.strip()]
        self.assertEqual(len(mappings), 3)
        for mapping in mappings:
            self.assertTrue(mapping.startswith('- "${SIX_BIND_ADDRESS:-0.0.0.0}:'), mapping)

    def test_workers_start_after_migration_without_waiting_for_api_readiness(self) -> None:
        lanes = {"worker": "all", "worker-chat": "chat", "worker-research": "research",
                 "worker-background": "background"}
        for profile in PROFILES:
            services = compose_model(self, profile)["services"]
            for name in (n for n in services if n.startswith("worker")):
                with self.subTest(profile=profile, worker=name):
                    worker = services[name]
                    self.assertEqual(
                        worker["depends_on"]["migrate"]["condition"],
                        "service_completed_successfully",
                    )
                    self.assertEqual(set(worker["depends_on"]), {"migrate"})
                    self.assertEqual(worker["environment"]["SIX_JOBS_WORKER_LANE"], lanes[name])
                    heartbeat = (
                        "job-worker-heartbeat" if lanes[name] == "all"
                        else f"job-worker-{lanes[name]}-heartbeat"
                    )
                    self.assertIn(f"/tmp/{heartbeat}", " ".join(worker["healthcheck"]["test"]))

    def test_the_shared_python_image_is_built_once_by_migrate(self) -> None:
        source = COMPOSE.read_text(encoding="utf-8")
        self.assertEqual(source.count("dockerfile: services/api/Dockerfile"), 1)
        migrate = source.split("\n  migrate:\n", 1)[1].split("\n  ops:\n", 1)[0]
        self.assertIn("dockerfile: services/api/Dockerfile", migrate)
        self.assertNotRegex(migrate, r"(?m)^    profiles:")

    def test_proxy_forwards_the_client_address_only_from_trusted_proxies(self) -> None:
        source = (COMMUNITY / "Caddyfile").read_text(encoding="utf-8")
        global_options = source.split("\n}\n", 1)[0]
        self.assertIn("trusted_proxies static {$SIX_TRUSTED_PROXIES:127.0.0.1/32}", global_options)
        self.assertIn("trusted_proxies_strict", global_options)
        self.assertIn("client_ip_headers X-Forwarded-For", global_options)
        upstream = source.split("(api_upstream) {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("header_up X-Forwarded-For {client_ip}", upstream)
        proxy = service_block(COMPOSE.read_text(encoding="utf-8"), "proxy")
        self.assertIn("SIX_TRUSTED_PROXIES: ${SIX_TRUSTED_PROXIES:-}", proxy)

    def test_public_proxy_routes_api_prefixes_without_logging_capability_urls(self) -> None:
        source = (COMMUNITY / "Caddyfile").read_text(encoding="utf-8")
        self.assertIn("@api path /api /api/*", source)
        self.assertIn("reverse_proxy web:3000", source)
        self.assertIn("max_size 167772160", source)
        self.assertIn("flush_interval -1", source)
        api_block = source.split("handle @api {", 1)[1].split("\n\t}\n", 1)[0]
        self.assertNotIn("encode ", api_block)
        self.assertIn("uri strip_prefix /api", api_block)
        self.assertIn("# BEGIN generated routes (make gateway)", api_block)
        for deployable in ("identity", "library", "research", "writing", "datahub", "studies", "platform"):
            self.assertRegex(
                api_block,
                rf"reverse_proxy @[a-z_]+ {{\s+dynamic a {{\s+name {deployable}\s+port 8000\s+refresh 5s",
            )
        self.assertEqual(api_block.count("import api_upstream"), api_block.count("reverse_proxy @"))
        self.assertEqual(api_block.count("dynamic a {"), api_block.count("reverse_proxy @"))
        self.assertIn("respond 404", api_block)
        self.assertIn("Referrer-Policy no-referrer", source)
        self.assertNotRegex(source, r"(?m)^\s*log\s*\{")

    def test_no_commercial_or_hosted_account_surface_is_configured(self) -> None:
        files = [
            COMPOSE,
            ROOT / ".env.selfhost.example",
            *sorted(
                path
                for path in COMMUNITY.rglob("*")
                if path.is_file() and path.suffix in {"", ".md", ".py", ".sh"}
            ),
        ]
        text = "\n".join(path.read_text(encoding="utf-8") for path in files).casefold()
        denied = (
            "str" + "ipe",
            "bill" + "ing_portal",
            "check" + "out_session",
            "top" + "up",
            "wait" + "list",
            "rs" + "ync",
        )
        self.assertEqual([term for term in denied if term in text], [])

    def test_init_generates_distinct_secrets_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "deployment.env"
            command = [
                "bash",
                str(COMMUNITY / "init-env.sh"),
                "--domain",
                "research.example.org",
                "--output",
                str(target),
            ]
            first = subprocess.run(command, check=False, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            mode = stat.S_IMODE(target.stat().st_mode)
            self.assertEqual(mode, 0o600)
            values = read_env(target)
            self.assertEqual(values["SIX_ALLOW_INSECURE_LOCAL_HTTP"], "false")
            self.assertRegex(values["POSTGRES_PASSWORD"], r"^[0-9a-f]{64}$")
            self.assertRegex(values["SIX_ERASURE_LEDGER_HMAC_KEY"], r"^[0-9a-f]{64}$")
            self.assertRegex(values["SIX_CONNECTOR_ENCRYPTION_KEY"], r"^[A-Za-z0-9_-]{43}=?$")
            self.assertNotEqual(values["POSTGRES_PASSWORD"], values["SIX_ERASURE_LEDGER_HMAC_KEY"])
            self.assertEqual(values["SIX_PUBMED_ENABLED"], "false")
            self.assertEqual(values["SIX_PUBMED_EMAIL"], "")
            self.assertEqual(values["SIX_PUBMED_API_KEY"], "")
            self.assertEqual(values["SIX_TYPESAFE_API_KEY"], "")
            second = subprocess.run(command, check=False, capture_output=True, text=True)
            self.assertNotEqual(second.returncode, 0)

            # Validate the generated configuration against an isolated backup parent,
            # not the host's administrator-owned default backup directory.
            self.assertEqual(values["SIX_BACKUP_DIR"], "/var/backups/sixsentences-community")
            target.write_text(
                target.read_text(encoding="utf-8").replace(
                    f"SIX_BACKUP_DIR={values['SIX_BACKUP_DIR']}",
                    f"SIX_BACKUP_DIR={Path(directory).resolve() / 'backups'}",
                ),
                encoding="utf-8",
            )

            if shutil.which("docker") is not None:
                version = subprocess.run(
                    ["docker", "compose", "version"],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if version.returncode == 0:
                    preflight = subprocess.run(
                        ["bash", str(COMMUNITY / "preflight.sh"), str(target)],
                        cwd=ROOT,
                        check=False,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "LC_ALL": "C"},
                    )
                    self.assertEqual(preflight.returncode, 0, preflight.stderr)

            local_target = Path(directory) / "local.env"
            home = Path(directory) / "home"
            local = subprocess.run(
                [
                    "bash",
                    str(COMMUNITY / "init-env.sh"),
                    "--local",
                    "--output",
                    str(local_target),
                ],
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "HOME": str(home)},
            )
            self.assertEqual(local.returncode, 0, local.stderr)
            local_values = read_env(local_target)
            self.assertEqual(local_values["SIX_ALLOW_INSECURE_LOCAL_HTTP"], "true")
            self.assertEqual(local_values["SIX_BIND_ADDRESS"], "127.0.0.1")
            self.assertEqual(local_values["SIX_ENFORCE_LEGAL_ACCEPTANCE"], "false")
            self.assertEqual(local_values["SIX_BACKUP_DIR"], f"{home}/sixsentences-backups")
            self.assertEqual(values["SIX_BIND_ADDRESS"], "0.0.0.0")
            self.assertEqual(values["SIX_ENFORCE_LEGAL_ACCEPTANCE"], "true")
            self.assertEqual(values["SIX_BACKUP_DIR"], "/var/backups/sixsentences-community")

    def test_preflight_keeps_a_local_workspace_on_loopback(self) -> None:
        if shutil.which("docker") is None:
            self.skipTest("docker is not installed")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "local.env"
            created = subprocess.run(
                ["bash", str(COMMUNITY / "init-env.sh"), "--local", "--output", str(target)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            source = target.read_text(encoding="utf-8")
            target.write_text(
                source.replace("SIX_BIND_ADDRESS=127.0.0.1", "SIX_BIND_ADDRESS=0.0.0.0"),
                encoding="utf-8",
            )
            target.chmod(0o600)
            preflight = subprocess.run(
                ["bash", str(COMMUNITY / "preflight.sh"), str(target)],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "LC_ALL": "C"},
            )
            self.assertNotEqual(preflight.returncode, 0)
            self.assertIn("loopback", preflight.stderr)

    def test_preflight_requires_an_explicit_topology(self) -> None:
        if shutil.which("docker") is None:
            self.skipTest("docker is not installed")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "local.env"
            subprocess.run(
                ["bash", str(COMMUNITY / "init-env.sh"), "--local", "--output", str(target)],
                check=True,
                capture_output=True,
            )
            self.assertEqual(read_env(target)["COMPOSE_PROFILES"], "services")
            source = target.read_text(encoding="utf-8")
            for replacement, message in (
                ("", "COMPOSE_PROFILES is missing"),
                ("COMPOSE_PROFILES=everything\n", "must be services or all-in-one"),
            ):
                with self.subTest(replacement=replacement):
                    target.write_text(
                        source.replace("COMPOSE_PROFILES=services\n", replacement), encoding="utf-8"
                    )
                    target.chmod(0o600)
                    result = subprocess.run(
                        ["bash", str(COMMUNITY / "preflight.sh"), str(target)],
                        cwd=ROOT,
                        check=False,
                        capture_output=True,
                        text=True,
                        env={key: value for key, value in os.environ.items() if not key.startswith("COMPOSE_")},
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr)

    def test_preflight_accepts_the_autoscaler_only_with_the_services_topology(self) -> None:
        if shutil.which("docker") is None:
            self.skipTest("docker is not installed")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "local.env"
            subprocess.run(
                ["bash", str(COMMUNITY / "init-env.sh"), "--local", "--output", str(target)],
                check=True,
                capture_output=True,
            )
            source = re.sub(
                r"(?m)^SIX_BACKUP_DIR=.*$",
                f"SIX_BACKUP_DIR={Path(directory).resolve() / 'backups'}",
                target.read_text(encoding="utf-8"),
            )
            for profiles, message in (
                ("services,autoscale", ""),
                ("all-in-one,autoscale", "the autoscale profile scales the services topology"),
            ):
                with self.subTest(profiles=profiles):
                    target.write_text(
                        source.replace("COMPOSE_PROFILES=services\n", f"COMPOSE_PROFILES={profiles}\n"),
                        encoding="utf-8",
                    )
                    target.chmod(0o600)
                    result = subprocess.run(
                        ["bash", str(COMMUNITY / "preflight.sh"), str(target)],
                        cwd=ROOT,
                        check=False,
                        capture_output=True,
                        text=True,
                        env={key: value for key, value in os.environ.items() if not key.startswith("COMPOSE_")},
                    )
                    if message:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(message, result.stderr)
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)

    def test_only_local_mode_addresses_legal_documents_on_loopback(self) -> None:
        """The web client omits legal navigation when the legal base is a loopback URL."""
        with tempfile.TemporaryDirectory() as directory:
            local_target = Path(directory) / "local.env"
            tls_target = Path(directory) / "tls.env"
            for arguments, target in (
                (["--local"], local_target),
                (["--domain", "research.example.org"], tls_target),
            ):
                created = subprocess.run(
                    ["bash", str(COMMUNITY / "init-env.sh"), *arguments, "--output", str(target)],
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(created.returncode, 0, created.stderr)
            self.assertEqual(read_env(local_target)["SIX_LEGAL_BASE_URL"], "http://localhost/legal")

            published = "SIX_LEGAL_BASE_URL=https://research.example.org/legal\n"
            tls_source = tls_target.read_text(encoding="utf-8")
            self.assertIn(published, tls_source)
            tls_source = re.sub(
                r"(?m)^SIX_BACKUP_DIR=.*$",
                f"SIX_BACKUP_DIR={Path(directory) / 'backups'}",
                tls_source,
            )
            tls_target.write_text(
                tls_source.replace(published, "SIX_LEGAL_BASE_URL=http://localhost/legal\n"),
                encoding="utf-8",
            )
            refused = subprocess.run(
                ["bash", str(COMMUNITY / "preflight.sh"), str(tls_target)],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("SIX_LEGAL_BASE_URL", refused.stderr)

    def test_web_http_exception_is_explicit_and_loopback_only(self) -> None:
        source = (ROOT / "apps" / "web" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn('ARG SIX_ALLOW_INSECURE_LOCAL_HTTP="false"', source)
        self.assertIn("http://localhost", source)
        self.assertIn("http://127.0.0.1", source)
        self.assertIn('test "$SIX_ALLOW_INSECURE_LOCAL_HTTP" = "true"', source)
        self.assertNotIn("http://*", source)

    def test_web_build_accepts_same_origin_defaults_and_rejects_unsafe_addresses(self) -> None:
        source = (ROOT / "apps" / "web" / "Dockerfile").read_text(encoding="utf-8")
        start = source.index("RUN validate_public_url() {") + len("RUN ")
        end = source.index("\nENV NEXT_PUBLIC_SIX_API_URL=", start)
        script = source[start:end].replace("\\\n", "")
        released = {
            "NEXT_PUBLIC_SIX_API_URL": "",
            "NEXT_PUBLIC_APP_URL": "",
            "NEXT_PUBLIC_LEGAL_BASE_URL": "/legal",
            "SIX_ALLOW_INSECURE_LOCAL_HTTP": "false",
            "NEXT_PUBLIC_TERMS_VERSION": "community-operator-v1",
            "NEXT_PUBLIC_PRIVACY_VERSION": "community-operator-v1",
            "NEXT_PUBLIC_DPA_VERSION": "community-operator-v1",
        }
        tls = {
            "NEXT_PUBLIC_SIX_API_URL": "https://research.example.org/api",
            "NEXT_PUBLIC_APP_URL": "https://research.example.org",
            "NEXT_PUBLIC_LEGAL_BASE_URL": "https://research.example.org/legal",
        }
        local = {
            "NEXT_PUBLIC_SIX_API_URL": "http://localhost/api",
            "NEXT_PUBLIC_APP_URL": "http://localhost",
            "NEXT_PUBLIC_LEGAL_BASE_URL": "http://localhost/legal",
            "SIX_ALLOW_INSECURE_LOCAL_HTTP": "true",
        }
        cases = [
            ("released any-origin image", {}, 0),
            ("explicit TLS origins", tls, 0),
            ("same-origin API path", {"NEXT_PUBLIC_SIX_API_URL": "/api"}, 0),
            ("loopback HTTP with the opt-in", local, 0),
            ("missing legal location", {"NEXT_PUBLIC_LEGAL_BASE_URL": ""}, 1),
            (
                "loopback HTTP without the opt-in",
                {**local, "SIX_ALLOW_INSECURE_LOCAL_HTTP": "false"},
                1,
            ),
            (
                "public HTTP with the opt-in",
                {**local, "NEXT_PUBLIC_SIX_API_URL": "http://research.example.org/api"},
                1,
            ),
            ("protocol-relative API", {"NEXT_PUBLIC_SIX_API_URL": "//evil.example/api"}, 1),
            ("backslash legal path", {"NEXT_PUBLIC_LEGAL_BASE_URL": "/\\evil.example"}, 1),
            ("root legal path", {"NEXT_PUBLIC_LEGAL_BASE_URL": "/"}, 1),
            ("app origin as a path", {"NEXT_PUBLIC_APP_URL": "/app"}, 1),
            ("missing terms version", {"NEXT_PUBLIC_TERMS_VERSION": ""}, 1),
            ("longest storable version", {"NEXT_PUBLIC_DPA_VERSION": "v" * 32}, 0),
            ("version the API cannot store", {"NEXT_PUBLIC_PRIVACY_VERSION": "v" * 33}, 1),
        ]
        for label, overrides, expected in cases:
            with self.subTest(label):
                environment = {"PATH": os.environ.get("PATH", ""), **released, **overrides}
                result = subprocess.run(
                    ["sh", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env=environment,
                )
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_restore_requires_exact_confirmation_before_docker(self) -> None:
        result = subprocess.run(
            ["bash", str(COMMUNITY / "restore.sh"), "--backup", "/nonexistent"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--confirm RESTORE", result.stderr)

    def test_restore_replays_the_newest_authenticated_erasure_journal(self) -> None:
        source = (COMMUNITY / "restore.sh").read_text(encoding="utf-8")
        self.assertIn("inspect_journals verify", source)
        self.assertIn("inspect_journals select", source)
        self.assertIn("six-community-erasure ops replay", source)
        helper = (COMMUNITY / "restore_journals.py").read_text(encoding="utf-8")
        self.assertIn(".startswith(", helper)
        self.assertIn("read_events", helper)
        self.assertNotRegex(source, r"--user(?:\s|=)")
        self.assertNotIn("--cap-add", source)
        self.assertNotIn("/candidate:ro", source)
        self.assertIn('<"$JOURNAL_INPUT"', source)
        self.assertIn('LEDGER_SOURCE" == "backup"', source)
        self.assertIn("run --rm --no-deps -T migrate", source)
        replay_at = source.index("six-community-erasure ops replay")
        proxy_start_at = source.index("up --detach --wait --wait-timeout 180 web proxy")
        self.assertLess(replay_at, proxy_start_at)
        runtime_start_at = source.index(
            'up --detach --wait --wait-timeout 180 postgres "${API_SERVICES[@]}" "${WORKER_SERVICES[@]}"'
        )
        self.assertLess(replay_at, runtime_start_at)
        self.assertLess(runtime_start_at, proxy_start_at)

    def test_restore_helper_compiles_before_any_state_operation(self) -> None:
        helper = (COMMUNITY / "restore_journals.py").read_text(encoding="utf-8")
        compile(helper, "restore_journals.py", "exec")

    def test_restore_stop_errors_prevent_journal_selection_and_state_changes(self) -> None:
        source = (COMMUNITY / "restore.sh").read_text(encoding="utf-8")
        block = source.split("RESTORE_PHASE=stop_services\n", 1)[1].split(
            'case "$LEDGER_SOURCE" in', 1
        )[0]
        self.assertNotIn("|| true", block)
        for service in ("proxy web", "worker", "api"):
            with self.subTest(service=service), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "commands.txt"
                script = "\n".join(
                    [
                        "set -euo pipefail",
                        (
                            'record() { printf "%s\\n" "$*" >> "$TEST_COMMAND_OUTPUT"; '
                            '[[ "$*" != *"$FAIL_SERVICE" ]]; }'
                        ),
                        (
                            'inspect_journals() { printf "JOURNAL_SELECT\\n" '
                            '>> "$TEST_COMMAND_OUTPUT"; printf "current\\n"; }'
                        ),
                        "COMPOSE=(record)",
                        block,
                        'printf "DATABASE_RESTORE_REPLAY_START\\n" >> "$TEST_COMMAND_OUTPUT"',
                    ]
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "TEST_COMMAND_OUTPUT": str(output), "FAIL_SERVICE": service},
                )
                self.assertNotEqual(result.returncode, 0)
                commands = output.read_text()
                self.assertNotIn("JOURNAL_SELECT", commands)
                self.assertNotIn("DATABASE_RESTORE_REPLAY_START", commands)

    def test_backup_dereferences_hardlinks_and_restarts_with_health_waits(self) -> None:
        source = (COMMUNITY / "backup.sh").read_text(encoding="utf-8")
        self.assertEqual(source.count("tar --hard-dereference -czf"), 2)
        self.assertNotIn("${SIX_BACKUP_DIR:-", source)
        self.assertIn('up --no-deps --detach --wait --wait-timeout 180 "${services[@]}"', source)
        self.assertEqual(source.count("start_previously_running_services"), 3)
        for service in ("api", "worker", "web", "postgres", "proxy"):
            self.assertIn(f"{service}_image=%s", source)

    def test_backup_resumes_only_previously_running_services_as_one_group(self) -> None:
        source = (COMMUNITY / "backup.sh").read_text(encoding="utf-8")
        function = source.split("start_previously_running_services() {", 1)[1].split("\n}\n", 1)[0]
        for api, worker, expected in (
            ("", "", []),
            ("api", "", ["api"]),
            ("", "worker", ["worker"]),
            ("api", "worker", ["api", "worker"]),
            ("identity research", "worker-chat worker-research", ["identity", "research", "worker-chat", "worker-research"]),
        ):
            with self.subTest(api=api, worker=worker), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "commands.txt"
                script = "\n".join(
                    [
                        "set -euo pipefail",
                        'record() { printf "%s\\n" "$*" >> "$TEST_COMMAND_OUTPUT"; }',
                        "COMPOSE=(record)",
                        f"RUNNING_API=({api})",
                        f"RUNNING_WORKERS=({worker})",
                        "start_previously_running_services() {" + function + "\n}",
                        "start_previously_running_services",
                    ]
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "TEST_COMMAND_OUTPUT": str(output)},
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                commands = output.read_text().splitlines() if output.exists() else []
                self.assertEqual(
                    commands,
                    ["up --no-deps --detach --wait --wait-timeout 180 " + " ".join(expected)]
                    if expected
                    else [],
                )

    def test_backup_sees_a_service_with_several_replicas_as_running(self) -> None:
        source = (COMMUNITY / "backup.sh").read_text(encoding="utf-8")
        function = source.split("was_running() {", 1)[1].split("\n}\n", 1)[0]
        for containers, running, expected in (
            ("", "", 1),
            ("one", "one", 0),
            ("one\ntwo", "two", 0),
            ("one\ntwo\nthree", "three", 0),
            ("one\ntwo", "", 1),
        ):
            with self.subTest(containers=containers, running=running):
                script = "\n".join(
                    [
                        "set -euo pipefail",
                        'compose() { printf "$TEST_CONTAINERS"; }',
                        'docker() { if [[ "${!#}" == "$TEST_RUNNING" ]]; then echo true; else echo false; fi; }',
                        "COMPOSE=(compose)",
                        "was_running() {" + function + "\n}",
                        "was_running library",
                    ]
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "TEST_CONTAINERS": containers, "TEST_RUNNING": running},
                )
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_backup_and_restore_pause_the_autoscaler(self) -> None:
        backup = (COMMUNITY / "backup.sh").read_text(encoding="utf-8")
        self.assertIn('AUTOSCALER_COMPOSE=("${COMPOSE[@]}" --profile autoscale)', backup)
        check = backup.index('AUTOSCALER_IDS="$("${AUTOSCALER_COMPOSE[@]}" ps --quiet autoscaler)"')
        self.assertLess(backup.index("trap resume_services EXIT"), check)
        self.assertLess(check, backup.index('"${AUTOSCALER_COMPOSE[@]}" stop --timeout 40 autoscaler'))
        self.assertLess(
            backup.index('"${AUTOSCALER_COMPOSE[@]}" stop --timeout 40 autoscaler'),
            backup.index('stop --timeout 310 "${RUNNING_WORKERS[@]}"'),
        )
        resume = backup.split("resume_services() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("resume_autoscaler || true", resume)
        success = backup.rsplit("\nstart_previously_running_services\n", 1)[1]
        self.assertTrue(success.startswith("resume_autoscaler"), success)
        function = backup.split("resume_autoscaler() {", 1)[1].split("\n}\n", 1)[0]
        for running, expected in (
            ("true", ["--profile autoscale up --no-deps --detach --wait --wait-timeout 180 autoscaler"]),
            ("false", []),
            ("", []),
        ):
            with self.subTest(running=running), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "commands.txt"
                script = "\n".join(
                    [
                        "set -euo pipefail",
                        'record() { printf "%s\\n" "$*" >> "$TEST_COMMAND_OUTPUT"; }',
                        "AUTOSCALER_COMPOSE=(record --profile autoscale)",
                        f"AUTOSCALER_RUNNING={running}" if running else "unset AUTOSCALER_RUNNING",
                        "resume_autoscaler() {" + function + "\n}",
                        "resume_autoscaler",
                    ]
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "TEST_COMMAND_OUTPUT": str(output)},
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                commands = output.read_text().splitlines() if output.exists() else []
                self.assertEqual(commands, expected)

        restore = (COMMUNITY / "restore.sh").read_text(encoding="utf-8")
        block = restore.split("RESTORE_PHASE=stop_services\n", 1)[1].split(
            "# With the API stopped the live journal is immutable.", 1
        )[0]
        for running, first in (
            ("0123456789ab\n", "--profile autoscale stop --timeout 40 autoscaler"),
            ("", "stop --timeout 30 proxy web"),
        ):
            with self.subTest(running=running), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "commands.txt"
                script = "\n".join(
                    [
                        "set -euo pipefail",
                        'record() { if [[ "$*" == *" ps "* ]]; then printf "$TEST_RUNNING"; '
                        'elif [[ "$1" == config ]]; then printf "postgres\\nweb\\n"; '
                        'else printf "%s\\n" "$*" >> "$TEST_COMMAND_OUTPUT"; fi; }',
                        "COMPOSE=(record)",
                        block,
                    ]
                )
                subprocess.run(
                    ["bash", "-c", script],
                    check=False,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "TEST_COMMAND_OUTPUT": str(output), "TEST_RUNNING": running},
                )
                self.assertEqual(output.read_text().splitlines()[0], first)
        self.assertLess(
            restore.index("up --detach --wait --wait-timeout 180 web proxy"),
            restore.index('"${AUTOSCALER_COMPOSE[@]}" up --no-deps --detach --wait --wait-timeout 180 autoscaler'),
        )

    def test_backup_and_restore_share_an_atomic_operation_lock(self) -> None:
        lock_name = ".sixsentences-state-operation.lock"
        for script_name in ("backup.sh", "restore.sh"):
            source = (COMMUNITY / script_name).read_text(encoding="utf-8")
            self.assertIn(lock_name, source)
            self.assertIn('mkdir -m 700 "$LOCK_DIR"', source)

    def test_restore_validates_manifest_and_metadata_before_state_changes(self) -> None:
        source = (COMMUNITY / "restore.sh").read_text(encoding="utf-8")
        checksum_validation = source.index("SHA256SUMS must name each expected")
        service_stop = source.index("stop --timeout 30 proxy web")
        self.assertLess(checksum_validation, service_stop)
        self.assertIn('metadata_value format)" == "1"', source)
        self.assertIn('metadata_value database)" == "postgresql"', source)

    def test_all_shell_scripts_parse(self) -> None:
        scripts = sorted(COMMUNITY.glob("*.sh"))
        self.assertGreaterEqual(len(scripts), 4)
        for script in scripts:
            result = subprocess.run(
                ["bash", "-n", str(script)], check=False, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, f"{script.name}: {result.stderr}")

    def test_quickstart_rejects_bad_arguments_before_creating_anything(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "deployment.env"
            environment = dict(os.environ)
            environment.pop("SIX_API_IMAGE", None)
            environment.pop("SIX_WEB_IMAGE", None)
            result = subprocess.run(
                [
                    "bash",
                    str(COMMUNITY / "quickstart.sh"),
                    "--pull",
                    "--env-file",
                    str(target),
                ],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SIX_API_IMAGE", result.stderr)
            self.assertFalse(target.exists())

    def test_quickstart_preflights_waits_for_health_and_bootstraps_one_owner(self) -> None:
        source = (COMMUNITY / "quickstart.sh").read_text(encoding="utf-8")
        preflight_at = source.index("preflight.sh")
        start_at = source.index("compose up --detach --wait")
        self.assertLess(preflight_at, start_at, "the preflight must run before the stack starts")
        self.assertIn("/health/ready", source)
        self.assertIn("auth create-owner", source)
        self.assertNotIn("--password", source)

    def test_quickstart_offers_the_gemini_key_without_exposing_it(self) -> None:
        source = (COMMUNITY / "quickstart.sh").read_text(encoding="utf-8")
        offer = source.split("offer_gemini_key() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('read -r -s -p "Gemini API key', offer)
        self.assertIn('[[ -t 0 ]] || return 0', offer)
        self.assertIn('SIX_DEPLOYMENT_MODE)" == "local"', offer)
        self.assertIn("Send research content to Gemini", offer)
        self.assertIn('NEW_VALUE="$gemini_key" replace_env_value SIX_GEMINI_API_KEY', offer)
        self.assertIn("NEW_VALUE=true replace_env_value SIX_GEMINI_DATA_PROCESSING_CONFIRMED", offer)
        self.assertNotIn("echo \"$gemini_key", offer)
        self.assertLess(source.index("offer_gemini_key\n"), source.index('step "Preflight"'))

    def test_quickstart_offers_the_openalex_key_without_exposing_it(self) -> None:
        source = (COMMUNITY / "quickstart.sh").read_text(encoding="utf-8")
        offer = source.split("offer_openalex_key() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('read -r -s -p "OpenAlex API key', offer)
        self.assertIn('[[ -t 0 ]] || return 0', offer)
        self.assertIn('SIX_DEPLOYMENT_MODE)" == "local"', offer)
        self.assertIn('NEW_VALUE="$openalex_key" replace_env_value SIX_OPENALEX_API_KEY', offer)
        self.assertNotIn("echo \"$openalex_key", offer)
        self.assertLess(source.index("offer_openalex_key\n"), source.index('step "Preflight"'))

    def test_quickstart_stores_keys_through_the_environment_atomically(self) -> None:
        source = (COMMUNITY / "quickstart.sh").read_text(encoding="utf-8")
        helper = source.split("replace_env_value() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('ENVIRON["NEW_VALUE"]', helper)
        self.assertIn('-v name="$1"', helper)
        self.assertIn("umask 077", helper)
        self.assertIn('chmod 600 "$temp_file"', helper)
        self.assertIn('mv -- "$temp_file" "$ENV_FILE"', helper)

    def test_quickstart_never_overwrites_an_existing_environment_file(self) -> None:
        source = (COMMUNITY / "quickstart.sh").read_text(encoding="utf-8")
        self.assertIn("Reusing the existing environment file", source)
        self.assertIn("init-env.sh", source)

    def test_makefile_shortcuts_use_the_selected_environment_file(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("ENV_FILE ?= .env.selfhost", makefile)
        self.assertIn("docker compose --env-file $(ENV_FILE)", makefile)
        for target in ("up:", "down:", "owner:", "preflight:", "doctor:", "backup:", "restore:"):
            self.assertIn(f"\n{target}", makefile)
        self.assertNotIn("--password", makefile)
        # A target shadowed by a like-named file stops working silently.
        phony = next(line for line in makefile.splitlines() if line.startswith(".PHONY:"))
        for target in ("doctor", "restore", "backup", "up", "down"):
            self.assertIn(target, phony.split())

    def test_make_restore_asks_for_the_confirmation_instead_of_supplying_it(self) -> None:
        """A shortcut must not reach a destructive action faster than its script."""

        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        restore = makefile.split("\nrestore:", maxsplit=1)[1].split("\nupdate:")[0]

        # The operator types RESTORE; the target forwards it, never invents it.
        self.assertIn('test "$(CONFIRM)" = "RESTORE"', restore)
        self.assertIn("--confirm RESTORE", restore)
        self.assertIn('test -n "$(BACKUP)"', restore)
        # And it says what is about to be destroyed before it is.
        self.assertIn("replaces the database", restore)

    def test_preflight_enforces_compose_version_for_gateway_selection(self) -> None:
        source = (COMMUNITY / "preflight.sh").read_text(encoding="utf-8")
        self.assertIn("Docker Compose 2.33.1 or newer", source)
        self.assertIn("COMPOSE_MAJOR == 2 && COMPOSE_MINOR < 33", source)

    def test_pubmed_is_explicitly_disabled_and_server_only_by_default(self) -> None:
        compose = COMPOSE.read_text(encoding="utf-8")
        example = (ROOT / ".env.selfhost.example").read_text(encoding="utf-8")
        preflight = (COMMUNITY / "preflight.sh").read_text(encoding="utf-8")

        self.assertIn("SIX_PUBMED_ENABLED: ${SIX_PUBMED_ENABLED:-false}", compose)
        self.assertIn("SIX_PUBMED_EMAIL: ${SIX_PUBMED_EMAIL:-}", compose)
        self.assertIn("SIX_PUBMED_API_KEY: ${SIX_PUBMED_API_KEY:-}", compose)
        self.assertIn("SIX_PUBMED_ENABLED=false", example)
        self.assertNotIn("NEXT_PUBLIC_PUBMED", compose)
        self.assertIn("PubMed retrieval requires an NCBI contact email", preflight)

    def test_typesafe_jev_key_is_server_only_and_empty_by_default(self) -> None:
        compose = COMPOSE.read_text(encoding="utf-8")
        example = (ROOT / ".env.selfhost.example").read_text(encoding="utf-8")

        self.assertIn("SIX_TYPESAFE_API_KEY: ${SIX_TYPESAFE_API_KEY:-}", compose)
        self.assertIn("SIX_TYPESAFE_API_KEY=", example)
        self.assertNotIn("NEXT_PUBLIC_TYPESAFE", compose)

    def test_preflight_rejects_invalid_pubmed_contact_without_echoing_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "deployment.env"
            initialized = subprocess.run(
                [
                    "bash",
                    str(COMMUNITY / "init-env.sh"),
                    "--local",
                    "--output",
                    str(target),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(initialized.returncode, 0, initialized.stderr)
            source = target.read_text(encoding="utf-8")
            source = source.replace("SIX_PUBMED_ENABLED=false", "SIX_PUBMED_ENABLED=true")
            source = source.replace("SIX_PUBMED_EMAIL=", "SIX_PUBMED_EMAIL=private-invalid-token")
            source = source.replace(
                "SIX_BACKUP_DIR=/var/backups/sixsentences-community",
                f"SIX_BACKUP_DIR={Path(directory).resolve() / 'backups'}",
            )
            target.write_text(source, encoding="utf-8")
            target.chmod(0o600)

            result = subprocess.run(
                ["bash", str(COMMUNITY / "preflight.sh"), str(target)],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("valid contact email address", result.stderr)
            self.assertNotIn("private-invalid-token", result.stderr)


if __name__ == "__main__":
    unittest.main()
