#!/usr/bin/env bash
# ==============================================================================
# IO Multi-Platform Agent — Unified Installer for macOS, Mint LMDE & Raspberry Pi
# Supports:
#   - macOS Intel (x86_64) & macOS Apple Silicon (arm64)
#   - Raspberry Pi Zero W (ARMv6), Pi Zero 2 W, Pi 4, Pi 5 (Wayland, X11, Headless)
#   - Linux Mint LMDE (Cinnamon / Debian) & Debian/Ubuntu/antiX derivatives
#
# Usage from Terminal:
#   curl -fsSL https://raw.githubusercontent.com/IOModule/IOModule/main/install.sh | bash
# ==============================================================================

set -euo pipefail

main() {
APP_NAME="IO"
APP_VERSION="1.0.4"
INSTALL_DIR="${HOME}/.io-agent/IOModule"
VENV_DIR="${HOME}/.io-agent/venv"
BIN_DIR="${HOME}/.local/bin"
DEFAULT_GITHUB_REPO="IOModule/IOModule"
GITHUB_REPO="${IO_GITHUB_REPO:-}"
GITHUB_BRANCH="${IO_GITHUB_BRANCH:-main}"
DEVICE_NAME="${IO_DEVICE_NAME:-}"
NTFY_TOPIC="${IO_NTFY_TOPIC:-io-agent-nelhorr-20261219}"

# Parse optional CLI flags
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      GITHUB_REPO="${2:-}"
      shift 2
      ;;
    --branch)
      GITHUB_BRANCH="${2:-main}"
      shift 2
      ;;
    --name)
      DEVICE_NAME="${2:-}"
      shift 2
      ;;
    --ntfy-topic)
      NTFY_TOPIC="${2:-}"
      shift 2
      ;;
    *)
      shift
      ;;
  esac
done

info()  { printf "\033[1;36m[IO Setup]\033[0m %s\n" "$*"; }
ok()    { printf "\033[1;32m[   OK   ]\033[0m %s\n" "$*"; }
warn()  { printf "\033[1;33m[  WARN  ]\033[0m %s\n" "$*"; }
err()   { printf "\033[1;31m[  ERR   ]\033[0m %s\n" "$*" >&2; }

# 1. Detect OS, Architecture & Hardware
OS_KERNEL="$(uname -s)"
ARCH="$(uname -m)"
PLATFORM_KIND="linux"
IS_RPI=0
IS_MINT=0

if [[ "${OS_KERNEL}" == "Darwin" ]]; then
  if [[ "${ARCH}" == "arm64" ]]; then
    PLATFORM_KIND="macos-arm"
  else
    PLATFORM_KIND="macos-intel"
  fi
elif [[ "${OS_KERNEL}" == "Linux" ]]; then
  if [[ -f /proc/device-tree/model ]] && grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; then
    IS_RPI=1
    RPI_MODEL="$(tr -d '\0' < /proc/device-tree/model)"
    PLATFORM_KIND="rpi (${RPI_MODEL} / ${ARCH})"
  elif [[ -f /etc/os-release ]] && grep -qiE "lmde|mint" /etc/os-release 2>/dev/null; then
    IS_MINT=1
    PLATFORM_KIND="mint-lmde (${ARCH})"
  else
    PLATFORM_KIND="linux (${ARCH})"
  fi
else
  err "Unsupported OS '${OS_KERNEL}'. On Windows 10/11 please run install.ps1 in PowerShell."
  exit 1
fi

echo ""
echo "======================================================"
echo "   IO Multi-Platform Agent Installer v${APP_VERSION}"
echo "   Detected Platform: ${PLATFORM_KIND}"
echo "======================================================"
echo ""

# 2. Ask for Device Name during setup (works even when piped from curl | bash)
DEFAULT_NAME="$(hostname -s 2>/dev/null || hostname || echo "IO-Device")"
if [[ -z "${DEVICE_NAME}" ]]; then
  if [[ -r /dev/tty && -w /dev/tty ]]; then
    printf "Enter a Device Name for this machine [%s]: " "${DEFAULT_NAME}" > /dev/tty
    IFS= read -r DEVICE_NAME < /dev/tty || DEVICE_NAME=""
  elif [[ -t 0 ]]; then
    read -r -p "Enter a Device Name for this machine [${DEFAULT_NAME}]: " DEVICE_NAME || DEVICE_NAME=""
  fi
