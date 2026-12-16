# Controller Wake (ConnectAndSwitchForSteamOS)

When a Bluetooth controller connects, this turns on your TV and switches it to your SteamOS PC's HDMI input. It can also wake the PC from sleep (where the hardware allows it) and turn the TV off when the PC sleeps.

It controls a Samsung TV directly over your home network (the TV's **IP Remote** setting), or works through Home Assistant. Settings are changed in a web page served by the PC.

## Files

| File | What it does |
|---|---|
| `controller_wake.py` | The app: watches the controllers, controls the TV, serves the settings page |
| `ui.html` | The settings page |
| `install.sh` | Copies the app into your home folder and adds a menu entry |
| `enable-bt-wake.sh` | Lets the PC wake from Bluetooth; the app runs it with your password |

## Install

On the PC, in Desktop Mode, open a terminal and run:

```bash
git clone https://github.com/ZainAjam/ConnectAndSwitchForSteamOS-releases.git
```

```bash
cd ConnectAndSwitchForSteamOS-releases
```

1. Read through the files if you like.
2. Run the installer:

```bash
bash install.sh
```

3. Open **Controller Wake** from the application menu and follow the setup checklist.

## Update

In the same folder, run `git pull` and then `bash install.sh` again. Your settings are kept.

## Uninstall

Use the **Uninstall** card in the app (under *Access & system* on large screens).

## Notes

- Tested on one SteamOS mini PC with a 2024 Samsung QLED TV and the Wireless HORIPAD for Steam. Other hardware may behave differently.
- Samsung does not document the IP Remote interface, so a TV firmware update could change it.
- Not affiliated with Valve, Samsung or HORI. Provided as is, without warranty.
