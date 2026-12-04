[Русский](README.md) · **English**

# Home Weather Station

A complete set of programs for a DIY weather station: firmware for the **ESP32-S2** with sensors,
server-side software for the **Orange Pi Zero 2** (data collection and storage, reports, charts, archive), web interfaces,
a Telegram bot, an e-mail interface and an Android app.

> **Note on languages.** The code comments and the messages printed by the programs are in Russian.
> The documentation is available in Russian and English.

## How it all works

```
 DS18B20 ─┐
 BMP280  ─┼─ ESP32-S2 ──Wi-Fi──┬─ TCP 8751 ─► weather-server ──► SQLite ◄───────┐
 HTU21D  ─┘                    └─ TCP 8752 ─► weather-log ──► log file          │ read
                                                                                 │
   weather-station (web, :200) ◄──────────────────────────────────────────────── ┤
   weather-reporter / weather-plot ──► weather-archive-daily ──► archive ──► weather-archive (web, :201)
   weather-bot (Telegram) · weather-mail (e-mail) · weather-base (:8753) ──► Android app
```

For a detailed description of the connections, ports, paths and database format, see [docs/ARCHITECTURE.en.md](docs/ARCHITECTURE.en.md).

## Repository contents

Each directory is a standalone program with its own `README.en.md` (and a Russian `README.md`), `Makefile` and (where available) tests.

| Directory | Purpose | Language |
|---|---|---|
| [`esp32-s2_weather-station_v3`](esp32-s2_weather-station_v3/README.en.md) | station firmware (ESP-IDF 5.1) | C |
| [`weather-server`](weather-server/README.en.md) | receives measurements from the station over the network, writes them to SQLite (port 8751) | C |
| [`weather-log`](weather-log/README.en.md) | receives and records the station's service messages (port 8752) | C |
| [`weather-reporter`](weather-reporter/README.en.md) | text statistics report from the database | C |
| [`weather-plot`](weather-plot/README.en.md) | charts from the database in PNG format | C (cairo) |
| [`weather-archive-daily`](weather-archive-daily/README.en.md) | daily generation of the archive of reports and charts | bash |
| [`weather-station`](weather-station/README.en.md) | web interface: current weather, forecast, statistics (port 200) | Python, HTML/JS |
| [`weather-archive`](weather-archive/README.en.md) | web interface for the archive of reports and charts (port 201) | Python, HTML/JS |
| [`weather-bot`](weather-bot/README.en.md) | Telegram bot | Python |
| [`weather-mail`](weather-mail/README.en.md) | retrieving data by e-mail | Python |
| [`weather-db-client`](weather-db-client/README.en.md) | client for other projects: requests a copy of the database by e-mail | Python |
| [`weather-base`](weather-base/README.en.md) | database synchronization server for the Android app (port 8753) | C |
| [`weather-app`](weather-app/README.en.md) | Android app | Kotlin |

## What you will need

* **Station:** an ESP32-S2 board (developed on the Lolin/Wemos S2 mini), DS18B20, BMP280 and HTU21D sensors,
  and ESP-IDF 5.1.x on a computer for building. The wiring diagram is in the firmware README.
* **Server:** any Linux with systemd; developed and tested on the Orange Pi Zero 2 (Armbian / Ubuntu 24.04 arm64).
  To build the C programs: `sudo apt install build-essential libsqlite3-dev libcairo2-dev fonts-dejavu-core`.

## Quick start

Installation order (see the README of each directory for details):

1. **Server, required part.** Create the `weather_station` user and the `/weather_fs` directory
   (see [weather-server](weather-server/README.en.md#requirements)), then in each of the directories
   `weather-server`, `weather-log`, `weather-station` run `make && sudo make install`
   (`weather-station` has no build step, only `sudo make install`).
2. **Firmware.** In `esp32-s2_weather-station_v3` set the Wi-Fi and the server address via `idf.py menuconfig`,
   then build and flash the board ([instructions](esp32-s2_weather-station_v3/README.en.md)).
3. **Reports, charts, archive (optional).** `weather-reporter`, `weather-plot`, then `weather-archive-daily`
   and `weather-archive`.
4. **Additional interfaces (optional).** `weather-bot`, `weather-mail`, `weather-base` + `weather-app`.

To install each program, run `sudo make install`; to remove it, `sudo make uninstall`; `make help` lists all targets.

```bash
git clone https://github.com/Dmitriy-Eliseev/home-weather-station.git
cd home-weather-station/weather-server && make && sudo make install
```

## Default settings you should change

The examples and defaults use the author's home network: server `192.168.3.100`, station
`192.168.3.200`, and the Europe/Moscow time zone in reports. Replace the addresses with your own (the firmware's `menuconfig`,
`/etc/weather-server.conf`, `/etc/weather-log.conf`, etc.). The e-mail addresses in the examples are fictitious (`example.com`).

## Security

The programs are designed for a **trusted home network**: the web interfaces and data-receiving ports require no
authentication, do not use HTTPS and must not be directly reachable from the Internet. For access from outside, use
a VPN, or the e-mail interface, the Telegram bot or the app. Passwords and tokens are stored only in configuration files
in `/etc` (mode 600) and must not end up in the repository, which contains only `*.example` files.

## Tests

| Directory | Command |
|---|---|
| `esp32-s2_weather-station_v3` | `make -C esp32-s2_weather-station_v3/test test` (requires gcc and libz-dev) |
| `weather-reporter`, `weather-plot`, `weather-base`, `weather-mail`, `weather-bot`, `weather-archive-daily` | `make test` in the directory |
| `weather-db-client` | `python3 tests/test_client.py` in the directory (uses the neighboring `weather-mail` directory) |

The firmware's sensor drivers, Wi-Fi and socket code, and the Android app are not covered by automated
tests and were verified on real hardware.

## License

The project is distributed under the [MIT](LICENSE) license. Copyright (C) 2026 Dmitriy Eliseev.
For information about dependencies and third-party materials, see [THIRD_PARTY_NOTICES.en.md](THIRD_PARTY_NOTICES.en.md).
For contribution rules, see [CONTRIBUTING.en.md](CONTRIBUTING.en.md).