fi
DEVICE_NAME="${DEVICE_NAME:-${DEFAULT_NAME}}"
ok "Device Name set to: ${DEVICE_NAME}"

# 3. Download or copy IOModule from GitHub (or local directory if run from clone)
mkdir -p "${HOME}/.io-agent"
SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "${SCRIPT_DIR}" && -f "${SCRIPT_DIR}/io_launcher.py" && -z "${GITHUB_REPO}" ]]; then
  info "Installing from local IOModule directory: ${SCRIPT_DIR}"
  if [[ "${SCRIPT_DIR}" != "${INSTALL_DIR}" ]]; then
    rm -rf "${INSTALL_DIR}"
    mkdir -p "${INSTALL_DIR}"
    cp -R "${SCRIPT_DIR}/." "${INSTALL_DIR}/"
  fi
else
  GITHUB_REPO="${GITHUB_REPO:-${DEFAULT_GITHUB_REPO}}"
  REPO_URL="https://github.com/${GITHUB_REPO}.git"
  TAR_URL="https://github.com/${GITHUB_REPO}/archive/refs/heads/${GITHUB_BRANCH}.tar.gz"
  info "Downloading IO Agent from https://github.com/${GITHUB_REPO}..."

  if command -v git >/dev/null 2>&1; then
    if [[ -d "${INSTALL_DIR}/.git" ]]; then
      git -C "${INSTALL_DIR}" fetch origin "${GITHUB_BRANCH}" --depth 1
      git -C "${INSTALL_DIR}" reset --hard "origin/${GITHUB_BRANCH}"
    else
      rm -rf "${INSTALL_DIR}"
      git clone --depth 1 --branch "${GITHUB_BRANCH}" "${REPO_URL}" "${INSTALL_DIR}"
    fi
  else
    TMP_TAR="$(mktemp /tmp/iomodule.XXXXXX.tar.gz)"
    TMP_DIR="$(mktemp -d /tmp/iomodule_extract.XXXXXX)"
    curl -fsSL "${TAR_URL}" -o "${TMP_TAR}"
    tar -xzf "${TMP_TAR}" -C "${TMP_DIR}"
    rm -rf "${INSTALL_DIR}"
    mkdir -p "${INSTALL_DIR}"
    EXTRACTED="$(find "${TMP_DIR}" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
    cp -R "${EXTRACTED}/." "${INSTALL_DIR}/"
    rm -rf "${TMP_TAR}" "${TMP_DIR}"
  fi
fi
ok "IOModule files ready at ${INSTALL_DIR}"

# 4. Install OS-specific system packages & Python environment
if [[ "${OS_KERNEL}" == "Darwin" ]]; then
  # Pick best Python 3 on macOS ARM or Intel — prefer one with working tkinter
  PYTHON_BIN=""
  PYTHON_FALLBACK=""
  MAC_CANDIDATES=(
    /opt/homebrew/bin/python3
    /opt/homebrew/bin/python3.14
    /opt/homebrew/bin/python3.13
    /opt/homebrew/bin/python3.12
    /opt/homebrew/bin/python3.11
    /usr/local/bin/python3
    /usr/local/bin/python3.14
    /usr/local/bin/python3.13
    /usr/local/bin/python3.12
    /usr/local/bin/python3.11
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3
    "$(command -v python3 || true)"
  )
  for candidate in "${MAC_CANDIDATES[@]}"; do
    if [[ -n "${candidate}" && -x "${candidate}" ]]; then
      if "${candidate}" -c "import tkinter" >/dev/null 2>&1; then
        PYTHON_BIN="${candidate}"
        break
      elif [[ -z "${PYTHON_FALLBACK}" ]]; then
        PYTHON_FALLBACK="${candidate}"
      fi
    fi
  done
  if [[ -z "${PYTHON_BIN}" && -n "${PYTHON_FALLBACK}" ]]; then
    PYTHON_BIN="${PYTHON_FALLBACK}"
    warn "No Python with tkinter found; IO Panel UI requires python-tk (e.g. 'brew install python-tk')."
  fi
  if [[ -z "${PYTHON_BIN}" ]]; then
    err "Python 3 not found on macOS. Install via Homebrew ('brew install python python-tk') or python.org."
    exit 1
  fi
  info "Using Python: ${PYTHON_BIN} ($("${PYTHON_BIN}" --version))"
  rm -rf "${VENV_DIR}"
  "${PYTHON_BIN}" -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
  info "Installing IO Agent Python libraries..."
  "${VENV_DIR}/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"

