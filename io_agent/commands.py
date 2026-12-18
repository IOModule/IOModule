"""Cross-platform file-share launchers for IO Agent."""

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
