#!/usr/bin/env python3
"""Render the gateway routes of deploy/community/Caddyfile from api/gateway.py.

The rules of the extensions named in SIX_EXTENSIONS follow the community rules.
``--caddyfile`` renders the same block into another Caddyfile, for a deployment
that keeps its own.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT / "src"))

from sixsentences_server import extensions  # noqa: E402
from sixsentences_server.api.gateway import render_caddy_routes  # noqa: E402

CADDYFILE = SERVICE_ROOT.parents[1] / "deploy" / "community" / "Caddyfile"
BEGIN = "\t\t# BEGIN generated routes (make gateway)\n"
END = "\t\t# END generated routes\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the Caddyfile is stale")
    parser.add_argument(
        "--caddyfile",
        type=Path,
        default=CADDYFILE,
        help="Caddyfile with the generated block (default: deploy/community/Caddyfile)",
    )
    args = parser.parse_args()
    caddyfile: Path = args.caddyfile
    shown = "deploy/community/Caddyfile" if caddyfile == CADDYFILE else str(caddyfile)
    text = caddyfile.read_text(encoding="utf-8")
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        print(f"{shown} needs exactly one generated block between these lines:", file=sys.stderr)
        print(BEGIN + END, end="", file=sys.stderr)
        return 1
    before, rest = text.split(BEGIN, 1)
    current, after = rest.split(END, 1)
    rendered = render_caddy_routes()
    enabled = [extension.name for extension in extensions.loaded()]
    source = f" (extensions: {', '.join(enabled)})" if enabled else ""
    if args.check:
        if current != rendered:
            print(f"{shown} is stale{source}; run make gateway", file=sys.stderr)
            return 1
        return 0
    caddyfile.write_text(before + BEGIN + rendered + END + after, encoding="utf-8")
    print(f"{shown} routes rendered{source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
