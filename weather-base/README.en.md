[Русский](README.md) · **English**

# weather-base

The server side for the weather station's mobile app. It serves the database `/weather_fs/weather_data.db` to the app
over the local network: either only the new records or (when necessary) only the
changed blocks. It runs on port **8753**, is written in C, and depends only on `libsqlite3`.
The protocol is described in [PROTOCOL.en.md](PROTOCOL.en.md).

## Installation (on the server, Orange Pi / Armbian)

```bash
sudo apt install build-essential libsqlite3-dev     # once
cd weather-base       # directory in the cloned repository
make                  # build
make test             # optional: tests (python3 required)
sudo make install     # /usr/local/bin/weather-base + systemd service, autostart, start
```

Check: `curl http://192.168.3.100:8753/v1/info`.
Management: `make status | logs | restart | stop`, removal: `sudo make uninstall`.

## Configuration

Environment variables in `/etc/systemd/system/weather-base.service` (after editing:
`systemctl daemon-reload && systemctl restart weather-base`) or command-line options:

| Variable | Option | Default |
|---|---|---|
| `WEATHER_DB` | `-d` | `/weather_fs/weather_data.db` |
| `WEATHER_BASE_PORT` | `-p` | `8753` |
| `WEATHER_BASE_BIND` | `-b` | `0.0.0.0` |
| `WEATHER_PRESSURE_UNIT` | `-u` | `mmhg` (reported to the app in `/v1/info`) |
| `WEATHER_BASE_RESCAN` | `-r` | `3600` (period of the full database re-check, s) |

## Design considerations

* **Flash wear.** Nothing is written: the database is opened with `mode=ro`, SQLite temporary tables are in memory,
  the program creates no temporary files (`/tmp/weather-base`) and writes to the log only
  the start and rare errors (no more than once a minute). In the unit file the whole filesystem except `/weather_fs`
  (where only the service `-shm` file of WAL mode is needed) is mounted read-only.
* **Watchdog.** `Type=notify`, `WatchdogSec=30`: the `WATCHDOG=1` signal is sent by the worker loop itself
  (and by long database operations), so a hang of the program or of access to the storage leads to a
  restart. `Restart=always`.
* **Does not interfere with the station.** Read transactions are short, and the data is copied to memory before being sent to the client.
* **Resources.** A single thread, `poll()`, ~11 MB of memory; a full scan of 400 thousand records (≈37 MB) takes 0.2 s
  on x86 (on an Orange Pi Zero 2 expect about a second), and an ordinary request for new records takes milliseconds.
* **Robustness.** Up to 32 connections, timeouts for "silent" clients, a limit on the request size.
  If the database is missing or busy — the reply is `503`, and the service stays alive.

## Security

There is no authentication: the port is open to everyone on the local network, and the data is read-only. To narrow
access, set `WEATHER_BASE_BIND=192.168.3.100` or restrict the port with a firewall. Do not forward the port
to the outside.

## Files

* `weather_base.c` — the program, `Makefile`, `weather-base.service.in` — the unit file template
* `PROTOCOL.en.md` — the protocol and the client algorithm
* `tests/` — tests (they run the real binary on temporary copies of the database) and a reference client in Python

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
