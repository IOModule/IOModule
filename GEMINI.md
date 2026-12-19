---
description: Project memory and architecture reference for the IO Multi-Platform Agent (IOModule) by nelhorr.
---

# IO Multi-Platform Agent (`IOModule`) — Project Memory

- **Project Name**: IO Multi-Platform Agent (`IOModule`)
- **Author**: `nelhorr`
- **Local Repo Path**: `/Users/nelhorr/IOModule`
- **GitHub Repository**: `https://github.com/IOModule/IOModule` (`origin` -> `main`)
- **Current Version**: `v1.0.4` (released `2026-12-19`, tracked in `io_agent/version.py`)
- **Firebase Project**: `io-agent-8ecf5` (Cloud Firestore REST API with incremental `runQuery` + 30-day auto-cleanup, configured in `io_agent/firebase_config.py`)
  - Collections: `io_devices`, `io_messages`, `io_events`

## Target Platforms (Must Always Remain Compatible)
- Windows 10 & Windows 11 (`install.ps1`)
- macOS Intel (x86_64) & macOS Apple Silicon (ARM64) (`install.sh`, builds `~/Applications/IO.app` with `LSUIElement=true` + LaunchAgent)
- Raspberry Pi Zero W (ARMv6 32-bit, 512MB RAM!), Pi Zero 2 W, Pi 4, Pi 5 (`install.sh` + `requirements-rpi.txt`, apt packages for speed, auto-detects headless mode)
- Linux Mint LMDE (`install.sh`, Debian-based)

## Direct Setup Commands
- **macOS / Linux Mint LMDE / Raspberry Pi (Terminal)**:
  ```bash
  curl -fsSL https://raw.githubusercontent.com/IOModule/IOModule/main/install.sh | bash
  ```
- **Windows 10 / 11 (PowerShell)**:
  ```powershell
  irm https://raw.githubusercontent.com/IOModule/IOModule/main/install.ps1 | iex
  ```

## Key Architectural Constraints
1. **Zero heavy C++/gRPC dependencies**: Keep Firebase on pure-Python Firestore v1 REST (`io_agent/firebase_client.py`) and keep pure-Python fallbacks in `io_agent/metrics.py` so Raspberry Pi Zero W (ARMv6) installs cleanly.
2. **Python 3.8–3.14+ compatibility**: Do not use removed stdlib modules like `cgi`; use `from __future__ import annotations`.
3. **Two-process GUI model**: `io_agent/tray.py` (pystray + `IOAgent` daemon) runs on its own main thread and communicates with `io_agent/ui.py` (Tkinter dashboard, resource popovers, clock-side notification toasts, About dialog) via authenticated localhost JSON IPC (`io_agent/ipc.py`) to avoid macOS Cocoa vs Tk main-thread conflicts.
4. **Core Features**:
   - Color-changing `IO` tray icon near the clock (`io_agent/icons.py`)
   - Online device list with Online Date & Time stored in Firestore
   - Left-click device -> System Resource popover near name
   - Right-click device -> Quick actions (System Resources, Web & SMB File Share, Direct Message, Broadcast to ALL)
   - Clock-side notification popups with chime sound (`io_agent/sound.py`) and inline Quick Reply box (individual or ALL)
   - Built-in LAN Web File Share (`io_agent/fileshare.py`, default port `8787`, `~/IOShared`) + SMB shortcut (`io_agent/commands.py`)
   - Free zero-dependency `ntfy` push notifications (`io_agent/ntfy.py`, default topic `io-agent-nelhorr-20261219`) with self online/offline alerts + deduplicated peer watcher for sudden battery/power loss
   - `About IO` menu item & `AboutDialog` crediting `nelhorr` with version & release date

## Verification & Release Workflow
- Syntax & compile check:
  ```bash
  bash -n /Users/nelhorr/IOModule/install.sh && python3 -m compileall -q /Users/nelhorr/IOModule/io_agent /Users/nelhorr/IOModule/io_launcher.py
  ```
- Run tests:
  ```bash
  python3 -m unittest discover -s /Users/nelhorr/IOModule/tests -t /Users/nelhorr/IOModule -v
  ```
- Whenever bumping version, update `io_agent/version.py`, `install.sh` (`CFBundleVersion`), `README.md`, and `tests/test_io_agent.py`, then commit and push to `origin main`.