else
  # Linux Mint LMDE, Raspberry Pi (Zero W ARMv6, Zero 2 W, Pi 4, Pi 5), Debian/Ubuntu/antiX
  if command -v apt-get >/dev/null 2>&1; then
    info "Checking native system packages via apt..."
    APT_OK=0
    SUDO=""
    if [[ "$(id -u)" -eq 0 ]]; then
      APT_OK=1
    elif command -v sudo >/dev/null 2>&1; then
      SUDO="sudo"
      if sudo -n true >/dev/null 2>&1; then
        APT_OK=1
      elif [[ -r /dev/tty && -w /dev/tty ]]; then
        info "Enter your sudo password to install Python / system tray packages:"
        if sudo -v </dev/tty; then
          APT_OK=1
        fi
      fi
    fi

    if [[ "${APT_OK}" -eq 1 ]]; then
      ${SUDO} apt-get update -qq || true
      ${SUDO} apt-get install -y -qq \
        python3 python3-venv python3-pip python3-tk \
        python3-pil python3-psutil python3-gi gir1.2-gtk-3.0 \
        alsa-utils </dev/null >/dev/null 2>&1 || warn "Some optional apt packages skipped."

      # Install AppIndicator tray backend (Mint LMDE Cinnamon / Debian / Raspberry Pi Desktop)
      ${SUDO} apt-get install -y -qq libayatana-appindicator3-1 gir1.2-ayatanaappindicator3-0.1 </dev/null >/dev/null 2>&1 || \
      ${SUDO} apt-get install -y -qq gir1.2-ayatanaappindicator3-0.1 </dev/null >/dev/null 2>&1 || \
      ${SUDO} apt-get install -y -qq gir1.2-appindicator3-0.1 </dev/null >/dev/null 2>&1 || true
    else
      warn "Could not authenticate with sudo non-interactively; using already-installed system packages."
    fi
  fi

  PYTHON_BIN="$(command -v python3 || true)"
  if [[ -z "${PYTHON_BIN}" ]]; then
    err "Python 3 is required but not installed. Run: sudo apt-get install -y python3 python3-venv python3-tk python3-gi gir1.2-ayatanaappindicator3-0.1"
    exit 1
  fi

  # Recreate venv if missing, broken, or created with a different Python version
  NEED_NEW_VENV=0
  if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    NEED_NEW_VENV=1
  else
    SYS_PY_VER="$("${PYTHON_BIN}" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "")"
    VENV_PY_VER="$("${VENV_DIR}/bin/python" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "")"
    if [[ -z "${VENV_PY_VER}" || "${SYS_PY_VER}" != "${VENV_PY_VER}" ]]; then
      NEED_NEW_VENV=1
    fi
  fi
  if [[ "${NEED_NEW_VENV}" -eq 1 ]]; then
    info "Creating Python virtual environment (with system site packages for speed on Linux/RPi)..."
    rm -rf "${VENV_DIR}"
    if ! "${PYTHON_BIN}" -m venv --system-site-packages "${VENV_DIR}"; then
      err "Failed to create Python venv. Install python3-venv (sudo apt-get install -y python3-venv) and re-run."
      exit 1
    fi
  else
    info "Reusing healthy Python virtual environment at ${VENV_DIR}"
  fi
  "${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true

  if [[ "${IS_RPI}" -eq 1 ]]; then
    info "Installing Raspberry Pi optimized dependencies..."
    "${VENV_DIR}/bin/pip" install -r "${INSTALL_DIR}/requirements-rpi.txt"
  else
    info "Installing IO Agent dependencies..."
    "${VENV_DIR}/bin/pip" install -r "${INSTALL_DIR}/requirements.txt"
  fi
fi
ok "Python runtime and libraries installed"

# 5. Save Device Name & ntfy topic into ~/.io-agent/config.json
"${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" --name "${DEVICE_NAME}" --ntfy-topic "${NTFY_TOPIC}" --setup </dev/null

# 6. Create 'IO' CLI launcher & OS-native autostart near the clock
mkdir -p "${BIN_DIR}"
cat > "${BIN_DIR}/IO" <<EOF
#!/usr/bin/env bash
if [[ "\${1:-}" == "--autostart" ]]; then
  exec "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" "\$@" >>"${HOME}/.io-agent/tray.log" 2>&1
fi
exec "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" "\$@"
EOF
chmod +x "${BIN_DIR}/IO"

EXPECT_RUNNING=0
AUTOSTART_PATH=""
IS_LINUX_DESKTOP=0

