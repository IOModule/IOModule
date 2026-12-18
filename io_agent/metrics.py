"""Cross-platform system metrics and OS identification for IO Agent.

Supports:
- Windows 10 & Windows 11
- macOS Intel (x86_64) & macOS Apple Silicon (ARM64)
- Raspberry Pi Zero W (ARMv6), Zero 2 W, Pi 4, Pi 5
- Linux Mint LMDE (Debian-based)

Uses psutil when available and falls back to pure-Python /proc /sys /sysctl
reads so even minimal ARMv6 Raspberry Pi Zero W installs work reliably.
"""

from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None


_LAST_PROC_STAT: Optional[tuple] = None


def detect_platform_label() -> Dict[str, str]:
    """Identify a human-friendly OS/hardware label and short badge."""
    system = platform.system()
    machine = platform.machine().lower()

    if system == "Windows":
        ver = platform.version()
        build = 0
        try:
            build = int(ver.split(".")[2])
        except Exception:
            pass
        os_label = "Windows 11" if build >= 22000 else "Windows 10"
        return {
            "os_name": os_label,
            "os_badge": "WIN",
            "arch": machine or "x86_64",
            "os_version": platform.platform(),
        }

    if system == "Darwin":
        is_arm = machine in ("arm64", "aarch64")
        mac_ver = platform.mac_ver()[0] or ""
        os_label = f"macOS {'ARM' if is_arm else 'Intel'} {mac_ver}".strip()
        return {
            "os_name": os_label,
            "os_badge": "MAC",
            "arch": "arm64" if is_arm else "x86_64",
            "os_version": platform.platform(),
        }

    # Linux: detect Raspberry Pi model or Linux Mint LMDE
    pi_model_path = Path("/proc/device-tree/model")
    if pi_model_path.exists():
        try:
            model = pi_model_path.read_text(encoding="utf-8", errors="ignore").strip("\x00\n ")
            if "raspberry pi" in model.lower():
                short = model.replace("Raspberry Pi ", "RPi ").replace(" Rev ", " ")
                return {
                    "os_name": short,
                    "os_badge": "RPi",
                    "arch": machine,
                    "os_version": model,
                }
        except Exception:
            pass

    os_release = Path("/etc/os-release")
    pretty = "Linux"
    badge = "LNX"
    if os_release.exists():
        try:
            text = os_release.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                if line.startswith("PRETTY_NAME="):
                    pretty = line.split("=", 1)[1].strip().strip('"')
                    break
            low = text.lower()
            if "lmde" in low or "mint" in low:
                badge = "MINT"
            elif "raspbian" in low or "raspberry" in low:
                badge = "RPi"
        except Exception:
            pass

    return {
        "os_name": pretty,
        "os_badge": badge,
        "arch": machine,
        "os_version": platform.platform(),
    }


