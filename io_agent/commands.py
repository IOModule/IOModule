"""Cross-platform preset command execution and file-share launchers for IO Agent."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import webbrowser
from typing import Tuple


def open_web_file_share(ip: str, port: int) -> Tuple[bool, str]:
    """Open a device's built-in IO Web File Share in the default browser."""
    if not ip:
        return False, "Device has no LAN IP address reported."
    url = f"http://{ip}:{int(port)}/"
    try:
        webbrowser.open(url)
        return True, f"Opened {url}"
    except Exception as exc:
        return False, f"Failed to open {url}: {exc}"


def open_smb_file_share(ip: str, share_name: str = "") -> Tuple[bool, str]:
    """Open a device's native SMB/network file share in Explorer/Finder/File Manager."""
    if not ip:
        return False, "Device has no LAN IP address reported."
    system = platform.system()
    suffix = share_name.strip("/\\")
    try:
        if system == "Windows":
            unc = f"\\\\{ip}\\{suffix}" if suffix else f"\\\\{ip}"
            subprocess.Popen(["explorer", unc])
            return True, f"Opened {unc}"
        if system == "Darwin":
            uri = f"smb://{ip}/{suffix}" if suffix else f"smb://{ip}"
            subprocess.Popen(["open", uri])
            return True, f"Opened {uri}"
        # Linux Mint LMDE / Raspberry Pi OS (Nemo, PCManFM, Thunar, xdg-open)
        uri = f"smb://{ip}/{suffix}" if suffix else f"smb://{ip}"
        for opener in ("nemo", "pcmanfm", "thunar", "xdg-open"):
            if shutil.which(opener):
                subprocess.Popen(
                    [opener, uri],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True, f"Opened {uri} via {opener}"
        return False, f"No file manager found to open {uri}"
    except Exception as exc:
        return False, f"Failed to open SMB share: {exc}"


def execute_power_command(action: str, allow_remote_power: bool = True) -> Tuple[bool, str]:
    """Execute OS-appropriate restart or shutdown command locally."""
    if not allow_remote_power:
        return False, "Remote power commands are disabled on this device."
    action = action.lower().strip()
    if action not in ("restart", "shutdown"):
        return False, f"Unknown power command: {action}"

    system = platform.system()
    try:
        if system == "Windows":
            flag = "/r" if action == "restart" else "/s"
            subprocess.Popen(
                ["shutdown", flag, "/t", "5", "/c", f"IO Agent requested {action}"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True, f"Windows {action} scheduled in 5 seconds."

        if system == "Darwin":
            # Prefer AppleScript System Events (works without root prompt when authorized)
            script = (
                'tell application "System Events" to restart'
                if action == "restart"
                else 'tell application "System Events" to shut down'
            )
            res = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode == 0:
                return True, f"macOS {action} triggered."
            # Fallback to sudo -n shutdown if configured
            flag = "-r" if action == "restart" else "-h"
            res2 = subprocess.run(
                ["sudo", "-n", "/sbin/shutdown", flag, "now"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res2.returncode == 0:
                return True, f"macOS {action} triggered via shutdown."
            return False, f"macOS {action} needs permission: {res.stderr.strip() or res2.stderr.strip()}"

        # Linux Mint LMDE & Raspberry Pi OS
        # systemctl works without root on desktop sessions via polkit; fallback to sudo -n
        ctl_cmd = "reboot" if action == "restart" else "poweroff"
        if shutil.which("systemctl"):
            res = subprocess.run(
                ["systemctl", ctl_cmd],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                return True, f"Linux {action} triggered via systemctl."
        if shutil.which("sudo"):
            flag = "-r" if action == "restart" else "-h"
            res2 = subprocess.run(
                ["sudo", "-n", "/sbin/shutdown", flag, "now"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res2.returncode == 0:
                return True, f"Linux {action} triggered via sudo shutdown."
            return False, f"Linux {action} requires polkit or passwordless sudo: {res2.stderr.strip()}"
        return False, "No supported shutdown utility found."
    except Exception as exc:
        return False, f"Failed to run {action}: {exc}"


def open_local_folder(path: str) -> None:
    """Open a local directory in the OS file explorer."""
    os.makedirs(path, exist_ok=True)
    system = platform.system()
    if system == "Windows":
        os.startfile(path)  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