if [[ "${OS_KERNEL}" == "Darwin" ]]; then
  # Create a lightweight ~/Applications/IO.app bundle with LSUIElement=true
  # so IO lives cleanly in the macOS menu bar near the clock without a Dock icon
  APP_BUNDLE="${HOME}/Applications/IO.app"
  mkdir -p "${APP_BUNDLE}/Contents/MacOS" "${APP_BUNDLE}/Contents/Resources"

  cat > "${APP_BUNDLE}/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>IO</string>
  <key>CFBundleDisplayName</key>
  <string>IO</string>
  <key>CFBundleIdentifier</key>
  <string>com.iomodule.io</string>
  <key>CFBundleVersion</key>
  <string>${APP_VERSION}</string>
  <key>CFBundleExecutable</key>
  <string>IO</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
EOF

  cat > "${APP_BUNDLE}/Contents/MacOS/IO" <<EOF
#!/usr/bin/env bash
exec "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" "\$@"
EOF
  chmod +x "${APP_BUNDLE}/Contents/MacOS/IO"

  # LaunchAgent for automatic login start near the clock
  PLIST_DIR="${HOME}/Library/LaunchAgents"
  PLIST_PATH="${PLIST_DIR}/com.iomodule.io.plist"
  AUTOSTART_PATH="${PLIST_PATH}"
  mkdir -p "${PLIST_DIR}"
  cat > "${PLIST_PATH}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.iomodule.io</string>
  <key>ProgramArguments</key>
  <array>
    <string>${APP_BUNDLE}/Contents/MacOS/IO</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <key>StandardOutPath</key>
  <string>${HOME}/.io-agent/launchd.out.log</string>
  <key>StandardErrorPath</key>
  <string>${HOME}/.io-agent/launchd.err.log</string>
</dict>
</plist>
EOF

  # Clean restart via modern launchctl bootstrap/bootout (with legacy unload/load fallback)
  USER_UID="$(id -u)"
  launchctl bootout "gui/${USER_UID}" "${PLIST_PATH}" >/dev/null 2>&1 || \
    launchctl unload "${PLIST_PATH}" >/dev/null 2>&1 || true
  pkill -u "${USER_UID}" -f "${INSTALL_DIR}/io_launcher.py" >/dev/null 2>&1 || true
  rm -f "${HOME}/.io-agent/ipc.json"
  sleep 0.5
  launchctl bootstrap "gui/${USER_UID}" "${PLIST_PATH}" >/dev/null 2>&1 || \
    launchctl load "${PLIST_PATH}" >/dev/null 2>&1 || \
    open "${APP_BUNDLE}" >/dev/null 2>&1 || true
  EXPECT_RUNNING=1
  ok "Installed IO.app (menu bar near clock) & macOS LaunchAgent"

else
  # Desktop autostart for Linux Mint LMDE, Raspberry Pi Desktop, XFCE, GNOME, KDE, MATE
  AUTOSTART_DIR="${HOME}/.config/autostart"
  APPS_DIR="${HOME}/.local/share/applications"
  mkdir -p "${AUTOSTART_DIR}" "${APPS_DIR}"

  AUTOSTART_DESKTOP="[Desktop Entry]
Type=Application
Name=IO
Comment=IO Multi-Platform Agent
Icon=io-agent-online
Exec=${BIN_DIR}/IO --autostart
Terminal=false
Hidden=false
NoDisplay=false
StartupNotify=false
Categories=Utility;Network;
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=4
"
  MENU_DESKTOP="[Desktop Entry]
