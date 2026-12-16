#!/usr/bin/env bash
# One-time setup so paired controllers can wake the machine from suspend.
# Usage: sudo ./enable-bt-wake.sh [--adapter hci1] AA:BB:CC:DD:EE:FF [MORE MACs...]
set -euo pipefail
adapter=hci0
if [ "${1:-}" = "--adapter" ]; then
  adapter="${2:?--adapter needs a name like hci1}"
  shift 2
fi
[ $# -ge 1 ] || { echo "usage: sudo $0 [--adapter hciN] <controller MAC> [more MACs...]"; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Run with sudo"; exit 1; }
case "$adapter" in hci[0-9]*) ;; *) echo "Bad adapter name: $adapter"; exit 1 ;; esac

# 1) Controllers should be trusted and allowed to wake the host (BlueZ side). The app also does this
#    when pairing, on the right adapter, so a failure here is not fatal.
for mac in "$@"; do
  bluetoothctl trust "$mac" >/dev/null 2>&1 || true
  bluetoothctl wake "$mac" on >/dev/null 2>&1 || echo "note: couldn't set WakeAllowed for $mac from here (the app sets it while pairing)"
done

# 2) Every device between the adapter and the CPU needs its wake switch on:
#    the adapter, USB hubs, and the USB (xHCI) controller itself.
hci="/sys/class/bluetooth/$adapter/device"
[ -e "$hci" ] || { echo "Adapter $adapter not found. Is it plugged in and is Bluetooth on?"; exit 1; }
dev="$(readlink -f "$hci")"
rules=/etc/udev/rules.d/90-bluetooth-wake.rules
: > "$rules.tmp"
n=0
while [ "$dev" != / ] && [ "$dev" != /sys ]; do
  if [ -f "$dev/idVendor" ] && [ ! -f "$dev/power/wakeup" ] && [ "$n" -eq 0 ]; then
    echo "$adapter ($(cat "$dev/product" 2>/dev/null || echo USB adapter), $(cat "$dev/idVendor"):$(cat "$dev/idProduct")) cannot wake the PC: it doesn't support USB remote wake-up."
    echo "Use another adapter (for example the built-in Bluetooth) or a different dongle."
    rm -f "$rules.tmp"; exit 1
  fi
  if [ -f "$dev/power/wakeup" ]; then
    echo enabled > "$dev/power/wakeup" 2>/dev/null || true
    if [ -f "$dev/idVendor" ]; then
      # Match USB devices by their IDs, not their port, so the dongle can be moved to another port.
      vid="$(cat "$dev/idVendor")"; pid="$(cat "$dev/idProduct")"
      echo "ACTION==\"add\", SUBSYSTEM==\"usb\", ATTR{idVendor}==\"$vid\", ATTR{idProduct}==\"$pid\", ATTR{power/wakeup}=\"enabled\"" >> "$rules.tmp"
      echo "  usb $vid:$pid ($(basename "$dev")): $(cat "$dev/power/wakeup")"
    else
      sub="$(basename "$(readlink -f "$dev/subsystem")")"
      kern="$(basename "$dev")"
      echo "ACTION==\"add\", SUBSYSTEM==\"$sub\", KERNEL==\"$kern\", ATTR{power/wakeup}=\"enabled\"" >> "$rules.tmp"
      echo "  $sub $kern: $(cat "$dev/power/wakeup")"
    fi
    n=$((n+1))
  fi
  dev="$(dirname "$dev")"
done
if [ "$n" -eq 0 ]; then
  rm -f "$rules.tmp"
  echo "No wake-capable device found on $adapter's path; this hardware may not support Bluetooth wake."
  exit 1
fi
mv "$rules.tmp" "$rules"
udevadm control --reload 2>/dev/null || true   # applies the rules on every boot

echo
echo "Wake switches set for $adapter (rule file: $rules)."
echo "Sleep mode: $(cat /sys/power/mem_sleep 2>/dev/null || echo unknown)   (the [bracketed] one is active)"
echo "Next: enable wake-on-USB / Bluetooth in your BIOS, suspend, then press the controller's pairing/Home button."
