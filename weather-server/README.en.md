[Русский](README.md) · **English**

# weather-server — weather station data receiver

The program receives measurement packets from the weather station (ESP32-S2) over TCP, validates them and writes
them to a SQLite database. The **weather-station** web interface reads data from the same database.

```
station (ESP32-S2) --TCP 8751--> weather-server --> SQLite (/weather_fs/weather_data.db) --> weather-station
                                       |
station service messages --TCP 8752--> weather-log (separate program)
```

The program is written in C, runs in a single thread on `poll()`, and is started by systemd as a service
with a watchdog timer and is restarted automatically.

## Contents

| File | Purpose |
|---|---|
| `weather-server.c` | source code |
| `weather-server.conf.example` | example configuration file (with a description of every parameter) |
| `weather-server.service.in` | systemd unit template |
| `Makefile` | build, install, uninstall and service management |

## Requirements

- Linux with systemd;
- to build: `gcc`, `make`, `libsqlite3-dev` (on Debian, Ubuntu and Linux Mint: `sudo apt install build-essential libsqlite3-dev`);
- a system user and group **`weather_station`**. The service runs as this user, and it must own the
  `/weather_fs` directory containing the database. The Makefile does not create this user.

Preparing the user and the directory (if they do not exist yet):

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin weather_station
sudo mkdir -p /weather_fs
sudo chown weather_station:weather_station /weather_fs
```

## Installation

```bash
cd weather-server            # directory in the cloned repository
make
sudo make install
```

`make install`:
1. copies the program to `/usr/local/bin/weather-server`;
2. creates the unit `/etc/systemd/system/weather-server.service`;
3. creates `/etc/weather-server.conf` from the example if the file does not exist yet. An existing file is not modified;
4. checks the configuration file, enables autostart and (re)starts the service.

Running `sudo make install` again updates the program and the unit without touching the configuration.

If another receiver program used to run on the server and is enabled at boot, disable it,
otherwise the two will compete for the port: `sudo systemctl disable --now <service name>`.

The port must be open in the firewall for the station's address (TCP 8751 by default).

### Makefile targets

| Command | Action |
|---|---|
| `make` | build `weather-server` |
| `sudo make install` | install and start the service |
| `sudo make uninstall` | stop the service, remove the program and the unit (the configuration file and the database are kept) |
| `make check` | check `/etc/weather-server.conf` |
| `make start / stop / restart / status` | service management |
| `make logs` | last 100 lines of the log |
| `make clean` | delete the built file |

## Configuration

Settings are stored in `/etc/weather-server.conf` in the format `parameter = value`. A comment starts
with `#` (at the beginning of a line or after a space). Changes take effect after a restart:

```bash
sudo systemctl restart weather-server
```

You can check the file without starting the service with `weather-server -T`. It prints the effective settings
and exits with code 1 if the file contains errors. During a normal start, erroneous lines do not prevent startup:
they are skipped with a warning in the log, and the parameter keeps its previous value.

### Parameters

| Parameter | Default | Description |
|---|---|---|
| `port` | 8751 | port on which the program waits for the station |
| `station_ip` | 192.168.3.200 | station IP; connections from other addresses are rejected, `any` accepts any |
| `idle_timeout` | 300 | if the station is silent for longer (seconds), the connection is closed; 0 — never close |
| `database` | /weather_fs/weather_data.db | SQLite database file (absolute path) |
| `wal` | no | WAL journal mode: readers (the web interface) do not block writing |
| `db_busy_timeout` | 5000 | how many milliseconds to wait if another process has locked the database (100…60000) |
| `write_queue` | 256 | how many packets to keep in memory while the database is unavailable (16…100000) |
| `write_retry` | 30 | how many seconds between retries of writing from the queue (1…3600) |
| `clock_tolerance` | 150 | permitted difference between the station and server clocks, seconds (see "Timestamps") |
| `unsynced_wait` | 360 | how many minutes to wait for the server clock to synchronize before accepting the station time without checking; 0 — do not wait |
| `min_date` | 2026-11-01 | time earlier than this date (UTC) is considered invalid |
| `time_queue` | 4320 | size of the queue of records waiting for clock synchronization (16…200000) |
| `outdoor_temp_min`, `outdoor_temp_max` | −70, 60 | permitted outdoor temperature (DS18B20), °C |
| `pressure_min`, `pressure_max` | 450, 850 | permitted pressure (BMP280), mmHg |
| `indoor_temp_min`, `indoor_temp_max` | −40, 85 | permitted indoor temperature (BMP280 and HTU21D), °C |
| `humidity_min`, `humidity_max` | −10, 110 | permitted humidity (HTU21D), %; values within the limits are clamped to 0…100 |
| `log_level` | normal | `quiet` — only warnings and errors; `normal` — also every received packet; `verbose` — also station connections and disconnections |
| `no_data_warning` | 600 | warn if there have been no packets for longer than this (seconds, 30…86400) |