Type=Application
Name=IO
Comment=IO Multi-Platform Agent
Icon=io-agent-online
Exec=${BIN_DIR}/IO --show
Terminal=false
Categories=Utility;Network;
"
  printf "%s" "${AUTOSTART_DESKTOP}" > "${AUTOSTART_DIR}/io-agent.desktop"
  printf "%s" "${MENU_DESKTOP}" > "${APPS_DIR}/io-agent.desktop"
  AUTOSTART_PATH="${AUTOSTART_DIR}/io-agent.desktop"

  # antiX / IceWM uses ~/.desktop-session/startup instead of ~/.config/autostart
  if [[ -f "${HOME}/.desktop-session/startup" ]]; then
    if ! grep -q "${BIN_DIR}/IO" "${HOME}/.desktop-session/startup" 2>/dev/null; then
      printf "\n## Start IO Multi-Platform Agent in system tray\n(sleep 6 && \"%s/IO\" --autostart) &\n" "${BIN_DIR}" >> "${HOME}/.desktop-session/startup"
    fi
  fi

  # Detect active graphical desktop session even when installer is run over SSH
  GUI_DISPLAY="${DISPLAY:-}"
  GUI_WAYLAND="${WAYLAND_DISPLAY:-}"
  GUI_DBUS="${DBUS_SESSION_BUS_ADDRESS:-}"
  GUI_XDG_RUNTIME="${XDG_RUNTIME_DIR:-}"
  HAS_DESKTOP_TARGET=0

  if [[ -z "${GUI_DISPLAY}" && -z "${GUI_WAYLAND}" ]]; then
    for SESSION_PID in $(pgrep -u "$(id -u)" -f 'wf-panel-pi|pcmanfm-pi|cinnamon|xfce4-panel|xfce4-session|lxpanel|lxsession|gnome-shell|gnome-session|mate-panel|plasmashell|wayfire|labwc|icewm-session|icewm|openbox' 2>/dev/null || true); do
      if [[ -r "/proc/${SESSION_PID}/environ" ]]; then
        CAND_DISPLAY=""
        CAND_WAYLAND=""
        CAND_DBUS=""
        CAND_XDG_RUNTIME=""
        while IFS= read -r -d '' kv; do
          case "${kv}" in
            DISPLAY=*) CAND_DISPLAY="${kv#DISPLAY=}" ;;
            WAYLAND_DISPLAY=*) CAND_WAYLAND="${kv#WAYLAND_DISPLAY=}" ;;
            DBUS_SESSION_BUS_ADDRESS=*) CAND_DBUS="${kv#DBUS_SESSION_BUS_ADDRESS=}" ;;
            XDG_RUNTIME_DIR=*) CAND_XDG_RUNTIME="${kv#XDG_RUNTIME_DIR=}" ;;
          esac
        done < "/proc/${SESSION_PID}/environ"
        if [[ -n "${CAND_DISPLAY}" || -n "${CAND_WAYLAND}" ]]; then
          GUI_DISPLAY="${CAND_DISPLAY}"
          GUI_WAYLAND="${CAND_WAYLAND}"
          [[ -n "${CAND_DBUS}" ]] && GUI_DBUS="${CAND_DBUS}"
          [[ -n "${CAND_XDG_RUNTIME}" ]] && GUI_XDG_RUNTIME="${CAND_XDG_RUNTIME}"
          break
        fi
      fi
    done
  fi

  if command -v systemctl >/dev/null 2>&1 && [[ "$(systemctl get-default 2>/dev/null || true)" == "graphical.target" ]]; then
    HAS_DESKTOP_TARGET=1
  fi

  if [[ -n "${GUI_DISPLAY}" || -n "${GUI_WAYLAND}" ]]; then
    IS_LINUX_DESKTOP=1
    # Disable any stale headless systemd unit so it does not conflict with desktop tray
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user disable --now io-agent.service >/dev/null 2>&1 || true
    fi
    pkill -u "$(id -u)" -f "${INSTALL_DIR}/io_launcher.py" >/dev/null 2>&1 || true
    rm -f "${HOME}/.io-agent/ipc.json"
    sleep 0.5
    info "Starting IO Agent near the clock..."
    GUI_ENV=()
    [[ -n "${GUI_DISPLAY}" ]] && GUI_ENV+=("DISPLAY=${GUI_DISPLAY}")
    [[ -n "${GUI_WAYLAND}" ]] && GUI_ENV+=("WAYLAND_DISPLAY=${GUI_WAYLAND}")
    [[ -n "${GUI_DBUS}" ]] && GUI_ENV+=("DBUS_SESSION_BUS_ADDRESS=${GUI_DBUS}")
    [[ -n "${GUI_XDG_RUNTIME}" ]] && GUI_ENV+=("XDG_RUNTIME_DIR=${GUI_XDG_RUNTIME}")
    env "${GUI_ENV[@]}" \
      nohup "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" >"${HOME}/.io-agent/tray.log" 2>&1 </dev/null &
    EXPECT_RUNNING=1
    ok "IO Agent started in system tray near the clock!"
  elif [[ "${HAS_DESKTOP_TARGET}" -eq 1 ]]; then
    IS_LINUX_DESKTOP=1
    ok "Desktop autostart configured (${AUTOSTART_DIR}/io-agent.desktop) — IO Agent will start on desktop login."
  else
    # Headless Raspberry Pi / Linux: set up systemd user service
    UNIT_DIR="${HOME}/.config/systemd/user"
    mkdir -p "${UNIT_DIR}"
    AUTOSTART_PATH="${UNIT_DIR}/io-agent.service"
    cat > "${UNIT_DIR}/io-agent.service" <<EOF
