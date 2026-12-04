[Русский](README.md) · **English**

# Weather Archive

A lightweight website for viewing the archived data of the weather station. The user picks a date, and the site shows the text daily report and up to four charts.

- Language: Python 3, standard library only (no `pip install`).
- Target system: Armbian (Ubuntu Noble), run as a systemd service with a watchdog.
- Address: http://192.168.3.100:201

## Project contents

| File | Purpose |
|---|---|
| `server.py` | The whole site: web server, page, icon, watchdog |
| `weather-archive.service` | systemd unit file |
| `Makefile` | Installation, removal and service management |
| `README.md` | This documentation |

## Quick installation

Put all the files in one folder on the server and run:

```bash
sudo make install
```

The command checks the syntax, copies the script to `/usr/local/bin/weather-archive.py`, installs the unit file to `/etc/systemd/system/`, enables autostart and starts the service.

Python 3 (`/usr/bin/python3`) and systemd are required.

### Makefile commands

| Command | Action |
|---|---|
| `sudo make install` | install or update, and restart the service |
| `sudo make uninstall` | stop and remove the service and the script |
| `make start` / `stop` / `restart` | manage the service (via sudo) |
| `make status` | service status |
| `make logs` | live log |
| `make check` | syntax check of `server.py` |

Overridable parameters: `BIN_DIR` (default `/usr/local/bin`), `UNIT_DIR`, `PYTHON`. Example: `sudo make install PYTHON=/usr/bin/python3.12`.

Running `sudo make install` again updates the code and restarts the service.

## Archive data

The site only reads the files and never writes to them.

| What | Path |
|---|---|
| Text report | `/weather_station_archive/<date>.txt` |
| Temperature (DS18B20) | `/weather_station_plot_archive/<date>/temperature_ds18b20.png` |
| Pressure (BMP280) | `/weather_station_plot_archive/<date>/pressure_bmp280.png` |
| Humidity (HTU21D) | `/weather_station_plot_archive/<date>/humidity_htu21d.png` |
| Temperature (BMP280 and HTU21D) | `/weather_station_plot_archive/<date>/temperature_bmp280_htu21d.png` |

`<date>` has the format `YYYY-MM-DD`, for example `2025-11-21`.

The text file is shown as is, in a monospaced font, so the report's alignment is preserved. Encoding: UTF-8 (with or without BOM); on error Windows-1251 is tried. At most 1 MB is read.

## Interface

The interface text is in Russian; English glosses are given in parentheses.

- The heading "Архив погоды" ("Weather archive") and the hint "Выберите дату для получения архивных данных" ("Choose a date to get the archived data").
- The buttons "Вчера" ("Yesterday") and "Позавчера" ("The day before yesterday") show the data for the corresponding days. Dates are computed by the browser's clock.
- The button "Ввести дату" ("Enter a date") opens a calendar for choosing a date. The display format depends on the browser language (DD.MM.YYYY in the Russian locale). Future dates cannot be selected.
- Clicking a chart expands it to full screen. Close it with a click or the Esc key.
- The browser tab gets an SVG icon (an archive box with a sun and a cloud).

### Messages when data is missing

| Situation | What is shown |
|---|---|
| Neither text nor charts | "В архиве нет данных за указанный день" ("There is no data in the archive for the specified day") |
| There is text, no charts at all | the text and "В архиве нет графиков за указанный день" ("There are no charts in the archive for the specified day") |
| There are charts, no text (or the file is empty) | the charts and "В архиве нет текстовой статистики за указанный день" ("There are no text statistics in the archive for the specified day") |
| Not all the charts exist | only the existing ones are shown |
| The server is unavailable | "Не удалось получить данные с сервера" ("Failed to get data from the server") |

## Configuration

Through environment variables. The default values match the task.

| Variable | Default | Description |
|---|---|---|
| `WS_PORT` | `201` | port |
| `WS_HOST` | `0.0.0.0` | bind address |
| `WS_TEXT_DIR` | `/weather_station_archive` | directory with the txt files |
| `WS_PLOT_DIR` | `/weather_station_plot_archive` | directory with the charts |

