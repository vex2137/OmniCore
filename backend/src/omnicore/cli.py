"""Launch a single headless backend with explicit process configuration."""

import argparse
import sys
from dataclasses import replace
from pathlib import Path

import uvicorn

from omnicore.app import create_app
from omnicore.config import RuntimeConfig, is_loopback


def main() -> None:
    parser = argparse.ArgumentParser(description="OmniCore headless backend")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    try:
        config = RuntimeConfig.from_env()
        overrides = {key: value for key, value in vars(args).items() if value is not None}
        config = replace(config, **overrides)
    except ValueError as exc:
        parser.error(str(exc))
    if config.host in {"0.0.0.0", "::"} and all(  # noqa: S104 — comparison, not a binding.
        is_loopback(host) for host in config.allowed_hosts
    ):
        print(
            "Warning: listening on all interfaces, but OMNICORE_ALLOWED_HOSTS only allows "
            "loopback (127.0.0.1, localhost, ::1). LAN clients will receive HTTP 403 "
            "forbidden_host unless you add this machine's LAN IP to OMNICORE_ALLOWED_HOSTS.",
            file=sys.stderr,
        )
    uvicorn.run(
        create_app(config),
        host=config.host,
        port=config.port,
        workers=1,
        ws_max_size=config.max_body_bytes,
    )
