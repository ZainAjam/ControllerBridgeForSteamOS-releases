# Controller Wake (ConnectAndSwitchForSteamOS)

When a Bluetooth controller connects, this turns on your TV and switches it to your SteamOS PC's HDMI input. It can also wake the PC from sleep (where the hardware allows it) and turn the TV off when the PC sleeps.

It controls a Samsung TV directly over your home network (the TV's **IP Remote** setting), or works through Home Assistant. Settings are changed in a web page served by the PC.

## Install

On the PC, in Desktop Mode:

1. Download the zip from the [latest release](../../releases/latest) and extract it.
2. Open a terminal in the extracted folder and run:

```bash
bash install.sh
```

3. Open **Controller Wake** from the application menu and follow the setup checklist.

## Update

Download the newer zip, extract it and run `bash install.sh` again. Your settings are kept.

## Uninstall

Use the **Uninstall** card in the app (under *Access & system* on large screens).

## Notes

- Tested on one SteamOS mini PC with a 2024 Samsung QLED TV and the Wireless HORIPAD for Steam. Other hardware may behave differently.
- Samsung does not document the IP Remote interface, so a TV firmware update could change it.
- Not affiliated with Valve, Samsung or HORI. Provided as is, without warranty.
