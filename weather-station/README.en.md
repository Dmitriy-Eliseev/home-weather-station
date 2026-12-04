[Русский](README.md) · **English**

# weather-station — weather station web interface

A small web server that shows the weather station's data in a browser: current values,
a short-term forecast, statistics for a selected period, and charts. It takes data from the SQLite database
that the **weather-server** program writes to, and does not write anything to it itself.

```
station (ESP32-S2) --TCP 8751--> weather-server --> SQLite (/weather_fs/weather_data.db)
                                                          |  read-only
browser <--HTTP, port 200-----------------------  weather-station (this program)
```

## Contents

| File | Purpose |
|---|---|
| `weather_station.py` | HTTP server and API (Python 3 standard library only) |
| `index.html` | Interface page (markup, styles and scripts in a single file, no external libraries and no Internet access) |
| `weather-station.service.in` | systemd unit template |
| `Makefile` | Installation, uninstallation and service management |

## Requirements

- Linux with systemd;
- Python 3 (`/usr/bin/python3`), no additional packages needed;
- a SQLite database created by weather-server (by default `/weather_fs/weather_data.db`).

## Installation

```bash
cd weather-station            # directory in the cloned repository
sudo make install
```

The command copies the program to `/usr/local/bin/weather-station/`, creates the unit
`/etc/systemd/system/weather-station.service`, enables autostart and (re)starts the service.
Running `sudo make install` again updates the installed version.

After installation the interface is available at `http://<server address>:200/`.

A different Python path: `sudo make install PYTHON=/path/to/python3`.

### Makefile targets

| Command | Action |
|---|---|
| `make check` | check the program's syntax without installing anything |
| `sudo make install` | install and start the service |
| `sudo make uninstall` | stop the service and remove the installed files (the database is not affected) |
| `make start / stop / restart / status` | service management |
| `make logs` | last 100 lines of the log |

## Configuration

All parameters are set through environment variables. In the installed service they are defined in
`/etc/systemd/system/weather-station.service` in the `Environment=` lines.

| Variable | Program default | In the service | Meaning |
|---|---|---|---|
| `WEATHER_DB` | `/weather_fs/weather_data.db` | `/weather_fs/weather_data.db` | path to the SQLite database |
| `WEATHER_HOST` | `0.0.0.0` | not set | address the server listens on |
| `WEATHER_PORT` | `200` | `200` | HTTP port |
| `WEATHER_PRESSURE_UNIT` | `auto` | `mmhg` | pressure units in the database: `mmhg`, `hpa`, `pa` or `auto` |

To change a setting, edit the unit and apply the changes:

```bash
sudo systemctl edit --full weather-station.service     # or edit the file manually
sudo systemctl daemon-reload
sudo systemctl restart weather-station
```

If you change `WEATHER_PORT`, the message at the end of `make install` and the link in the unit description will keep
the old port number. This does not affect operation.

**Pressure units.** The station sends pressure in mmHg, so the service specifies `mmhg`.
The `auto` mode determines the units from the latest value in the database (above 20000 — Pa, above 850 — hPa,
otherwise mmHg) and remembers the result for 10 minutes. The interface always shows pressure in mmHg.

## What the interface shows

The page address remembers the current section: the link can be shared or bookmarked.

The interface labels are in Russian; the English translation is given in parentheses on first mention.

### The "Погода сейчас" (Weather now) tab (`#now`)
- four cards with the latest values: outdoor temperature (DS18B20), pressure (BMP280),
  humidity (HTU21D) and indoor temperature (the average of the BMP280 and HTU21D temperatures);
- the time of the last measurement. If there has been no new data for more than 330 seconds (the station sends every 2 minutes),
  a warning appears that the data is stale;
- a short-term forecast (see below).

The page refreshes itself every 30 seconds.

### The "Статистика" (Statistics) tab (`#stats`)
Period selection: "С начала суток" (Since start of day), "1 час" (1 hour), "24 часа" (24 hours), "7 дней" (7 days), "31 день" (31 days) or "Ввести период" (Enter a period)
(start and end dates in DD.MM.YYYY format, with a calendar picker). For the period the page shows
the number of measurements, the actual data range, and the minimum, average and maximum of each of the four quantities.
The "Графики" (Charts) button builds charts for the same period. Charts can be opened full screen (click on the chart
or Enter) and closed with the cross or Esc. Hovering the cursor shows the value at that point; on a phone
this works in the expanded chart. Relative periods are refreshed every 2 minutes.

Example links:
- `http://сервер:200/#stats/7d` — statistics for 7 days (`сервер` = server);
- `http://сервер:200/#stats/24h/charts` — the same for 24 hours, immediately with charts;
- `http://сервер:200/#stats/custom/2026-11-01/2026-11-30/charts` — an arbitrary period.

### The "Архив" (Archive) button
Leads to port 201 of the same address. This is a link to a separate program, which is not part of this package.

### Theme
The light or dark theme is selected automatically from the system or browser settings.

## Charts and averaging

No more than 800 points are taken for a period, so that the chart opens quickly even with years of data:
- if the period is short (up to about 33 hours and no more than 1500 records), all measurements are shown;
- otherwise the data is averaged over intervals from the series 5, 10, 15, 20, 30 minutes, 1, 2, 3, 4, 6, 12 hours,
  a day (and multiples of a day for very long periods). For each interval the average, minimum and maximum are computed.
  The interval size is shown above the chart;
