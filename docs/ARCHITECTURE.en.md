<!--
  Copyright (C) 2026 Dmitriy Eliseev
  SPDX-License-Identifier: MIT
-->
[Русский](ARCHITECTURE.md) · **English**

# System Architecture

This document describes how the programs in the repository are connected to each other. For details of each program, see its `README.md`.

## Nodes

* **Station** — an ESP32-S2 board with sensors. Every 120 s it averages the readings and sends them to the server.
* **Server** — a single-board computer running Linux and systemd (Orange Pi Zero 2). It receives the data, stores it
  in SQLite and serves all the interfaces.
* **Clients** — a browser, Telegram, e-mail, the Android app, and also third-party projects (`weather-db-client`).

## Data flows

```
                         ┌───────────────────────────────── server ──────────────────────────────────┐
 ESP32-S2 ─ TCP 8751 ──► │ weather-server ──► /weather_fs/weather_data.db (SQLite, "Sensors data")   │
          ─ TCP 8752 ──► │ weather-log    ──► /weather_fs/weather-station.log                        │
                         │                                                                           │
 browser ─ HTTP 200 ───► │ weather-station ──(reads DB)                                              │
 browser ─ HTTP 201 ───► │ weather-archive ──(reads archive)                                         │
 app ─ HTTP 8753 ──────► │ weather-base    ──(reads DB)                                              │
 Telegram ◄──► bot       │ weather-bot  ──(reads DB and archive, calls reporter/plot)                │
 e-mail ◄──► IMAP/SMTP   │ weather-mail ──(reads DB and archive, calls reporter; DB copy)            │
                         │ systemd timer ► weather-archive-daily ► weather-reporter, weather-plot    │
                         │                       └──► /weather_station_archive, /weather_station_plot_archive
                         └───────────────────────────────────────────────────────────────────────────┘
```

The only program that writes to the database is `weather-server`. All the others open it read-only.

## Default ports and paths

| Program | Port | Data |
|---|---|---|
| `weather-server` | TCP 8751 (receives station packets) | writes `/weather_fs/weather_data.db` |
| `weather-log` | TCP 8752 | writes `/weather_fs/weather-station.log` |
| `weather-station` | HTTP 200 | reads the database |
| `weather-archive` | HTTP 201 | reads `/weather_station_archive`, `/weather_station_plot_archive` |
| `weather-base` | HTTP 8753 | reads the database |
| `weather-archive-daily` | — | writes `/weather_station_archive/YYYY-MM-DD.txt` and `/weather_station_plot_archive/YYYY-MM-DD/*.png` |
| `weather-bot`, `weather-mail` | outgoing connections (Telegram, IMAP/SMTP) | read the database and archive; settings file in `/etc` |

All paths and ports are configurable (`/etc/*.conf` files, environment variables, the firmware's `menuconfig`).

## Data format

**Station packet** (TCP 8751): 32 bytes, little-endian — an `int64` timestamp, five `float` values
(DS18B20 temperature, BMP280 pressure, HTU21D humidity, BMP280 temperature, HTU21D temperature) and a `uint32` CRC32
over the first 28 bytes. For details, see the README of [`weather-server`](../weather-server/README.en.md) and of the
[firmware](../esp32-s2_weather-station_v3/README.en.md#protocol-and-service-messages).

**Database** — SQLite, table `"Sensors data"`:

| Column | Contents |
|---|---|
| `ID` | auto-incremented number |
| `Timestamp` | Unix time, unique |
| `DS18B20_temp` | outdoor temperature, °C |
| `BMP280_press` | pressure, mmHg |
| `HTU21D_hum` | humidity, % |
| `BMP280_temp`, `HTU21D_temp` | temperature from the two indoor sensors, °C |
| `BMP280_HTU21D_avg_temp` | indoor temperature (average), °C |

**App protocol** — `weather-base` serves records over HTTP; it is described in [`weather-base/PROTOCOL.en.md`](../weather-base/PROTOCOL.en.md).
Outside the home network, the app receives a copy of the database by e-mail via `weather-mail` (the `get-weather-db` command,
described in [`weather-db-client/README.en.md`](../weather-db-client/README.en.md)).

## Dependencies between programs

| Program | Calls / uses |
|---|---|
| `weather-archive-daily` | `weather-reporter`, `weather-plot` |
| `weather-bot` | `weather-reporter`, `weather-plot`, the archive |
| `weather-mail` | `weather-reporter`, the archive |
| `weather-db-client` | `weather-mail` (by e-mail); its tests use the `weather-mail` code from the neighboring directory |
| `weather-app` | `weather-base` (on the local network), `weather-mail` (by e-mail) |

## Reliability

The server services run under systemd as `Type=notify` with a watchdog timer and are restarted
if they hang. The programs try not to write to the system drive (SQLite is opened read-only, temporary
files are kept in memory or in `/tmp`) so as not to wear out the SD card/eMMC. The firmware reboots itself if tasks hang,
Wi-Fi is lost or memory runs out.
