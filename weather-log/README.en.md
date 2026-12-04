[Русский](README.md) · **English**

# weather-log — weather station service message receiver

A small program that receives the station's service messages over TCP (startup, Wi-Fi connection,
time synchronization result, sensor faults, invalid data, restarts, hourly summary)
and writes them to a text file. Measurements do not end up here: they are received by **weather-server**.

```
station (ESP32-S2) --TCP 8751, data---------> weather-server --> SQLite
                   --TCP 8752, messages-----> weather-log    --> /weather_fs/weather-station.log
```

The program sends nothing back to the station: the protocol has no delivery acknowledgements and the station does not wait for them.
Messages the station sent while there was no Wi-Fi are accumulated in a queue (24 entries) and sent later.

## Contents

| File | Purpose |
|---|---|
| `weather-log.c` | source code (C, no external libraries) |
| `weather-log.conf.example` | example configuration file with parameter descriptions |
| `weather-log.service.in` | systemd unit template |
| `Makefile` | build, install, uninstall and service management |

## Requirements

- Linux with systemd;
- to build: `gcc` and `make` (on Debian, Ubuntu and Linux Mint: `sudo apt install build-essential`);
- a system user and group **`weather_station`** and the `/weather_fs` directory owned by this user
  (the same as for weather-server). The Makefile does not create the user.

If they do not exist yet:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin weather_station
sudo mkdir -p /weather_fs
sudo chown weather_station:weather_station /weather_fs
```

## Installation

```bash
cd weather-log               # directory in the cloned repository
make
sudo make install
```

`make install`:
1. copies the program to `/usr/local/bin/weather-log`;
2. creates `/etc/weather-log.conf` from the example if the file does not exist yet (an existing one is not modified);
3. creates the unit `/etc/systemd/system/weather-log.service`, enables autostart and (re)starts the service.

Running `sudo make install` again updates the program and the unit without touching the configuration file.

If a firewall is enabled on the server, open TCP port 8752 for the station's address (for example, 192.168.3.200).

### Makefile targets

| Command | Action |
|---|---|
| `make` | build `weather-log` |
| `sudo make install` | install and start the service |
| `sudo make uninstall` | stop the service, remove the program and the unit (the configuration file and the log are kept) |
| `make start / stop / restart / status` | service management |
| `make logs` | last 100 lines of the program's own log |
| `make clean` | delete the built file |

## Configuration

Settings are stored in `/etc/weather-log.conf` in the format `parameter = value`. A comment starts with `#`
(at the beginning of a line or after a space). Changes take effect after a restart:

```bash
sudo systemctl restart weather-log
```

| Parameter | Default | Permitted values | Description |
|---|---|---|---|
| `port` | 8752 | 1…65535 | port on which the program waits for the station |
| `station_ip` | 192.168.3.200 | IPv4 address or `any` | station IP; connections from other addresses are rejected |
| `log_file` | /weather_fs/weather-station.log | absolute path | log file |
| `max_size_kb` | 1024 | 16…1048576 | maximum file size, KB |
| `idle_timeout` | 30 | 1…86400 | a connection with no data is closed after this many seconds |

You can check the file without starting the service with `weather-log -T`: it shows the effective settings.
The program skips erroneous lines with a warning in the log (`journalctl -u weather-log`) and keeps the previous
value for the parameter, so a single typo does not prevent startup. If there is no configuration file, the
default values are used.

Command-line options:

| Option | Description |
|---|---|
| `-c file` | a different configuration file |
| `-T` | show the effective settings and exit |
| `-h` | help |

**Log outside `/weather_fs`.** The service can write only to `/weather_fs` (`ProtectSystem=strict`). If you set
`log_file` in another directory, add that directory to `ReadWritePaths=` in `/etc/systemd/system/weather-log.service`
and run `sudo systemctl daemon-reload`.

### How to change the port

The port must be changed both in the program and in the station firmware (`WS_LOG_PORT` in `menuconfig`). The values must match.
The measurement data port (8751) belongs to weather-server and is not configured here.

