# IO — Multi-Platform Agent (`IOModule`)

**IO** is a lightweight, unified multi-platform desktop & device agent that sits cleanly **near your system clock** (system tray / menu bar), syncs all your online devices securely in **Firebase Cloud Firestore**, monitors system resources, shares files over LAN, plays notification chimes, and lets you message or remotely manage one or all devices at once.

---

## Supported Platforms

| Platform | Architecture | Tray Near Clock | Auto-Start | File Share |
| :--- | :--- | :---: | :---: | :---: |
| **Windows 11 / Windows 10** | x64 / ARM64 | Taskbar Tray | Startup Shortcut (`IO.lnk`) | Web + SMB |
| **macOS Intel** | x86_64 | Menu Bar (`IO.app`, no Dock icon) | LaunchAgent | Web + SMB |
| **macOS Apple Silicon** | ARM64 | Menu Bar (`IO.app`, no Dock icon) | LaunchAgent | Web + SMB |
| **Raspberry Pi Zero W** | ARMv6 (32-bit, 512MB RAM) | Tray / Headless | Desktop Autostart / systemd | Web + SMB |
| **Raspberry Pi Zero 2 W** | ARMv7 / ARM64 | Tray / Headless | Desktop Autostart / systemd | Web + SMB |
| **Raspberry Pi 4 & Pi 5** | ARMv7 / ARM64 | Tray / Headless | Desktop Autostart / systemd | Web + SMB |
| **Linux Mint LMDE** | x86_64 (Debian) | Panel Tray | Desktop Autostart | Web + SMB |

---

## Features

- **Unique OS-Aware Setup**: Single Terminal command (macOS / Mint LMDE / Raspberry Pi) or PowerShell command (Windows 10/11) downloads `IOModule` from GitHub, installs only what that OS needs (using fast `apt` packages on Raspberry Pi Zero W), asks for your **Device Name**, names the app **IO**, places it **near the clock**, and configures auto-start.
- **Color-Changing `IO` Tray Icon**:
  - **Green**: Online & connected to Firebase
  - **Pulsing Red / Amber + Yellow Dot**: Something new happened (incoming message, broadcast, new device online, or command)
  - **Blue**: Active sync / command sent
  - **Gray**: Offline / reconnecting
- **Online Devices List Stored Safely in Firebase**: Displays all running IO devices with live online status and **Online Date & Time** (`YYYY-MM-DD HH:MM:SS` + live duration), backed by Cloud Firestore (`io-agent-8ecf5`).
- **System Resource Popup (Left-Click Device Name)**: Click any device in the list to open a compact floating popup right beside its name showing **CPU %**, **RAM (GB & %)**, **Disk (GB & %)**, **CPU Temperature** (including Raspberry Pi thermal sensor), **Uptime**, **OS/Arch**, and **LAN IP**.
- **File Sharing (Web + SMB)**: Every IO device serves `~/IOShared` via a built-in zero-config LAN Web File Share (browse, download, upload, create folders in any browser) plus one-click native SMB shortcut (`\\IP` on Windows, `smb://IP` on macOS/Linux).
- **Quick Actions Menu (Right-Click Device Name)**:
  - Open System Resources
  - Open File Sharing (Web) / Network Share (SMB)
  - Send Direct Message to that device
  - Broadcast Message to ALL devices at once
- **Clock-Side Notification Popups + Sound + Quick Reply**:
  - Plays a crisp chime sound whenever a message arrives
  - Pops up right near the clock with an **inline Quick Reply box** allowing you to reply to the **individual sender** or **ALL devices** right from the notification!
- **Free Phone Push Alerts via `ntfy` (`ntfy.sh`)**:
  - Publishes online and offline alerts directly to your `ntfy` topic (`io-agent-nelhorr-20261219` by default) using zero-dependency Python stdlib — stays 100% on Firebase Spark Free Tier ($0).
  - Detects both graceful shutdowns and sudden battery/power loss (`>150s` missed heartbeat) via automatic single-leader deduplication whenever at least one IO Agent device is online.