[Unit]
Description=IO Multi-Platform Agent (Headless)
After=network-online.target

[Service]
Type=simple
ExecStart=${VENV_DIR}/bin/python ${INSTALL_DIR}/io_launcher.py --headless
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
    pkill -u "$(id -u)" -f "${INSTALL_DIR}/io_launcher.py" >/dev/null 2>&1 || true
    rm -f "${HOME}/.io-agent/ipc.json"
    if command -v systemctl >/dev/null 2>&1; then
      loginctl enable-linger "${USER:-$(id -un)}" >/dev/null 2>&1 || true
      systemctl --user daemon-reload >/dev/null 2>&1 || true
      systemctl --user enable --now io-agent.service >/dev/null 2>&1 || \
        nohup "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" --headless >"${HOME}/.io-agent/tray.log" 2>&1 </dev/null &
    else
      nohup "${VENV_DIR}/bin/python" "${INSTALL_DIR}/io_launcher.py" --headless >"${HOME}/.io-agent/tray.log" 2>&1 </dev/null &
    fi
    EXPECT_RUNNING=1
    ok "Headless mode detected — IO Agent started in background & enabled on boot!"
  fi
fi

# 7. Post-Install Self-Verification (never silently claim success if anything failed)
info "Verifying installation..."
VERIFY_FAILED=0

if [[ ! -f "${HOME}/.io-agent/config.json" ]]; then
  err "Missing config file: ${HOME}/.io-agent/config.json"
  VERIFY_FAILED=1
fi
if [[ ! -x "${BIN_DIR}/IO" ]]; then
  err "Missing executable launcher: ${BIN_DIR}/IO"
  VERIFY_FAILED=1
fi
if [[ -n "${AUTOSTART_PATH}" && ! -f "${AUTOSTART_PATH}" ]]; then
  err "Missing autostart entry: ${AUTOSTART_PATH}"
  VERIFY_FAILED=1
fi
if [[ "${IS_LINUX_DESKTOP}" -eq 1 ]]; then
  if ! "${VENV_DIR}/bin/python" -c "import gi; gi.require_version('AyatanaAppIndicator3', '0.1')" >/dev/null 2>&1 && \
     ! "${VENV_DIR}/bin/python" -c "import gi; gi.require_version('AppIndicator3', '0.1')" >/dev/null 2>&1; then
    warn "AppIndicator3 tray library is not installed; on Cinnamon/Mint or Wayland run: sudo apt-get install -y gir1.2-ayatanaappindicator3-0.1"
  fi
fi

if [[ "${EXPECT_RUNNING}" -eq 1 ]]; then
  STARTED_OK=0
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if [[ -f "${HOME}/.io-agent/ipc.json" ]] && pgrep -u "$(id -u)" -f "${INSTALL_DIR}/io_launcher.py" >/dev/null 2>&1; then
      STARTED_OK=1
      break
    fi
    sleep 0.5
  done
  if [[ "${STARTED_OK}" -eq 1 ]]; then
    ok "Verified: IO Agent is running and responding (IPC ready)"
  else
    err "IO Agent failed to stay running after startup!"
    for logfile in "${HOME}/.io-agent/crash.log" "${HOME}/.io-agent/tray.log" "${HOME}/.io-agent/launchd.err.log" "${HOME}/.io-agent/io_agent.log"; do
      if [[ -s "${logfile}" ]]; then
        err "--- Last lines of ${logfile} ---"
        tail -n 15 "${logfile}" >&2 || true
      fi
    done
    VERIFY_FAILED=1
  fi
fi

if [[ "${VERIFY_FAILED}" -ne 0 ]]; then
  err "IO Agent installation verification failed. See errors above."
  exit 1
fi

echo ""
echo "======================================================"
echo "   IO Agent v${APP_VERSION} installed & verified!"
echo "   Device Name : ${DEVICE_NAME}"
echo "   ntfy Topic  : ${NTFY_TOPIC:-disabled}"
echo "   Shared Dir  : ${HOME}/IOShared"
echo "   Launcher    : ${BIN_DIR}/IO"
echo "   Autostart   : ${AUTOSTART_PATH}"
echo "======================================================"
echo ""
}

main "$@"
