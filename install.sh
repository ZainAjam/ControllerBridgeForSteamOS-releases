#!/usr/bin/env bash
# Installs Controller Bridge for SteamOS for the current user (no root needed).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
dest="$HOME/.local/share/controller-wake"

mkdir -p "$dest" "$HOME/.local/share/applications"
install -m 755 "$here/controller_wake.py" "$dest/"
install -m 644 "$here/ui.html" "$dest/"
install -m 644 "$here/controller_spoof.py" "$here/steam_glyphs.py" "$here/steam_looks.py" "$here/steam_art.py" "$here/steam_overlay.py" "$here/steam_stock.py" "$dest/"
install -m 755 "$here/enable-bt-wake.sh" "$here/setup-controllers.sh" "$dest/"

cat > "$HOME/.local/share/applications/controller-wake.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Controller Bridge for SteamOS
Comment=Turn on the TV when the controller connects
Exec=python3 $dest/controller_wake.py
Icon=input-gaming
Terminal=false
Categories=Utility;Settings;
DESK

# Remove the Game Mode shortcut that older versions installed.
rm -f "$HOME/.local/share/applications/controller-wake-gamemode.desktop" "$dest/game-mode.sh" "$dest/setup-usb.sh"

# A service that was already running keeps using the OLD code until restarted.
if systemctl --user try-restart controller-wake.service 2>/dev/null; then
  echo "Restarted the background service so it runs the new version."
fi

if [ -f /etc/controller-wake/controller_spoof.py ] && ! cmp -s "$here/controller_spoof.py" /etc/controller-wake/controller_spoof.py; then
  echo "The helper that changes how controllers look to Steam has a new version: open the app and press Update helper to use it."
fi

echo "Installed. Open 'Controller Bridge for SteamOS' from the application menu (or run: python3 $dest/controller_wake.py)."
echo "In the GUI, tick 'Run in the background at login'."