## What is written to the file

One line per message (the message text is in Russian):

```
2026-11-14 00:14:59 I status   работает 1 ч, Wi-Fi -77 дБм, пакетов отправлено 30, потеряно 0, соединений 1, свободно 115860 байт (мин. 87828)  [станция: 2026-11-14 00:14:59, работает 01:00:00]
```

Gloss of the Russian text: "running 1 h, Wi-Fi -77 dBm, packets sent 30, lost 0, connections 1, free 115860 bytes (min. 87828)  [station: 2026-11-14 00:14:59, uptime 01:00:00]".

Line structure:

| Part | Meaning |
|---|---|
| `2026-11-14 00:14:59` | time the message was received, by the server clock |
| `I` | level: `E` — error, `W` — warning, `I` — information, `?` — line not in the expected format |
| `status` | subsystem tag: `main`, `wifi`, `ntp`, `tcp`, `data`, `bmp280`, `htu21d`, `ds18b20`, `status`, `server`, etc. |
| text | the message itself |
| `[станция: …, работает …]` (`[station: …, uptime …]`) | the station time at the moment of the event (`времени нет` (no time) if the station did not have a clock yet) and its uptime since the last start (HH:MM:SS) |

Messages accumulated by the station without Wi-Fi arrive in a batch after connectivity is restored, so they all have the same
receive time. Rely on the station time in the brackets. Lines from the program's own service (startup, shutdown, drops
due to the rate limit) have the tag `server` and `времени нет` (no time) in the brackets.

### Station message format

A UTF-8 line, fields separated by tabs, ending with `\n`:

```
<unix_time> <uptime_s> <level E|W|I> <tag> <text>
```

- `unix_time` — the station time at the moment of the event (0 — no time yet);
- `uptime_s` — seconds since the station started;
- the tag is reduced to the characters `A–Z`, `a–z`, `0–9`, `_`, `-` (others are replaced with `_`);
- the text may contain tabs, which are preserved.

If a line does not fit the format, it is still written: with level `?` and tag `-`, the fields joined with spaces.
Control characters (including ESC) are replaced with `?` so that the file or terminal cannot be corrupted.
A tail without `\n` when the station closes the connection is also written. A line that is too long (more than 1023 bytes)
is written using its first bytes, and the remainder is dropped.

## File size and rotation

When a write would exceed `max_size_kb`, the file is renamed to `<file>.1` (the previous `.1` copy is deleted),
and writing continues in a new file. There are never more than twice `max_size_kb` on disk (2 MB by default).
A message line takes roughly 150–250 bytes, so about 5 thousand messages fit in 1 MB. With calm operation of the
station (an hourly summary plus occasional events) this lasts about half a year.

If you need the full history, periodically copy `.log.1` to an archive before it is overwritten, or increase
`max_size_kb`.

## Protection and reliability

- **Only your own station.** Connections from addresses other than `station_ip` are closed, and a warning is written to the program's log
  (no more than once a minute). The protocol has no password, so port 8752 should not be opened beyond the local network.
- **Rate limit.** On average 20 messages per second, with a burst of up to 200. Excess messages are dropped, and a single line
  `W server пропущено сообщений из-за лимита частоты: N` (messages dropped due to the rate limit: N) is written to the file. This protects the disk if the station goes into a loop.
- **No more than 8 simultaneous connections.** When there are no free slots, the oldest one is replaced. A connection silent for longer than
  `idle_timeout` is closed; an incomplete line that did not reach its end is not written in that case.
- **Single thread.** The program runs on `poll()`, with no threads or locks.
- **The file is opened for each write** and closed immediately: a file system failure does not require a restart, and writing
  resumes by itself after recovery. The program does not create directories. If `/weather_fs` is not mounted,
  messages will not end up on the system disk. A write error is logged in the program's log no more than once a minute (with the number
  of lost messages).
