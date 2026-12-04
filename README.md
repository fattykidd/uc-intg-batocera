# Batocera integration for Unfolded Circle Remote

Control a [Batocera](https://batocera.org/) retro-gaming box from an [Unfolded Circle](https://www.unfoldedcircle.com/) Remote 3 or Remote Two: see what's playing with its box art, browse and launch your games by system with covers and logos, pause, save and load states, drive EmulationStation's menus with the d-pad, and put the box to sleep or wake it.

This integration is the Remote's side of **[ha-batocera](https://github.com/vjt/ha-batocera) by vjt**. His small helper on the Batocera box publishes the box's state, its game catalog and its covers over MQTT, and that is what this driver reads. None of this works without his work: see [Credits](#credits).

> Not made or supported by Unfolded Circle or the Batocera project.

## Features

- **Media player**: off, idle, playing or paused, with the game's title, system and box art.
- **Game browser**: favourites, recently played, then every system with its logo and game count; folders as EmulationStation shows them; covers on every game. Tap a game to launch it, even while the box is asleep: it is woken first.
- **Power**: Wake-on-LAN to turn on; shut down, or sleep (over SSH) to turn off.
- **In-game controls**: pause, stop, emulator menu, save and load state, save slots, reset, rewind, fast forward, insert coin, screenshot, next disc, bezels.
- **Menu navigation**: the d-pad, OK, back, main menu and quick menu drive EmulationStation, with no need to open its web access to the network.
- **Remote entity**: every command ready on the Remote's buttons and on two on-screen pages, usable without building an activity.
- **Sensors**: game, system, session start and playtime today.

## How it works

```
Remote ──(Integration API)── this driver ──(MQTT)── broker ──(MQTT)── ha-batocera helper on the box
   └──────(cover and logo links)──┘   └──(SSH: sleep, hotkeys, menu keys)──────────────────┘
```

- Everything about the box comes from the helper's retained MQTT topics, so the browser works even while the box sleeps.
- The driver runs a small web server for covers and logos, since the Remote loads pictures from links. Covers are fetched from the box once and cached on disk.
- SSH is optional. It is needed for sleep, the in-game hotkeys and menu navigation. Pause, stop, shutdown, browsing and launching work over MQTT alone.

## Requirements

- A Batocera box with **ha-batocera's helper installed**: install the [ha-batocera](https://github.com/vjt/ha-batocera) integration in Home Assistant and add your box; it installs the helper over SSH.
- The **MQTT broker** ha-batocera uses (for example Home Assistant's Mosquitto add-on), with a login for this driver.
- Wake-on-LAN enabled on the box's network card, for power on.
- Docker on a machine on the same network as the Remote and the box.

## Installation

### 1. A broker login

In Home Assistant: **Settings → Add-ons → Mosquitto broker → Configuration → Logins**, add:

```yaml
- username: uc-batocera
  password: "a-long-random-password"
```

Save and restart the add-on.

### 2. Run the driver

`docker-compose.yml`:

```yaml
services:
  uc-intg-batocera:
    image: ghcr.io/fattykidd/uc-intg-batocera:latest
    container_name: uc-intg-batocera
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./data:/data
    environment:
      - UC_CONFIG_HOME=/data
      - UC_INTEGRATION_INTERFACE=0.0.0.0
      - UC_INTEGRATION_HTTP_PORT=9081
      - UC_DISABLE_MDNS_PUBLISH=false
      - COVER_HTTP_PORT=9082
      - TZ=America/Regina
```

| Setting | Why |
|---|---|
| `network_mode: host` | Wake-on-LAN is a network broadcast, which needs the host's network |
| `./data:/data` | Keeps the setup, the cover cache and today's playtime |
| `UC_INTEGRATION_HTTP_PORT` | The port the Remote connects to |
| `COVER_HTTP_PORT` | The port the Remote loads covers and logos from |
| `TZ` | Your time zone, so "playtime today" starts at your midnight |
| `COVER_HTTP_HOST` (optional) | This machine's IP address, if covers do not show; it is normally found by itself |

### 3. Add it on the Remote

In the Remote's web configurator, add the integration and fill in:

| Field | Value |
|---|---|
| Broker address, port | Your broker, usually port 1883 |
| Broker user name, password | The login from step 1 |
| Box device name | `device=` in `/userdata/system/ha-batocera/ha-batocera.conf` on the box; `batocera` by default |
| Topic prefix | `batocera`, unless changed on the box |
| Box address | The box's IP address (optional, for SSH) |
| SSH user name, password | `root` and Batocera's root password, `linux` by default (optional) |
| Power button turns the box | Off (shut down) or to sleep (needs SSH) |

Setup checks the broker login, that the helper has published your box, and the SSH login when given.

## Buttons

### Media player

| Remote | In a game | In EmulationStation |
|---|---|---|
| Play/pause, tapping the cover | Pause / resume | |
| Stop | Quit the game cleanly | |
| Menu | Emulator menu | Main menu |
| D-pad, OK, back | | Navigate |
| Context menu | | Quick menu |
| Rewind / fast forward | Rewind / fast forward | |
| Red / green | Save state / load state | |
| Yellow / blue | Previous / next save slot | |
| Channel up / down | | Page up / down |

### Remote entity

The same, plus Power (on/off), Previous/Next (rewind/fast forward) and Record (screenshot), and two on-screen pages: **Game** and **Menus**.

### Simple commands

For any button in an activity: `PAUSE`, `EMULATOR_MENU`, `RESET`, `SAVE_STATE`, `LOAD_STATE`, `NEXT_SLOT`, `PREVIOUS_SLOT`, `REWIND`, `FAST_FORWARD`, `INSERT_COIN`, `SCREENSHOT`, `NEXT_DISC`, `TOGGLE_BEZELS`, `UP`, `DOWN`, `LEFT`, `RIGHT`, `OK`, `BACK`, `MAIN_MENU`, `QUICK_MENU`, `PAGE_UP`, `PAGE_DOWN`, `STOP_GAME`, `MENU`.

## Notes

- **OK and back** follow Batocera's default layout (OK is `b`, back is `a`). If you switch A/B in Batocera, change `MenuInput.OK` and `MenuInput.BACK` in `const.py`.
- **Sleep** writes everything to disk before suspending, so a box that loses power while asleep starts up as cleanly as after a shutdown.
- **Home Assistant's lock**: while ha-batocera's lock is on, launches are refused and the driver logs why.
- **Logos** drawn with text in a theme may come out blank, as the image has no fonts.

## Credits

This driver stands on other people's work, with thanks:

| Project | Author | Licence | Used for |
|---|---|---|---|
| [ha-batocera](https://github.com/vjt/ha-batocera) | vjt (Marcello Barnaba) | MIT | The helper on the box and its MQTT protocol: everything this driver knows about the box |
| [ucapi-framework](https://github.com/JackJPowell/ucapi-framework) and [uc-intg-template](https://github.com/JackJPowell/uc-intg-template) | Jack Powell | MPL-2.0 (template) | The driver's foundation and layout |
| [uc-intg-psn](https://github.com/JackJPowell/uc-intg-psn) | Jack Powell | | The model for the remote entity and the game browser |
| [integration-python-library](https://github.com/unfoldedcircle/integration-python-library) (ucapi) | Unfolded Circle | MPL-2.0 | The Integration API, and the arrow icons from its example driver |
| [Batocera](https://batocera.org/) | The Batocera team | | EmulationStation's `/input` and `hotkeygen`, used for menu keys and in-game controls |
| [aiomqtt](https://github.com/empicano/aiomqtt) | empicano and contributors | BSD-3-Clause | MQTT |
| [AsyncSSH](https://github.com/ronf/asyncssh) | Ron Frederick | EPL-2.0 or GPL-2.0+ | SSH |
| [aiohttp](https://github.com/aio-libs/aiohttp) | aio-libs | Apache-2.0 | The cover server |
| [resvg-py](https://github.com/baseplate-admin/resvg-py) | baseplate-admin | MIT | Drawing SVG logos |
| [Pillow](https://github.com/python-pillow/Pillow) | Jeffrey A. Clark and contributors | MIT-CMU | Logo tiles |

Built with help from Claude (Anthropic).

## Licence

[Mozilla Public License 2.0](LICENSE), like the integration template it started from.
