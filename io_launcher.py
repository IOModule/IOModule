#!/usr/bin/env python3
"""Main entry point for the IO Multi-Platform Agent."""

from __future__ import annotations

import argparse
import datetime
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import traceback

from io_agent.config import IOConfig, get_data_dir
from io_agent.ipc import IPCClient
from io_agent.version import APP_AUTHOR, APP_NAME, RELEASE_DATE, __version__


def _log_crash(exc: BaseException) -> None:
    """Persist fatal startup/runtime tracebacks to ~/.io-agent/crash.log."""
    try:
        crash_path = get_data_dir() / "crash.log"
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with crash_path.open("a", encoding="utf-8") as fh:
            fh.write(
                f"\n=== IO Agent Crash [{ts}] "
                f"v{__version__} Python {platform.python_version()} "
                f"({platform.system()} {platform.machine()}) ===\n"
            )
            fh.write(f"argv={sys.argv!r}\n")
            fh.write(
                f"DISPLAY={os.environ.get('DISPLAY', '')!r} "
                f"WAYLAND_DISPLAY={os.environ.get('WAYLAND_DISPLAY', '')!r} "
                f"XDG_CURRENT_DESKTOP={os.environ.get('XDG_CURRENT_DESKTOP', '')!r}\n"
            )
            traceback.print_exception(type(exc), exc, exc.__traceback__, file=fh)
    except Exception:
        pass


def _configure_device_name(
    name: str | None,
    interactive: bool,
    ntfy_topic: str | None = None,
) -> IOConfig:
    cfg = IOConfig.load()
    changed = False
    if name:
        cfg.device_name = name.strip()
        changed = True
    elif interactive:
        default_name = cfg.device_name or socket.gethostname() or "IO-Device"
        try:
            entered = input(f"Enter Device Name for IO [{default_name}]: ").strip()
        except EOFError:
            entered = ""
        cfg.device_name = entered or default_name
        changed = True
    if ntfy_topic is not None:
        cleaned_topic = ntfy_topic.strip()
        cfg.ntfy_topic = cleaned_topic
        cfg.ntfy_enabled = bool(cleaned_topic)
        changed = True
    if changed or interactive:
        cfg.save()
    return cfg


def _is_already_running(show_panel: bool = False) -> bool:
    """Return True if another IO Agent instance is already alive on this machine."""
    client = IPCClient.from_disk()
    if client is None:
        return False
    client.timeout = 1.5
    try:
        state = client.get("/state")
        if isinstance(state, dict) and "device_id" in state:
            if show_panel:
                try:
                    sig_file = get_data_dir() / "ui_show.signal"
                    sig_file.write_text(f"devices:{time.time()}", encoding="utf-8")
                except Exception:
                    pass
            return True
    except Exception:
        return False
    return False


def _status_notifier_ready() -> bool:
    """Check whether a desktop StatusNotifierWatcher (AppIndicator/SNI tray) is up."""
    gdbus = shutil.which("gdbus")
    if gdbus:
        try:
            proc = subprocess.run(
                [
                    gdbus,
                    "call",
                    "--session",
                    "--dest",
                    "org.freedesktop.DBus",
                    "--object-path",
                    "/org/freedesktop/DBus",
                    "--method",
                    "org.freedesktop.DBus.NameHasOwner",
                    "org.kde.StatusNotifierWatcher",
                ],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.returncode == 0 and "true" in proc.stdout.lower():
                return True
        except Exception:
            pass
    return False


def _wait_for_linux_desktop_tray(timeout: float = 12.0) -> None:
    """On Linux boot autostart, wait briefly for the desktop panel/tray to initialize.

    Prevents Cinnamon (Mint LMDE), XFCE, labwc/wf-panel-pi (RPi OS), and IceWM
    from racing ahead of the system tray on login/reboot.
    """
    if platform.system() != "Linux":
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return

    time.sleep(2.0)
    deadline = time.monotonic() + max(0.0, timeout - 2.0)
    while time.monotonic() < deadline:
        if _status_notifier_ready():
            time.sleep(1.0)
            return
        time.sleep(0.5)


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
        "--ntfy-topic",
        type=str,
        default=None,
        help="Set the ntfy push notification topic (pass '' to disable)",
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
        "--autostart",
        action="store_true",
        help="Wait briefly for desktop tray readiness on OS login/reboot",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} Agent v{__version__} ({RELEASE_DATE}) by {APP_AUTHOR}",
    )
    args = parser.parse_args()

    cfg = _configure_device_name(args.name, interactive=args.setup, ntfy_topic=args.ntfy_topic)
    if args.setup:
        if platform.system() == "Linux":
            try:
                from io_agent.icons import ensure_linux_icon_theme

                ensure_linux_icon_theme()
            except Exception:
                pass
        print(
            f"IO configured for device: {cfg.device_name} "
            f"(ID: {cfg.device_id}, ntfy: {cfg.ntfy_topic if cfg.ntfy_enabled else 'disabled'})"
        )
        sys.exit(0)

    # Prevent duplicate tray icons if IO Agent is already running
    if _is_already_running(show_panel=(args.show or not (args.autostart or args.headless))):
        sys.exit(0)

    if args.autostart and not args.headless:
        _wait_for_linux_desktop_tray()

    # Import tray/pystray only AFTER argparse so GTK/X11 cannot strip flags like --name from sys.argv
    from io_agent.tray import IOTrayRunner

    runner = IOTrayRunner(config=cfg, headless=args.headless)
    runner.run(open_panel_on_start=args.show)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        _log_crash(exc)
        raise