For the service, the variables are set in the unit file with lines like `Environment=WS_PORT=8080` (then `sudo systemctl daemon-reload` and a restart). But `make install` overwrites the unit file from the project, so make permanent changes in `weather-archive.service` in the project folder.

### Local run for testing

```bash
WS_PORT=8080 WS_TEXT_DIR=./txt WS_PLOT_DIR=./plots python3 server.py
```

A port below 1024 cannot be opened without root rights, so use a high port for testing.

## HTTP addresses

| Address | Response |
|---|---|
| `/` | the site page |
| `/api/data?date=YYYY-MM-DD` | JSON: `{"date", "text" (a string or null), "plots": [{"title", "url"}]}` |
| `/plots/<date>/<name>.png` | the chart file (only the four names from the table above are allowed) |
| `/favicon.svg`, `/favicon.ico` | the tab icon |
| `/health` | `ok`, for health checks and the watchdog |

The date in requests is checked strictly for format and for existence in the calendar, and the chart names are taken from a fixed list. Therefore no unrelated files can be read through the address. Everything else gets a 404.

## Watchdog and restart

The service runs as `Type=notify` with `WatchdogSec=30`.

1. Every 15 seconds the server makes a request to its own `/health` (5-second timeout).
2. If the answer `ok` arrives, it sends systemd the signal `WATCHDOG=1`.
3. If there is no signal for 30 seconds (the server has hung), systemd kills the process.
4. After 3 seconds (`RestartSec=3`) the service is started again. `Restart=always` also takes effect on an ordinary crash.

In total, a hung site is restarted in about 30-45 seconds.

The watchdog does not catch the situation where the server itself responds but a particular data directory is unavailable (for example, a network disk has hung): only the requests for files will hang. Connections that send nothing are closed after 15 seconds.

### Checking the watchdog manually

```bash
sudo systemctl kill -s SIGSTOP weather-archive   # freeze the process
make status                                       # after ~30 s there will be a restart
make logs
```

## Security and limitations

- The service runs as `nobody` and is given only the right to bind a port below 1024 (`CAP_NET_BIND_SERVICE`). `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp` are enabled.
- Memory limit `MemoryMax=100M`. If it is exceeded, systemd terminates the process and restarts the service.
- There is no authorization or HTTPS. The site is intended for a home network. Access from the internet needs a reverse proxy with TLS and a password.
- No access log is kept (to save resources); errors go to the systemd journal.

## Troubleshooting

| Symptom | What to check |
|---|---|
| "No data" for all dates | the user `nobody` has read permission on the archive directories; the file names match the template exactly; the paths match `WS_TEXT_DIR`/`WS_PLOT_DIR` |
| The service does not start | `make status` and `make logs`; whether port 201 is taken by another program (`sudo ss -ltnp \| grep :201`) |
| The service restarts every 30 s | look for errors in the log; check whether `curl http://127.0.0.1:201/health` responds |
| Old tab icon | refresh the page with Ctrl+F5 or open the site in a new tab |
| Makefile: "missing separator" | the editor replaced tabs with spaces; Makefile commands need tabs |

If permissions get in the way, replace `User=nobody` in the unit file with a user that has access to the archive (or with `root`) and run `sudo make install`.

## `server.py` code structure

- Constants and settings from the environment, the list of charts.
- `valid_date`, `read_text`, `find_plots`: date validation and data lookup.
- `PAGE`: the page's HTML, CSS and JavaScript in one block; `FAVICON_SVG`: the icon.
- `Handler` and `Server`: request handling on `ThreadingHTTPServer`.
- `sd_notify`, `self_check`, `watchdog_loop`: integration with the systemd watchdog.
- `main`: starts the server and the watchdog in separate threads.

To change the interface, edit the `PAGE` block. To add a chart, add it to the `PLOTS` list at the start of the file (the file and the label).

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
