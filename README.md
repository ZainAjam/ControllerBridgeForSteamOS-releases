# Controller Bridge for SteamOS

**Pick up your controller. The TV turns on, switches to your PC, and Steam shows your controller the way it should.**

Controller Bridge is for anyone who plays on a SteamOS PC in the living room, especially with a controller Steam doesn't fully recognise. It runs on the PC, you set it up in your web browser, and there's nothing extra to install.

![The Controllers page](images/controllers.png)

## Sit down and play

- **One button to start.** When your controller connects, your TV turns on and switches to the PC's HDMI input. Where your hardware allows it, the PC wakes from sleep too.
- **No TV remote.** Press the Steam/Guide button to jump back to the PC's input. Set a volume for when the TV switches to the PC *(new, not yet tried on a real TV)*.
- **Or use your remote.** A USB remote or keyboard with its own receiver can wake the PC and switch the TV to it, with a button you choose while the PC is on *(new, not yet tried on a real sleep and wake)*.
- **Everything off together.** When the PC goes to sleep, the TV can turn off, as long as it's still showing the PC.
- **Direct to your Samsung TV.** No Home Assistant, SmartThings account or subscription needed. Prefer Home Assistant? That works too.

![The TV page](images/tv.png)

## Will it work with my TV?

**What the app uses:** to switch HDMI inputs it uses Samsung's **IP Remote** feature (Samsung also calls it **IP Control**), which accepts commands over your home network. It does **not** use HDMI-CEC (Anynet+), infrared or SmartThings.

**Check your TV before installing:**

1. It's a Samsung TV.
2. Its menus have an **IP Remote** switch, usually under **Settings > Connection > Network > Expert Settings** (names vary by model year). Turn it on.
3. The TV and the PC are on the same home network.

If all three are true, your TV is a candidate. The real check comes after installing: pair with the TV (choose **Allow** on its screen), pick HDMI1 to HDMI4 and press **Test: switch input**. So far only a **2024 Samsung QN90D** has been tested.

**No IP Remote, or another brand?** The app can work through [Home Assistant](https://www.home-assistant.io/) instead, if Home Assistant can change your TV's input.

## Make any controller feel native

Your controller has back buttons, gyro or rumble. Steam should know about them.

- **Show it to Steam as a model Steam supports:** DualSense, DualShock 4, Switch Pro, Xbox, Steam Controller, Steam Deck, 8BitDo, HORIPAD and more. You get that model's button prompts and features, as far as your controller can provide them.
- **Or go Generic** and decide what every button does, including four back buttons and keys such as screenshot or the Steam overlay.
- **Choose what you see:** the controller's name, its button pictures, and the drawing Steam shows on the test screen, at game launch and in the Resume Game menu.
- **Check before you play.** A button, stick, gyro and vibration check shows what Steam will receive.
- **Fine-tune it** with vibration strength, light colour and low-battery warnings, where the controller supports them.

## Drawings of your controller, not someone else's

Line drawings in Steam's own style that light up as you press. Use one of these, one of Steam's, or your own SVG.

![Some of the included controller drawings](images/drawings.svg)

GameSir Tarantula Pro, Cyclone, Cyclone 2, Nova Lite, Nova Lite 2, G7 Pro and Super Nova; 8BitDo Ultimate, Ultimate 2, Pro 3 and Pro 2.

## Easy to live with

- A setup checklist and guided controller setup, with a button for most steps
- Set it up from the PC, or from your phone on your home network with a password
- Backup and restore, and copy settings from one controller to another
- A health check with a Repair button, for after SteamOS updates
- A clean uninstall

## Install

On the PC, in Desktop Mode, open a terminal and run:

```bash
git clone https://github.com/ZainAjam/ControllerBridgeForSteamOS-releases.git
```

```bash
cd ControllerBridgeForSteamOS-releases
```

```bash
bash install.sh
```

Then open **Controller Bridge for SteamOS** from the application menu and follow the setup checklist. It works in both Desktop and Gaming Mode; you change settings from Desktop Mode or another device.

**Update:** run `git pull` and `bash install.sh` in the same folder. Your settings are kept. If the app then shows **Update helper**, press it.

**Uninstall:** use the **Uninstall** card in the app.

## Before you install

**What it changes on your PC**

- The app installs into your home folder.
- Showing a controller as another model uses a small helper that runs as **root**. It is installed only after you enter your password, and it has no network access.
- Drawings use Steam's debugging connection, which only listens on the PC itself. **While it is on, any program running on the PC can control Steam, including your signed-in account.** It is off when no controller has a drawing.
- Custom button pictures replace Steam's picture files. The originals are kept and put back when you clear a picture or uninstall.

**What has and hasn't been tested**

- Developed on one SteamOS mini PC with a 2024 Samsung TV. Other hardware may behave differently.
- Battery, lights, rumble strength, keyboard actions, gyro, the volume setting and waking with a remote haven't been tried on real hardware. Many of the controller models have only been tested in simulation.
- A controller can only pass on what it sends: some modes leave out vibration, gyro or extra buttons.
- Whether your PC can wake from a controller depends on its hardware.
- Samsung doesn't document its IP Remote interface, so a TV update could change it. A Steam update could stop the drawings appearing.

Not affiliated with Valve, Samsung, HORI, GameSir, 8BitDo, Sony, Nintendo or Microsoft. Their names and logos belong to them. Provided as is, without warranty.