---

## Quick Setup (Terminal & PowerShell)

Repository: **`https://github.com/IOModule/IOModule`**

### macOS (Intel & ARM), Linux Mint LMDE, Raspberry Pi (Zero W, Zero 2 W, Pi 4, Pi 5)
Run in **Terminal**:

```bash
curl -fsSL https://raw.githubusercontent.com/IOModule/IOModule/main/install.sh | bash
```

### Windows 10 & Windows 11
Run in **PowerShell**:

```powershell
irm https://raw.githubusercontent.com/IOModule/IOModule/main/install.ps1 | iex
```

During setup, the installer will prompt:
```text
Enter a Device Name for this machine [hostname]:
```
Enter any name (for example `LivingRoom-PiZeroW`, `Studio-MacARM`, `Office-Win11`, `Mint-LMDE`), and **IO** will install, register itself to auto-start, and launch immediately near your clock.

### Local Install (from a cloned repo)
- **macOS / Linux / Raspberry Pi**: `bash install.sh`
- **Windows PowerShell**: `powershell -ExecutionPolicy Bypass -File .\install.ps1`

---

## Firebase Cloud Firestore Setup (`io-agent-8ecf5`)

Your Firebase configuration is pre-wired in [`io_agent/firebase_config.py`](io_agent/firebase_config.py).

1. Open [Firebase Console](https://console.firebase.google.com/) → select project **`io-agent-8ecf5`**.
2. Go to **Build → Firestore Database → Create database** (choose your preferred region).
3. Recommended **Security Rules** (for private personal fleets, enable **Build → Authentication → Sign-in method → Anonymous** so only authenticated IO agents can read/write):

```javascript
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    match /io_devices/{doc}  { allow read, write: if request.auth != null; }
    match /io_messages/{doc} { allow read, write: if request.auth != null; }
    match /io_events/{doc}   { allow read, write: if request.auth != null; }
  }
}
```

> **Note:** IO Agent automatically uses **Firebase Anonymous Auth** when enabled, and gracefully falls back to direct API-key access if you are starting in Firestore test mode.

### Firestore Collections Created Automatically
- `io_devices` — Each device's live status, **Online Date & Time**, OS/arch, LAN IP, file-share port, and system resource snapshot.
- `io_messages` — Direct & broadcast messages with timestamps.
- `io_events` — Safe historical audit log of online/offline transitions.

---

## Configuration & CLI Options

Local settings are stored in `~/.io-agent/config.json` (Windows: `%USERPROFILE%\.io-agent\config.json`):

```json
{
  "device_id": "a1b2c3d4e5f67890",
  "device_name": "Studio-MacARM",
  "file_share_enabled": true,
  "file_share_port": 8787,
  "file_share_dir": "/Users/you/IOShared",
  "sound_enabled": true,
  "retention_days": 30,
  "smb_share_name": "",
  "ntfy_enabled": true,
  "ntfy_server": "https://ntfy.sh",
  "ntfy_topic": "io-agent-nelhorr-20261219"
}
```

CLI flags (`IO` or `python io_launcher.py`):
- `--name "My-Pi5"` — Rename device and start
- `--ntfy-topic "my-topic"` — Set ntfy push notification topic (pass `""` to disable)
- `--setup` — Interactively set Device Name and save config
- `--show` — Open the IO panel near the clock immediately on startup
- `--headless` — Run without GUI tray (auto-detected on headless Raspberry Pi Zero W)

---

## Uninstall

- **macOS / Linux / Raspberry Pi**: `bash ~/.io-agent/IOModule/uninstall.sh`
- **Windows PowerShell**: `powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\.io-agent\IOModule\uninstall.ps1"`

---

## About

**IO Multi-Platform Agent** — Created by **nelhorr**  
Version: **v1.0.4** • Release Date: **2026-12-19**  
Repository: **`https://github.com/IOModule/IOModule`**
