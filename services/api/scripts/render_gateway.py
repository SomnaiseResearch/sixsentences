#!/usr/bin/env python3
"""Render the gateway routes of deploy/community/Caddyfile from api/gateway.py."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT / "src"))

from sixsentences_server.api.gateway import render_caddy_routes  # noqa: E402

CADDYFILE = SERVICE_ROOT.parents[1] / "deploy" / "community" / "Caddyfile"
BEGIN = "\t\t# BEGIN generated routes (make gateway)\n"
END = "\t\t# END generated routes\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the Caddyfile is stale")
    args = parser.parse_args()
    text = CADDYFILE.read_text(encoding="utf-8")
    before, rest = text.split(BEGIN, 1)
    current, after = rest.split(END, 1)
    rendered = render_caddy_routes()
    if args.check:
        if current != rendered:
            print("deploy/community/Caddyfile is stale; run make gateway", file=sys.stderr)
            return 1
        return 0
    CADDYFILE.write_text(before + BEGIN + rendered + END + after, encoding="utf-8")
    print("deploy/community/Caddyfile routes rendered")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