def get_local_ip() -> str:
    """Return the primary LAN IP address without sending external packets."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return "127.0.0.1"


def _linux_cpu_percent_fallback() -> float:
    global _LAST_PROC_STAT
    try:
        line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
        parts = [int(x) for x in line.split()[1:8]]
        idle = parts[3] + parts[4]
        total = sum(parts)
        prev = _LAST_PROC_STAT
        _LAST_PROC_STAT = (idle, total)
        if prev is None:
            return 0.0
        d_idle = idle - prev[0]
        d_total = total - prev[1]
        if d_total <= 0:
            return 0.0
        return round(max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total))), 1)
    except Exception:
        return 0.0


def _linux_mem_fallback() -> tuple:
    try:
        info: Dict[str, int] = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                info[parts[0].rstrip(":")] = int(parts[1]) * 1024
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        used = max(0, total - avail)
        pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        return pct, round(used / (1024 ** 3), 2), round(total / (1024 ** 3), 2)
    except Exception:
        return 0.0, 0.0, 0.0


def _read_cpu_temp() -> Optional[float]:
    """Read CPU temperature in Celsius if available (great on Raspberry Pi)."""
    if psutil is not None and hasattr(psutil, "sensors_temperatures"):
        try:
            temps = psutil.sensors_temperatures()
            if temps:
                for key in ("cpu_thermal", "coretemp", "k10temp", "acpitz"):
                    if key in temps and temps[key]:
                        return round(float(temps[key][0].current), 1)
                first = next(iter(temps.values()))
                if first:
                    return round(float(first[0].current), 1)
        except Exception:
            pass
    # Direct sysfs thermal read (Raspberry Pi & Linux)
    thermal = Path("/sys/class/thermal/thermal_zone0/temp")
    if thermal.exists():
        try:
            raw = int(thermal.read_text(encoding="utf-8").strip())
            return round(raw / 1000.0, 1)
        except Exception:
            pass
    return None


def _get_uptime_seconds() -> int:
    if psutil is not None:
        try:
            return max(0, int(time.time() - psutil.boot_time()))
        except Exception:
            pass
    uptime_proc = Path("/proc/uptime")
    if uptime_proc.exists():
        try:
            return int(float(uptime_proc.read_text(encoding="utf-8").split()[0]))
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "kern.boottime"], text=True, timeout=2)
            # Example: { sec = 1700000000, usec = 0 } ...
            for token in out.replace(",", " ").split():
                if token.isdigit() and len(token) >= 9:
                    return max(0, int(time.time() - int(token)))
        except Exception:
            pass
    return 0


def format_duration(seconds: int) -> str:
    """Format seconds as a compact human-readable duration (e.g. 2d 4h 12m)."""
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def collect_system_resources() -> Dict[str, Any]:
    """Collect a compact, fast snapshot of system resource metrics."""
    cpu_pct = 0.0
    ram_pct = 0.0
    ram_used_gb = 0.0
    ram_total_gb = 0.0
    disk_pct = 0.0
    disk_used_gb = 0.0
    disk_total_gb = 0.0
    net_sent_mb = 0.0
    net_recv_mb = 0.0
    cpu_cores = os.cpu_count() or 1

    if psutil is not None:
        try:
            cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
        except Exception:
            cpu_pct = 0.0
        try:
            vm = psutil.virtual_memory()
            ram_pct = round(float(vm.percent), 1)
            ram_used_gb = round(vm.used / (1024 ** 3), 2)
            ram_total_gb = round(vm.total / (1024 ** 3), 2)
        except Exception:
            pass
        try:
            root_path = "C:\\" if platform.system() == "Windows" else "/"
            du = psutil.disk_usage(root_path)
            disk_pct = round(float(du.percent), 1)
            disk_used_gb = round(du.used / (1024 ** 3), 2)
            disk_total_gb = round(du.total / (1024 ** 3), 2)
        except Exception:
            pass
        try:
            net = psutil.net_io_counters()
            if net:
                net_sent_mb = round(net.bytes_sent / (1024 ** 2), 1)
                net_recv_mb = round(net.bytes_recv / (1024 ** 2), 1)
        except Exception:
            pass
    else:
        if platform.system() == "Linux":
            cpu_pct = _linux_cpu_percent_fallback()
            ram_pct, ram_used_gb, ram_total_gb = _linux_mem_fallback()
        try:
            root_path = "C:\\" if platform.system() == "Windows" else "/"
            total, used, _ = shutil.disk_usage(root_path)
            disk_total_gb = round(total / (1024 ** 3), 2)
            disk_used_gb = round(used / (1024 ** 3), 2)
            disk_pct = round((used / total) * 100.0, 1) if total > 0 else 0.0
        except Exception:
            pass

    load_str = ""
    if hasattr(os, "getloadavg"):
        try:
            l1, l5, l15 = os.getloadavg()
            load_str = f"{l1:.2f}, {l5:.2f}, {l15:.2f}"
        except Exception:
            pass

    uptime_sec = _get_uptime_seconds()
    temp_c = _read_cpu_temp()

    return {
        "cpu_percent": cpu_pct,
        "cpu_cores": cpu_cores,
        "ram_percent": ram_pct,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "disk_percent": disk_pct,
        "disk_used_gb": disk_used_gb,
        "disk_total_gb": disk_total_gb,
        "cpu_temp_c": temp_c if temp_c is not None else -1.0,
        "net_sent_mb": net_sent_mb,
        "net_recv_mb": net_recv_mb,
        "uptime_sec": uptime_sec,
        "uptime_str": format_duration(uptime_sec),
        "load_avg": load_str,
    }