- where there is a gap in the data, the line breaks instead of connecting the points across the gap.

## Forecast

This is a hint based on the pressure trend, not a full weather forecast. It is built from the data of the last
3 hours: the linear pressure trend (change over 3 hours) and the current pressure level.

| Change over 3 h | Result |
|---|---|
| −2.5 mmHg and below | sharp deterioration of the weather, precipitation and stronger wind likely |
| from −2.5 to −1.0 | precipitation likely, and at a pressure of 765 and above — only increased cloudiness |
| from −1.0 to −0.3 | cloudiness will increase (at a pressure below 748, light precipitation is possible) |
| from −0.3 to +0.3 | no change: clear at a pressure of 762 and above, overcast at 748 and below, otherwise variable cloudiness |
| from +0.3 to +1.0 | gradual improvement |
| from +1.0 to +2.5 | improvement of the weather |
| more than +2.5 | rapid clearing, gusty wind and cooling possible |

The type of precipitation is chosen by the outdoor temperature: up to 0 °C — snow, from 0 to 2 °C — sleet
(with an ice warning), above that — rain. If the temperature changes by 2 °C or more over 3 hours,
a note about warming or cooling is added to the forecast.

The forecast is not built if there is data for less than 2 hours (or fewer than 8 points) or the last record is older than
15 minutes. The reason is shown instead.

## HTTP API

All responses are in JSON format (`Cache-Control: no-store`), gzip is supported. Time is Unix time in seconds.

| Request | Response |
|---|---|
| `GET /api/info` | `now` (server time), `min` and `max` (the first and last record in the database) |
| `GET /api/latest` | the last record: `ts`, `out`, `press`, `hum`, `in` |
| `GET /api/stats?from=T0&to=T1` | `count`, `first`, `last` and for each quantity `min`, `avg`, `max` |
| `GET /api/series?from=T0&to=T1` | series for the charts: `t`, for each quantity `avg` (and `min`, `max` when averaging), `bucket` (interval size, 0 — raw data) |
| `GET /api/forecast` | the forecast |
| `GET /healthz` | `ok` (for self-checking and monitoring) |

Quantity keys: `out` — outdoor temperature, `press` — pressure, `hum` — humidity, `in` — indoor temperature.
A value that is missing is returned as `null`. Errors: 400 for invalid parameters, 503 if the database is unavailable
or the server is busy (no more than 4 database connections are open at the same time).

## Database

The program reads the `"Sensors data"` table with the columns `Timestamp`, `DS18B20_temp`, `BMP280_press`,
`HTU21D_hum`, `BMP280_HTU21D_avg_temp`. This table is created and populated by weather-server. The database is opened
strictly read-only (`mode=ro`), SQLite keeps temporary data in memory, and the page is read from disk once
at startup. The program writes nothing to disk.

## Reliability and security

- **Automatic restart.** The service runs as `Type=notify` with a 60-second watchdog timer.
  Inside the program a separate thread requests `/healthz` from the server itself every few seconds and only
  on a successful response sends systemd the "alive" signal. If the server hangs, the signals stop and systemd
  restarts the service (`Restart=always`, 5-second pause).
- **Start after boot.** The service waits for the network and for `/weather_fs` to be mounted.
- **systemd restrictions.** Read-only file system (except `/weather_fs`), no access to
  `/home`, devices and kernel settings, memory limit 150 MB.
- **Headers.** The page is served with `Content-Security-Policy` (resources are loaded only from its own address,
  requests only to itself), `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`.
- **Log.** The request log is disabled so as not to write to the drive. Errors are written to the systemd journal
  no more than once every 10 minutes (or once a minute for request errors).
- **Access.** The interface requires no password and shows data to anyone who can connect to the port.
  Do not expose it directly to the Internet. For access from outside, use a VPN or a reverse proxy with authentication.
- **Privileges.** The unit has no `User=` set, so the service runs as root (port 200 is below 1024, which is privileged).
  If you want to run it as an ordinary user, change the port to 1024 or higher (for example, 8200) and add
  `User=weather_station` and `Group=weather_station` to the unit.

## Diagnostics

| Symptom | What to check |
|---|---|
| The page does not open | `make status` and `make logs`; whether port 200 is open in the firewall; `curl http://localhost:200/healthz` should return `ok` |
| «База данных недоступна» (Database unavailable) | `ls -l /weather_fs/weather_data.db`; whether weather-server is running and has created the database; whether `/weather_fs` is mounted |
| «Данные устарели» (Data is stale) | the station is off, there is no Wi-Fi, or weather-server is not receiving packets; see the weather-log journal and `journalctl -u weather-server` |
| No forecast | data for at least 2 hours and a fresh last record are needed |
| Pressure shown incorrectly (in hundreds or thousands) | set `WEATHER_PRESSURE_UNIT` explicitly: `mmhg`, `hpa` or `pa` |
| An old page is shown after an update | refresh it with Ctrl+F5; the tab icon may also be cached separately |
| Port 200 is in use | another program is listening on this port: `sudo ss -ltnp | grep ':200 '` |

## Manual run (for testing)

```bash
WEATHER_PORT=8200 WEATHER_DB=/path/to/weather_data.db python3 weather_station.py
```

To stop: Ctrl+C. Do not start the service under systemd at the same time.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
