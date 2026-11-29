#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/applications"
SYSTEMD_DIR="${HOME}/.config/systemd/user"

mkdir -p "$BIN_DIR" "$APP_DIR" "$SYSTEMD_DIR"

cat > "${BIN_DIR}/doublewifi" <<EOF
#!/usr/bin/env bash
cd "${REPO_DIR}"
exec python3 -m doublewifi "\$@"
EOF
chmod +x "${BIN_DIR}/doublewifi"

DESKTOP_CONTENT="[Desktop Entry]
Type=Application
Name=DoubleWiFi (Made by Muheeb)
GenericName=Multi-WAN Speed Combiner
Comment=Combine Wi-Fi + Ethernet Speed | Muheeb Bin Nadeem • Support Askari Bank: 02110200000209
Exec=${BIN_DIR}/doublewifi
Icon=network-wireless
Terminal=false
Categories=Network;System;
StartupNotify=true"

printf '%s\n' "$DESKTOP_CONTENT" > "${APP_DIR}/doublewifi.desktop"
chmod +x "${APP_DIR}/doublewifi.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

if [[ -d "${HOME}/Desktop" ]]; then
  printf '%s\n' "$DESKTOP_CONTENT" > "${HOME}/Desktop/DoubleWiFi.desktop"
  chmod +x "${HOME}/Desktop/DoubleWiFi.desktop"
  if command -v gio >/dev/null 2>&1; then
    gio set "${HOME}/Desktop/DoubleWiFi.desktop" metadata::trusted true 2>/dev/null || true
  fi
fi

cat > "${SYSTEMD_DIR}/doublewifi.service" <<EOF
[Unit]
Description=DoubleWiFi Multi-WAN Speed Combiner
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
ExecStart=${BIN_DIR}/doublewifi --no-browser
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

if command -v systemctl >/dev/null 2>&1 && systemctl --user is-system-running >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable --now doublewifi.service
  echo "Enabled and started systemd user service: doublewifi.service"
fi

echo "Installed CLI launcher at ${BIN_DIR}/doublewifi"
echo "Installed desktop menu entry at ${APP_DIR}/doublewifi.desktop"
if [[ -f "${HOME}/Desktop/DoubleWiFi.desktop" ]]; then
  echo "Installed Desktop shortcut at ${HOME}/Desktop/DoubleWiFi.desktop"
fi
