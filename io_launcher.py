#!/usr/bin/env python3
"""Main entry point for the IO Multi-Platform Agent."""

from __future__ import annotations

import argparse
import socket
import sys

from io_agent.config import IOConfig
from io_agent.version import APP_AUTHOR, APP_NAME, RELEASE_DATE, __version__


def _configure_device_name(name: str | None, interactive: bool) -> IOConfig:
    cfg = IOConfig.load()
    if name:
        cfg.device_name = name.strip()
        cfg.save()
        return cfg
    if interactive:
        default_name = cfg.device_name or socket.gethostname() or "IO-Device"
        try:
            entered = input(f"Enter Device Name for IO [{default_name}]: ").strip()
        except EOFError:
            entered = ""
        cfg.device_name = entered or default_name
        cfg.save()
    return cfg


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="IO",
        description=f"{APP_NAME} Multi-Platform Agent v{__version__}",
    )
    parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Set the Device Name stored in ~/.io-agent/config.json",
    )
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Prompt interactively for Device Name and save config, then exit",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Open the IO panel near the clock immediately on startup",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without GUI tray (ideal for headless Raspberry Pi Zero W / Zero 2 W)",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} Agent v{__version__} ({RELEASE_DATE}) by {APP_AUTHOR}",
    )
    args = parser.parse_args()

    cfg = _configure_device_name(args.name, interactive=args.setup)
    if args.setup:
        print(f"IO configured for device: {cfg.device_name} (ID: {cfg.device_id})")
        sys.exit(0)

    # Import tray/pystray only AFTER argparse so GTK/X11 cannot strip flags like --name from sys.argv
    from io_agent.tray import IOTrayRunner

    runner = IOTrayRunner(config=cfg, headless=args.headless)
    runner.run(open_panel_on_start=args.show)


if __name__ == "__main__":
    main()