- **systemd watchdog.** The service is `Type=notify`, `WatchdogSec=60`: the "alive" signal is sent from the main loop,
  and if it hangs systemd restarts the program (`Restart=always`, 5-second pause, attempts never stop).
- **systemd restrictions.** Runs as the `weather_station` user, read-only file system (except `/weather_fs`),
  memory limit 32 MB and 4 tasks, no access to `/home`, devices and kernel settings, `NoNewPrivileges`.
- **Start after boot.** The service waits for `/weather_fs` to be mounted.

## Viewing

```bash
tail -f /weather_fs/weather-station.log            # station messages in real time
grep -E ' (E|W) ' /weather_fs/weather-station.log   # errors and warnings only
journalctl -u weather-log -f                        # the program's own messages
systemctl status weather-log                        # service state
```

### Common station messages

The messages are in Russian; the meaning is given in the right-hand column.

| Message | Meaning |
|---|---|
| `запуск v3.0: включение питания` (startup v3.0: power on) | the station turned on after a power loss |
| `запуск v3.0: …` (startup v3.0: …) with a different reason | a restart caused by the watchdog timer, a panic, a power brownout, or the station's own restart with the reason given |
| `подключено к Wi-Fi: адрес …, сигнал … дБм, канал …, попыток подключения …` (connected to Wi-Fi: address …, signal … dBm, channel …, connection attempts …) | Wi-Fi is connected |
| `Wi-Fi потерян (причина …)` (Wi-Fi lost (reason …)) / `Wi-Fi восстановлен: … связи не было … с` (Wi-Fi restored: … no connectivity for … s) | a connectivity break (the second message arrives later, from the queue) |
| `время получено по NTP: …` (time obtained via NTP: …) | the station synchronized its clock |
| `времени нет: пакеты уходят с нулевой меткой …` (no time: packets are sent with a zero timestamp …) | no NTP, the server sets the time |
| `DS18B20 не отвечает на GPIO4 …` (DS18B20 not responding on GPIO4 …) | no sensor power, no pull-up, or a broken wire |
| `в окне усреднения нет годных значений: …` (no valid values in the averaging window: …) | one or more sensors gave no values for the whole period |
| `соединение с сервером данных … установлено (№N)` (connection to the data server … established (#N)) | the station connected to weather-server |
| `status работает N ч, Wi-Fi …, пакетов отправлено …` (status running N h, Wi-Fi …, packets sent …) | hourly summary; 30 packets should be added every hour |

## Diagnostics

| Symptom | What to check |
|---|---|
| The log file is not created | `systemctl status weather-log`; whether `/weather_fs` exists and is owned by the `weather_station` user; whether it is mounted; free space; messages from `journalctl -u weather-log` |
| Messages do not arrive | the port in the program and in the station firmware (`WS_LOG_PORT`) is the same; `station_ip` matches the station's address; whether the port is open in the firewall (`sudo ss -ltnp \| grep 8752`); whether sending is enabled (`WS_LOG_ENABLE`) |
| «не удалось открыть порт … Address already in use» (could not open port … Address already in use) | the port is in use by another program |
| «соединение с чужого адреса … отклонено» (connection from a foreign address … rejected) | the station received a different IP via DHCP or `station_ip` is wrong; pin the station's address in the router |
| «запись … не удалась: Permission denied / Read-only file system» (write … failed: Permission denied / Read-only file system) | permissions on the directory or file; for another directory, add it to `ReadWritePaths=` in the unit |
| «файл настроек … не прочитан» (configuration file … not read) | `/etc/weather-log.conf` is missing (defaults will be used) or there is no read permission |
| No messages after Wi-Fi is switched off in the house | this is normal: while there is no Wi-Fi the station accumulates at most 24 messages, the rest are lost (a separate message reports this) |

## Uninstallation

```bash
sudo make uninstall
```

Stops the service, removes the program and the unit. The `/etc/weather-log.conf` file and the message log are kept; delete them
manually if they are not needed.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
