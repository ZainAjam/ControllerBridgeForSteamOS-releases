# Controller Bridge for SteamOS

Formerly Controller Wake. It does two jobs on a SteamOS PC:

- **Wake the TV and PC:** when a controller connects, it turns on the TV and switches to the PC's HDMI input, and can wake the PC from sleep where the hardware allows it.
- **Controllers in Steam:** show a controller that Steam doesn't support as one it does, or as a Generic controller with your own button setup, and choose its name, button pictures and drawing.

The TV is controlled directly (Samsung, using its **IP Remote** setting) or through Home Assistant. Everything is set up in a web page served by the PC.

You can also choose a volume to set each time it switches the TV to the PC (**TV** page). This hasn't been tried on a real TV yet.

## Install

On the PC, in Desktop Mode, open a terminal and run:

```bash
git clone https://github.com/ZainAjam/ControllerBridgeForSteamOS-releases.git
```

```bash
cd ControllerBridgeForSteamOS-releases
```

1. Read through the files if you like.
2. Run the installer:

```bash
bash install.sh
```

3. Open **Controller Bridge for SteamOS** from the application menu and follow the setup checklist.

## Update

In the same folder, run `git pull` and then `bash install.sh` again. Your settings are kept. If the app then shows **Update helper**, press it.

## Uninstall

Use the **Uninstall** card in the app (under *Access & system* on large screens).

## What changes on your PC

- The app installs into your home folder and needs no root for waking the TV.
- Changing how controllers look to Steam uses a small helper that runs as root. The app installs it after you enter your password.
- Button pictures and drawings use Steam's debugging connection, which only listens on the PC itself. No Steam program files are edited.

## Notes

- Tested on one SteamOS mini PC with a 2024 Samsung QLED TV. Other hardware may behave differently, and battery, lights, rumble strength, keyboard actions and gyro have not been tried on real hardware.
- Samsung does not document the IP Remote interface, so a TV firmware update could change it. A Steam update could also stop the drawings from appearing.
- Not affiliated with Valve, Samsung, HORI, GameSir or 8BitDo. Their names and logos belong to them. Provided as is, without warranty.