Boolean values: `yes`, `true`, `on`, `1`, `да` or `no`, `false`, `off`, `0`, `нет` (`да` = yes, `нет` = no).

### Command-line options

They take precedence over the configuration file (useful for testing: `weather-server -p 9000 -d /tmp/test.db -v`).

| Option | Description |
|---|---|
| `-f FILE` | configuration file |
| `-T` | check the settings, print the effective ones and exit |
| `-d FILE` | database |
| `-p PORT` | port |
| `-c ADDRESS` | station IP (`any` — any) |
| `-t SEC` | station silence timeout |
| `-s SEC` | permitted clock difference |
| `-u MIN` | wait for server clock synchronization |
| `-w` | enable WAL |
| `-q` / `-v` | fewer or more messages |
| `-V` | version |
| `-h` | help |

## Station protocol

The station opens a TCP connection and sends 32-byte packets (little-endian) every 2 minutes.
There are no acknowledgements.

| Bytes | Type | Contents |
|---|---|---|
| 0…7 | int64 | timestamp (Unix time, end of the averaging window); 0 if the station has no time |
| 8…11 | float | DS18B20: outdoor temperature, °C |
| 12…15 | float | BMP280: pressure, mmHg |
| 16…19 | float | HTU21D: humidity, % |
| 20…23 | float | BMP280: temperature, °C |
| 24…27 | float | HTU21D: temperature, °C |
| 28…31 | uint32 | CRC32 over bytes 0…27 (like `crc32()` in zlib) |

If extra or lost bytes appear in the stream, the program looks for the next packet by CRC
and carries on. There is no need to restart the connection. A new station connection replaces the old one
(one that was dropped without being closed). A warning with the number of skipped bytes is written to the log in this case.

## What is written to the database

SQLite database, table `"Sensors data"` (the structure is compatible with the previous receiver program):

| Column | Contents |
|---|---|
| `ID` | automatic number |
| `Timestamp` | Unix time; unique: a packet with an already existing timestamp updates the row |
| `DS18B20_temp` | outdoor temperature |
| `BMP280_press` | pressure, mmHg |
| `HTU21D_hum` | humidity |
| `BMP280_temp` | BMP280 temperature |
| `HTU21D_temp` | HTU21D temperature |
| `BMP280_HTU21D_avg_temp` | indoor temperature: the average of the two sensors, or the remaining one if one fails |

Values are stored with a precision of 4 decimal places. There is no limit on the database size. If the previous
program's `delete_old_records` trigger (which erased records older than 31 days) is still present in the database, it is
removed on first start.

### Value validation

Each quantity is checked against the permitted limits from the settings. A value outside the limits (sensor error,
-127 °C, 85 °C after a DS18B20 reset, etc.) is written as `NULL` rather than as garbage in the statistics.
If the whole record fails validation, the packet is discarded with a warning in the log.

### Timestamps

The station gets its time over NTP from the server, so the program decides for itself what to trust.

- **The server clock is correct** (after `min_date` and synchronized over NTP). If the station time is plausible and
  differs from the server time by no more than `clock_tolerance` (150 s), the station time is written to the database. The tolerance must be
  greater than 120 seconds: the station sends data measured up to 2 minutes ago. If the time is invalid or the difference
  exceeds the tolerance, the server time is written (with a warning in the log).
