#!/usr/bin/env bash
# Root-only setup for controllers. CONTROLLER is a Bluetooth address (aa:bb:cc:dd:ee:ff) or a USB ID (2dc8:3106).
#   sudo ./setup-controllers.sh wake [--adapter hci1] CONTROLLER...      let them wake the PC from sleep
#   sudo ./setup-controllers.sh spoof CONTROLLER=dualsense [more...]     show them to Steam as another model
#   sudo ./setup-controllers.sh spoof-off                                undo "spoof"
#   sudo ./setup-controllers.sh remove                                   undo "spoof" and the USB wake rules
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
SYS="${CW_SYS:-/sys}"      # CW_* are only for testing against a fake system
ETC="${CW_ETC:-/etc}"
wake_rules="$ETC/udev/rules.d/90-usb-controller-wake.rules"
spoof_rules="$ETC/udev/rules.d/72-controller-wake-spoof.rules"   # after uaccess is tagged (70), before it is applied (73)
spoof_dir="$ETC/controller-wake"                                 # root-owned: the service must not run a user-writable file
unit="controller-wake-spoof.service"
unit_file="$ETC/systemd/system/$unit"

usage() { sed -n '2,6s/^# *//p' "$0"; exit 1; }
[ $# -ge 1 ] || usage
[ -n "${CW_ETC:-}" ] || [ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }

is_usb() { [[ "$1" =~ ^[0-9a-f]{4}:[0-9a-f]{4}$ ]]; }
is_bt()  { [[ "$1" =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]]; }
reload() { udevadm control --reload 2>/dev/null || true; }

wake() {
  local adapter=hci0 id failed=0 usb=() bt=()
  if [ "${1:-}" = "--adapter" ]; then adapter="${2:?--adapter needs a name like hci1}"; shift 2; fi
  for id in "$@"; do
    if is_usb "$id"; then usb+=("$id"); elif is_bt "$id"; then bt+=("$id"); else echo "Not a controller: $id"; exit 1; fi
  done
  # Each kind is set up even if the other one can't be.
  if [ ${#usb[@]} -gt 0 ]; then ( set -e; wake_usb "${usb[@]}" ) || failed=1; fi
  if [ ${#bt[@]} -gt 0 ]; then bash "$here/enable-bt-wake.sh" --adapter "$adapter" "${bt[@]}" || failed=1; fi
  return $failed
}

wake_usb() {
  local tmp found=0 id vid dev up
  tmp="$(mktemp)"
  echo "# Written by Controller Bridge for SteamOS" > "$tmp"
  for id in "$@"; do
    vid="${id%%:*}"
    # A dongle often changes its product ID when the controller is switched off, so match the maker only.
    echo "ACTION==\"add|change\", SUBSYSTEM==\"usb\", ENV{DEVTYPE}==\"usb_device\", ATTR{idVendor}==\"$vid\", TEST==\"power/wakeup\", ATTR{power/wakeup}=\"enabled\"" >> "$tmp"
    for dev in "$SYS"/bus/usb/devices/*; do
      [ -f "$dev/idVendor" ] && [ "$(cat "$dev/idVendor")" = "$vid" ] || continue
      found=1
      up="$(readlink -f "$dev")"
      if [ -f "$up/power/wakeup" ]; then
        echo enabled > "$up/power/wakeup"
        echo "  dongle $(basename "$up"): can signal a wake itself"
      else
        echo "  dongle $(basename "$up"): can't signal a wake itself, so the PC will wake when the dongle reconnects"
      fi
      # Everything above it: hubs, the USB controller, and the PCI bridges.
      while up="$(dirname "$up")"; [ "$up" != / ] && [ "$up" != "$SYS" ] && [ "$up" != "$(readlink -f "$SYS")" ]; do
        [ -f "$up/power/wakeup" ] || continue
        echo enabled > "$up/power/wakeup" 2>/dev/null || true
        echo "  $(basename "$up"): $(cat "$up/power/wakeup")"
        if [ -f "$up/idVendor" ] && [[ "$(basename "$up")" == usb* ]]; then
          # Root hub: named by the USB controller it belongs to, because bus numbers can change between boots.
          echo "ACTION==\"add|change\", SUBSYSTEM==\"usb\", KERNEL==\"usb*\", KERNELS==\"$(basename "$(dirname "$up")")\", ATTR{power/wakeup}=\"enabled\"" >> "$tmp"
        elif [ -f "$up/idVendor" ]; then
          echo "ACTION==\"add|change\", SUBSYSTEM==\"usb\", ATTR{idVendor}==\"$(cat "$up/idVendor")\", ATTR{idProduct}==\"$(cat "$up/idProduct")\", ATTR{power/wakeup}=\"enabled\"" >> "$tmp"
        else
          echo "ACTION==\"add|change\", SUBSYSTEM==\"$(basename "$(readlink -f "$up/subsystem")")\", KERNEL==\"$(basename "$up")\", ATTR{power/wakeup}=\"enabled\"" >> "$tmp"
        fi
      done
    done
  done
  if [ "$found" -eq 0 ]; then
    rm -f "$tmp"; echo "None of these dongles are plugged in. Plug the dongle in and try again."; exit 1
  fi
  mkdir -p "$(dirname "$wake_rules")"
  awk '!seen[$0]++' "$tmp" > "$wake_rules"; rm -f "$tmp"; chmod 644 "$wake_rules"
  reload
  echo "USB wake is on (rule file: $wake_rules)."
}

spoof() {
  local pair id match hide='TEST=="/run/controller-wake/ready", MODE="0600", GROUP="root", TAG-="uaccess"'
  for pair in "$@"; do id="${pair%%=*}"; is_usb "$id" || is_bt "$id" || { echo "Not a controller: $id"; exit 1; }; done
  mkdir -p "$spoof_dir" "$(dirname "$spoof_rules")" "$(dirname "$unit_file")"
  chmod 755 "$spoof_dir"
  install -m 755 "$here/controller_spoof.py" "$spoof_dir/controller_spoof.py"
  python3 -I "$spoof_dir/controller_spoof.py" --write-config "$spoof_dir/spoof.json" "$@"
  chmod 644 "$spoof_dir/spoof.json"
  # Hide the real controller from Steam, but only while the service is running: if it stops or fails,
  # the controller simply goes back to normal the next time it connects.
  {
    echo "# Written by Controller Bridge for SteamOS"
    for pair in "$@"; do
      id="${pair%%=*}"
      if is_usb "$id"; then
        echo "SUBSYSTEM==\"input|hidraw\", KERNEL==\"event*|js*|hidraw*\", ATTRS{idVendor}==\"${id%%:*}\", ATTRS{idProduct}==\"${id##*:}\", $hide"
      else
        match="${id,,}|${id^^}"
        echo "SUBSYSTEM==\"input\", KERNEL==\"event*|js*\", ATTRS{uniq}==\"$match\", $hide"
        echo "SUBSYSTEM==\"hidraw\", IMPORT{parent}=\"HID_UNIQ\", ENV{HID_UNIQ}==\"$match\", $hide"
      fi
    done
    echo "# Steam may use the virtual controllers (they carry this text in HID_PHYS)."
    echo 'SUBSYSTEM=="hidraw", IMPORT{parent}="HID_PHYS", ENV{HID_PHYS}=="controller-wake/*", MODE="0660", TAG+="uaccess"'
    # Motion sensors of a generic controller: udev gives nobody but root an accelerometer otherwise.
    echo 'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{phys}=="controller-wake/*", MODE="0660", TAG+="uaccess"'
  } > "$spoof_rules"
  chmod 644 "$spoof_rules"
  cat > "$unit_file" <<UNIT
[Unit]
Description=Controller Bridge for SteamOS: show controllers to Steam as other models

[Service]
ExecStart=/usr/bin/python3 -I $spoof_dir/controller_spoof.py
RuntimeDirectory=controller-wake
Restart=always
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateNetwork=yes

[Install]
WantedBy=multi-user.target
UNIT
  chmod 644 "$unit_file"
  reload
  systemctl daemon-reload
  systemctl enable "$unit"
  systemctl restart "$unit"
  sleep 1
  systemctl is-active --quiet "$unit" || { echo "The service didn't start. See: journalctl -u $unit -n 30"; exit 1; }
  echo "Spoofing is on. Switch the controller off and on again so Steam picks it up."
}

spoof_off() {
  systemctl disable --now "$unit" 2>/dev/null || true
  rm -f "$unit_file" "$spoof_rules"
  rm -rf "$spoof_dir"
  systemctl daemon-reload 2>/dev/null || true
  reload
  echo "Spoofing is off. Switch the controller off and on again to get its own identity back."
}

cmd="$1"; shift
case "$cmd" in
  wake)      [ $# -ge 1 ] || usage; wake "$@" ;;
  spoof)     [ $# -ge 1 ] || usage; spoof "$@" ;;
  spoof-off) spoof_off ;;
  remove)    spoof_off; rm -f "$wake_rules"; reload; echo "USB wake rules removed." ;;
  *)         usage ;;
esac
