#!/usr/bin/env bash
# Uninstall IO Multi-Platform Agent on macOS, Linux Mint LMDE, and Raspberry Pi

set -euo pipefail

echo "[IO Uninstall] Stopping IO Agent..."
pkill -f "io_launcher.py" >/dev/null 2>&1 || true
pkill -f "io_agent.ui" >/dev/null 2>&1 || true

if [[ "$(uname -s)" == "Darwin" ]]; then
  PLIST="${HOME}/Library/LaunchAgents/com.iomodule.io.plist"
  launchctl unload "${PLIST}" >/dev/null 2>&1 || true
  rm -f "${PLIST}"
  rm -rf "${HOME}/Applications/IO.app"
else
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now io-agent.service >/dev/null 2>&1 || true
  fi
  rm -f "${HOME}/.config/systemd/user/io-agent.service"
  rm -f "${HOME}/.config/autostart/io-agent.desktop"
  rm -f "${HOME}/.local/share/applications/io-agent.desktop"
fi

rm -f "${HOME}/.local/bin/IO"
rm -rf "${HOME}/.io-agent/IOModule" "${HOME}/.io-agent/venv"

echo "[IO Uninstall] IO Agent removed."
echo "Note: Your config (~/.io-agent/config.json) and shared folder (~/IOShared) were preserved."