- **The server clock is not synchronized** (for example, after power-on while there is no Internet). The station
  time cannot be verified. Packets wait in the `time_queue` queue. When the server clock synchronizes, the real
  time of each record is computed from the system uptime and the records are written to the database.
- **No synchronization for a long time.** After `unsynced_wait` minutes (360 by default) the station time, if it is
  plausible, is accepted as is, so that data does not accumulate indefinitely. If the server has no NTP at all,
  writing begins after the same period (immediately after a program restart).

The `time_queue` queue is kept in memory and is lost when the program restarts.

### If the database is unavailable

If the database is locked, not mounted or out of space, packets accumulate in memory (`write_queue`, about
8 hours at 256 packets) and are written as soon as possible: a retry every `write_retry` seconds and on new
packets no more than once per second. When the queue overflows, the oldest records are lost. The in-memory queue is also lost when
the program or the server restarts.

The database is opened for each write and closed immediately afterwards, so the program holds no locks and
recovers from file system failures. It does not create directories: if `/weather_fs` is not mounted,
the data will not end up on the system drive.

## Log and diagnostics

```bash
journalctl -u weather-server -f          # watch in real time
systemctl status weather-server          # state and statistics
```

In the systemd status the program shows counters: packets received, written, discarded, in the write queue,
and the number of records waiting for time synchronization.

Typical messages (the program's log is in Russian; English glosses in parentheses):

| Message | Cause |
|---|---|
| `пакет …: улица … °C, давление …` (packet …: outdoor … °C, pressure …) | a received packet (`normal` level) |
| `отклонено соединение с неразрешённого адреса …` (connection from a disallowed address … rejected) | an IP other than the one given in `station_ip` connected |
| `… байт не распознано как пакет (ошибка CRC или обрыв передачи)` (… bytes not recognized as a packet (CRC error or transmission break)) | corrupted data, the program looks for the next packet |
| `значения вне допустимых пределов (записаны как NULL): …` (values outside permitted limits (written as NULL): …) | a sensor returned an invalid value |
| `часы станции и сервера расходятся на … с` (station and server clocks differ by … s) | the difference exceeds `clock_tolerance`, the server time was written |
| `нет данных от станции уже … мин` (no data from the station for … min) | the station has been silent longer than `no_data_warning` |

| Symptom | What to check |
|---|---|
| No data from the station | `systemctl status weather-server`; whether the port is open in the firewall; `station_ip` matches the station's address; the port in the station firmware and in `port` are the same; the weather-log journal |
| «не удалось занять порт … (порт занят …)» (could not bind the port … (port in use …)) at startup | the port is in use by another program, for example an old version of the receiver: `sudo ss -ltnp \| grep 8751` |
| Cannot write to the database | whether `/weather_fs` exists and is owned by `weather_station`; whether it is mounted; free space; if the database is outside `/weather_fs`, its directory must be added to `ReadWritePaths=` in the unit and `sudo systemctl daemon-reload` run |
| No records in the database after power-on | until the server clock is synchronized, records wait in the queue (up to `unsynced_wait` minutes); check NTP: `timedatectl` |

## Reliability and security

- **Watchdog timer.** The service runs as `Type=notify` with `WatchdogSec=60`. The "alive" signal is sent
  from the main loop. If the loop hangs, the signals stop and systemd restarts the program (`Restart=always`,
  5-second pause, attempts never stop).
- **Start after boot.** The service waits for `/weather_fs` to be mounted.
- **systemd restrictions.** Runs as the `weather_station` user, read-only file system
  (except `/weather_fs`), memory limit 64 MB and 8 tasks, no access to `/home`, devices and kernel settings,
  `NoNewPrivileges`.
- **Access.** Only connections from the `station_ip` address are accepted, and the packet length and CRC are checked. There is no password
  in the protocol, so the port should not be opened beyond the local network.
- **Data.** The database contains only measurements. To make a copy of the database, stop the service or use
  `sqlite3 /weather_fs/weather_data.db ".backup path"`.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
