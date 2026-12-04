[Русский](DOCUMENTATION.md) · **English**

# weather-bot: documentation

Version 1.0.0. A Telegram bot for a home weather station, resilient to Telegram blocking.

Contents

1. [Purpose](#1-purpose)
2. [Requirements](#2-requirements)
3. [Project contents](#3-project-contents)
4. [Installation, updating, removal](#4-installation-updating-removal)
5. [Configuration: /etc/weather-bot.conf](#5-configuration-etcweather-botconf)
6. [Whitelist](#6-whitelist)
7. [Using the bot](#7-using-the-bot)
8. [Interaction with weather-reporter and weather-plot](#8-interaction-with-weather-reporter-and-weather-plot)
9. [Data sources](#9-data-sources)
10. [Program design](#10-program-design)
11. [Resilience to blocking](#11-resilience-to-blocking)
12. [systemd and watchdog](#12-systemd-and-watchdog)
13. [Logging and diagnostics](#13-logging-and-diagnostics)
14. [Security](#14-security)
15. [Resources and storage wear](#15-resources-and-storage-wear)
16. [Tests and development](#16-tests-and-development)
17. [Known limitations](#17-known-limitations)

---

## 1. Purpose

The bot answers requests from weather station users:

* **«Погода сейчас»** ("Weather now"): the latest sensor values with the measurement time;
* **«Статистика»** ("Statistics"): a `weather-reporter` report for the selected period and `weather-plot` charts as PNG documents;
* **«Архив»** ("Archive"): a ready-made daily report and charts for any day.

Principles:

* the bot **does not calculate statistics itself**: it calls `/usr/local/bin/weather-reporter` and `/usr/local/bin/weather-plot`;
* it works **only with users on the whitelist** and silently ignores everyone else;
* the interface is built on **button keyboards** at the bottom of the screen;
* if Telegram is not reachable directly, the bot **finds working proxies by itself** and returns to direct access when it works again;
* it writes nothing to the system flash drive: temporary files go only to `/tmp/weather-bot`, and the log goes only to journald.

The station (ESP32-S2) sends averaged values to the server about once every 2 minutes, and the server writes them to SQLite. The bot only reads this database.

## 2. Requirements

| Item | Details |
|---|---|
| OS | Armbian / Ubuntu 24.04 (Noble) or another Linux with systemd |
| Python | 3.10 or newer (3.12 in Noble) |
| Packages | `python3-aiohttp`, `python3-aiohttp-socks` (`sudo make deps`) |
| Programs | `/usr/local/bin/weather-reporter`, `/usr/local/bin/weather-plot` |
| Data | database `/weather_fs/weather_data.db`, archives `/weather_station_archive`, `/weather_station_plot_archive` |
| Network | internet access from the server; Telegram may be blocked |
| Telegram | a bot token from @BotFather and numeric user IDs |

If `python3-aiohttp-socks` is not available in apt, install it with pip: `pip install --break-system-packages aiohttp aiohttp-socks`.

## 3. Project contents

| File | Purpose |
|---|---|
| `weather_bot.py` | the whole program (installed as `/usr/local/bin/weather-bot`) |
| `Makefile` | build, tests, installation, removal |
| `weather-bot.conf.example` | sample `/etc/weather-bot.conf` |
| `telegram-whitelist.conf.example` | sample `/etc/telegram-whitelist.conf` |
| `weather-bot.service.in` | systemd unit template |
| `tests/test_weather_bot.py` | tests (78 of them, only Python 3 is needed) |
| `README.md` | short guide |
| `DOCUMENTATION.md` | this document |

Where things are located on the server after installation:

| Path | What it is |
|---|---|
| `/usr/local/bin/weather-bot` | the program |
| `/etc/weather-bot.conf` | settings, permissions 600 (the file holds the token) |
| `/etc/telegram-whitelist.conf` | whitelist |
| `/etc/systemd/system/weather-bot.service` | unit (after `make install-service`) |
| `/tmp/weather-bot/` | temporary files and the proxy cache |

## 4. Installation, updating, removal

```
sudo make deps              # apt: python3-aiohttp python3-aiohttp-socks
make test                   # optional
sudo make install           # program + configs, if they do not exist yet
sudo nano /etc/weather-bot.conf            # token = ...
sudo nano /etc/telegram-whitelist.conf     # numeric Telegram IDs
weather-bot --check-config                 # check paths, programs, database, whitelist
sudo make install-service                  # systemd unit, does not enable it
sudo systemctl enable --now weather-bot
```

Makefile targets:

| Target | Action |
|---|---|
| `help` | list of targets |
| `deps` | `apt-get install -y python3-aiohttp python3-aiohttp-socks` |
| `check` | syntax check of `weather_bot.py` |
| `test` | `check` and run the tests |
| `install` | copies the program to `$(INSTALL_DIR)` (`/usr/local/bin` by default), creates `/etc/weather-bot.conf` (permissions 600) and `/etc/telegram-whitelist.conf` (permissions 644) **if they do not exist yet** |
| `install-service` | installs the `weather-bot.service` unit and runs `systemctl daemon-reload`; it does not enable the unit |
| `uninstall` | removes the program and the unit; the configs are left in place |
| `clean` | removes `__pycache__` |

Variables: `INSTALL_DIR`, `CONF_FILE`, `WHITELIST`, `UNIT_DIR`, `DESTDIR`.
`DESTDIR` is handy for a trial installation into a separate directory: `make install install-service DESTDIR=/tmp/root`.

**Updating:** unpack the new archive and run
`sudo make install install-service && sudo systemctl restart weather-bot`.
The configs are not overwritten, the unit is updated.

`weather-bot --check-config` shows whether the programs, the database and the archives were found, how many users are on the whitelist, and whether the dependencies are installed. It does not check the connection to Telegram.

Command-line options: `-c, --config FILE` (a different settings file), `--check-config`, `--version`.
Exit codes: 0 — success, 1 — error (missing dependencies, token rejected, `--check-config` found a problem), 2 — error in the settings.

## 5. Configuration: /etc/weather-bot.conf

An INI file. Comments are written on separate lines starting with `#`. Only the token is required. The file holds the token, so its permissions must be 600 (if they are wider, the bot writes a warning).

### [telegram]

| Parameter | Default | Description |
|---|---|---|
| `token` | none | token from @BotFather, format `123456789:AAE...` |

### [paths]

| Parameter | Default |
|---|---|
| `db` | `/weather_fs/weather_data.db` |
| `reporter` | `/usr/local/bin/weather-reporter` |
| `plotter` | `/usr/local/bin/weather-plot` |
| `text_archive` | `/weather_station_archive` |
| `plot_archive` | `/weather_station_plot_archive` |
| `whitelist` | `/etc/telegram-whitelist.conf` |
| `tmp_dir` | `/tmp/weather-bot` |

`tmp_dir` must be a dedicated absolute directory (`/tmp` itself is not allowed).

### [general]

| Parameter | Default | Description |
|---|---|---|
| `tool_timeout` | 60 | timeout of a single `weather-reporter` / `weather-plot` run, in seconds (minimum 5) |
| `detailed_report` | no | `yes` — detailed report (`weather-reporter -D`), `no` — simple, as in the archive |
| `stale_minutes` | 10 | after how many minutes without records «Погода сейчас» ("Weather now") warns that the station may have gone offline |
| `max_update_age` | 600 | messages older than N seconds (accumulated while the bot was unavailable) are skipped; 0 — do not skip |
| `log_level` | INFO | DEBUG, INFO, WARNING or ERROR |

### [proxy]

| Parameter | Default | Description |
|---|---|---|
| `free_proxies` | yes | look for free proxies in public lists |
| `static_proxies` | empty | your own proxies, separated by spaces or commas: `socks5://host:port`, `socks5://user:pass@host:port`, `socks4://…`, `http://…` |
| `extra_sources` | empty | additional lists of free proxies, one per line in the form "scheme https://address" |
| `pool_target` | 10 | how many working proxies to keep in the pool |
| `pool_min` | 3 | at what number of working proxies the pool is replenished in the background |
| `check_concurrency` | 40 | simultaneous proxy checks |
| `max_candidates` | 800 | maximum number of candidates per pass |
| `check_timeout` | 8 | timeout for checking a single proxy, in seconds (minimum 2) |
| `ban_seconds` | 900 | for how many seconds a failed free proxy is excluded (minimum 10) |
| `direct_probe_interval` | 300 | how often to check whether direct access has returned, in seconds (minimum 30) |

An example for working only through your own proxy:

```
[proxy]
free_proxies = no
static_proxies = socks5://203.0.113.10:1080
```

## 6. Whitelist

The file `/etc/telegram-whitelist.conf`: one **numeric Telegram ID** per line; after the ID you can write a comment after `#`.

```
# Example
123456789   # Dmitriy
987654321   # Maria
```

* The file is **reloaded automatically** when it changes; there is no need to restart the bot.
* A user who is not on the list gets **silence**: the bot does not reply. Their ID is written to the log once: `journalctl -u weather-bot | grep "вне белого списка"` ("outside the whitelist").
* If the file is missing, unreadable or empty, the bot does not respond to anyone.
* Lines that are not in the numeric ID format are skipped with a warning in the log.
* The bot replies only in private chats. Messages from groups are ignored even from users on the list.
* You can find out your own ID from the @userinfobot bot.

## 7. Using the bot

### Menu structure

```
/start ─► main menu: [Погода сейчас] [Статистика] [Архив]
                     ([Weather now] [Statistics] [Archive])

Погода сейчас (Weather now) ─► sensor values with the measurement time ─► main menu

Статистика (Statistics) ─► [Последний 1 час] [Последние 24 часа]
                           ([Last 1 hour] [Last 24 hours])
                           [С начала текущих суток] [С начала рабочего дня]
                           ([Since the start of the current day] [Since the start of the working day])
                           [Последняя неделя] [Последний месяц]
                           ([Last week] [Last month])
                           [Ввести период] [Главное меню]
                           ([Enter period] [Main menu])
   ├─ ready-made period ─► report ─► [Графики] [Главное меню] ([Charts] [Main menu])
   │                                  └─ Графики (Charts) ─► PNG documents ─► main menu
   └─ Ввести период (Enter period) ─► start date ─► end date ─► report ─► [Графики] [Главное меню]

Архив (Archive) ─► [Вчера] [Позавчера] [Ввести дату] [Главное меню]
                   ([Yesterday] [The day before yesterday] [Enter date] [Main menu])
   └─ report and charts for the day ─► main menu
```

### Behavior

**Weather now.** For each of the four sensors, the latest valid value is taken from the database (NULL, non-numeric and infinite values are skipped). The outdoor temperature, pressure (mmHg), humidity and indoor temperature are shown with two digits after the decimal point. The time of the most recent record is shown above the values. If the record time of a particular sensor differs from the most recent one, it is shown next to that sensor. If there have been no records for longer than `stale_minutes` minutes, a warning is added that the station may have gone offline. If the database is missing or unavailable, the bot says so.

**Statistics.** After a period is chosen, the bot runs `weather-reporter` and sends its report in a **monospaced font**. The «Графики» ("Charts") button runs `weather-plot` for the same period and sends up to four PNG files as documents (without quality loss). For the ready-made relative periods, the charts are built at the moment of the button press, so the interval may shift by the time between the report and the press. If there is no data for the period, the bot shows the report and stays in the statistics menu so that another period can be chosen.

**Enter period.** The bot asks for the start date, then the end date. The period runs from 00:00:00 of the start date to 23:59:59 of the end date. The start date cannot be in the future, and the end date cannot be earlier than the start date. If the end date is today or later, the period is passed as "from the start until now" (the `from` mode): the data is the same, but coverage is calculated against real time rather than future time.

**Archive.** The bot sends whatever exists: the text from `/weather_station_archive/YYYY-MM-DD.txt` (in a monospaced font) and the charts from `/weather_station_plot_archive/YYYY-MM-DD/`. If there is nothing, it writes «В архиве нет данных за указанный день» ("There is no data in the archive for the specified day") and stays in the archive menu. For today's and future dates, an explanation is added: the archive for the current day is generated at the end of the day. A text report that says «Данные отсутствуют в запрошенном диапазоне» ("No data in the requested range") is treated as a "day without data". The programs are not called in this case: the files are read from the archive.

**Date entry.** The accepted formats are `ДД.ММ.ГГГГ` (DD.MM.YYYY; the main one), `ГГГГ-ММ-ДД` (YYYY-MM-DD), `ДД/ММ/ГГГГ` (DD/MM/YYYY) and `ДД.ММ.ГГ` (DD.MM.YY). An invalid date (for example, 30.02.2026) is rejected with a hint. During entry there is a «Отмена» ("Cancel") button; pressing any menu button also cancels the entry.

**Automatic return to the main menu.** The main menu comes back by itself after charts, after data from the archive, and after «Погода сейчас» ("Weather now"). The statistics report leaves the «Графики» ("Charts") and «Главное меню» ("Main menu") buttons. If there is no data, the bot stays in the current menu.

**Other.**

* `/help` shows the help text, `/start` shows the greeting and the main menu, and any other command leads to the main menu;
* arbitrary text outside date entry gets a hint to use the buttons;
* messages without text (stickers, photos, etc.) are ignored;
* the dialog state is kept only in memory. After the bot restarts, pressing «Графики» ("Charts") without a selected period will ask the user to choose a period first;
* messages from one user are processed strictly in order.

## 8. Interaction with weather-reporter and weather-plot

The bot calls the programs without a shell, with arguments passed as a list. The arguments contain only fixed modes and numbers (Epoch) built from validated dates.

| Button | Mode in the arguments |
|---|---|
| Последний 1 час (Last 1 hour) | `1h` |
| Последние 24 часа (Last 24 hours) | `24h` |
| С начала текущих суток (Since the start of the current day) | `today` |
| С начала рабочего дня (Since the start of the working day) | `workday` |
| Последняя неделя (Last week) | `7d` |
| Последний месяц (Last month) | `31d` |
| Ввести период (Enter period), end in the past | `range <start> <end>` |
| Ввести период (Enter period), end today or later | `from <start>` |

Commands:

```
weather-reporter [-D] <mode...> <db_path> <report_file>
weather-plot all <mode...> -O <directory> <db_path>
```

* **Temporary files.** For each request, the directory `/tmp/weather-bot/<chat_id>-<random suffix>` is created with permissions 0700. The report and charts are written there and deleted after sending.
* **weather-reporter.** A non-zero exit code is an error («Не удалось получить статистику», "Could not get the statistics"). The number of records is taken from stdout (`записей: N`, "records: N"); N = 0 means "no data". The report file is read up to 256 KB.
* **weather-plot.** Exit code 0 means the charts were built. Exit code 1 with no files at all and the text «нет данных» ("no data") in stderr gives «Нет данных для построения графиков за выбранный период» ("No data to build charts for the selected period"). Any other failure gives «Не удалось построить графики» ("Could not build the charts"). If some of the files were created, what exists is sent.
* **Timeout and parallelism.** The run timeout is set by `tool_timeout`; when it is exceeded, the process is killed. No more than two processes run at the same time (to save RAM).
* **workday.** The programs read the start of the working day from `/etc/weather-mail.conf` themselves. The bot neither reads nor shows this file. This is why the unit runs as root.

## 9. Data sources

**The SQLite database** `/weather_fs/weather_data.db`, table `"Sensors data"`. The bot opens it read-only (`mode=ro`, `query_only`, lock timeout 10 s). The fields used are `DS18B20_temp`, `BMP280_press`, `HTU21D_hum`, `BMP280_HTU21D_avg_temp` and `Timestamp` (Epoch, seconds). The fields `BMP280_temp` and `HTU21D_temp` are not shown to users. A separate query for the latest valid record is run for each sensor, so a NULL in one sensor does not affect the others.

**The archive.** Text: `/weather_station_archive/<YYYY-MM-DD>.txt`. Charts: `/weather_station_plot_archive/<YYYY-MM-DD>/` with the files `temperature_ds18b20.png`, `pressure_bmp280.png`, `humidity_htu21d.png`, `temperature_bmp280_htu21d.png`. File names are built only from the parsed date. Empty files are skipped. The archive is generated by a separate program, `weather-archive-daily`; the bot writes nothing to it.

**Time.** All dates and day boundaries use the server's local time (Europe/Moscow at the station), the same as `weather-reporter` and `weather-plot`.

## 10. Program design

There is a single program, `weather_bot.py`, built on asyncio. The main parts:

| Part | Purpose |
|---|---|
| `Config`, `load_config` | reading and validating `/etc/weather-bot.conf` |
| `Whitelist` | the whitelist, reloaded automatically when the file changes |
| `parse_date`, `Period`, `custom_period` | date parsing and period description |
| `Tools` | running `weather-reporter` / `weather-plot` with a timeout and a parallelism limit |
| `read_latest`, `format_weather` | reading the latest values from the database and formatting them |
| `load_archive` | reading the archive |
| `ProxyPool` | proxy search, checking and selection, direct access |
| `Telegram` | Bot API client: retries, route switching, sending text, reports and documents |
| `Bot`, `Session` | menus, dialog state, button logic |
| `ConnectionState` | logging changes of the connection state |
| `Health`, `watchdog_task`, `sd_notify` | signs of life and integration with the systemd watchdog |
| `run`, `main` | startup, the polling loop, shutdown on SIGTERM/SIGINT |

How a message is processed:

1. The `getUpdates` loop receives an update.
2. `Bot.dispatch` checks: a private chat, the user is on the whitelist, the message is not too old, it has text. Otherwise it drops the message silently.
3. The message is processed in a separate task under a chat lock (the order of messages from one user is preserved).
4. The button is matched to an action; if a date entry is expected, the text is parsed as a date.
5. The action calls `Tools`, reads the database or the archive, and sends the reply through `Telegram`.
6. Any unhandled error is logged, and the user receives «Что-то пошло не так» ("Something went wrong").

Telegram's limits are taken into account: plain text is split into parts of 4000 characters, reports into parts of 3500 (the keyboard is attached to the last part). Charts are sent as one album of documents (two files or more) or as a single document.

## 11. Resilience to blocking

**Route.** The bot first goes to Telegram directly. Two failures in a row cause a switch to proxies.

**Proxy search.** The bot downloads public lists (six built-in ones on GitHub: SOCKS5, SOCKS4 and HTTP, plus your `extra_sources`) and takes up to `max_candidates` random candidates. The cache from `/tmp/weather-bot/proxy_cache.json` is checked first. The lists are downloaded directly, and if that fails, through a working proxy that has already been found.

**Checking.** A proxy is considered working if a JSON response from Telegram could be obtained through it for a request with a deliberately invalid token (`api.telegram.org/bot0:proxycheck/getMe`). The real token is not used for the check. The TLS certificate is verified, so a proxy cannot forge the response. Checks run in parallel (`check_concurrency`), and the search stops when `pool_target` working proxies have been collected.

**Selection and replacement.** The fastest working proxy is chosen; your own proxies (`static_proxies`) are always preferred over free ones. On any request failure, the proxy is excluded (a free one for `ban_seconds`, your own for 60 s), and the request is repeated through the next one. A request is retried up to 6 times (up to 4 for sending files). Responses 429 (rate limit) and 5xx are not counted as a proxy failure: the bot waits and retries.

**Replenishment.** A background task checks the pool every 30 seconds: if there are fewer than `pool_min` working proxies, it looks for new ones. If the pool is empty and a request is waiting, the bot repeats the search every 30 seconds.

**Return to direct access.** While the bot works through a proxy, direct access is checked every `direct_probe_interval` seconds (once a minute if the pool is empty). When it works, the bot switches back to it.

**Polling.** Directly, `getUpdates` waits for updates for 15 seconds, through a proxy for 4 seconds: free proxies often drop idle connections after 10–15 seconds, and a long poll does not survive until the response.

**DNS.** For SOCKS5, the host name is resolved by the proxy itself (protection against DNS spoofing).

**The proxy cache** is written to `/tmp/weather-bot/proxy_cache.json` only after the pool is replenished (rarely) and does not survive a server reboot.

**What the proxy sees.** Only the address `api.telegram.org` and the traffic volume. The token and the message contents are protected by TLS.

**In practice.** Free proxies are unstable: they drop out, and the bot takes the next one. When started on a blocked network, connecting takes 2–3 minutes (two direct attempts of about 30 s each and proxy selection). For permanent operation, your own SOCKS5 on a VPS abroad in `static_proxies` is more reliable.

## 12. systemd and watchdog

The `weather-bot.service` unit:

| Parameter | Value | Why |
|---|---|---|
| `Type=notify`, `NotifyAccess=main` | | the bot reports readiness to systemd |
| `Restart=always`, `RestartSec=10` | | restart after a crash |
| `WatchdogSec=120` | | restart after a hang |
| `Nice=5` | | does not interfere with other services |
| `MemoryMax=256M` | | protection against leaks (the bot uses 40–100 MB) |
| `ProtectSystem=full`, `ProtectHome=true`, `NoNewPrivileges=true` | | system protection; `/tmp` remains accessible |

Watchdog: the bot sends systemd an "alive" signal every 60 seconds (half of `WatchdogSec`), but only while the Telegram polling loop or the proxy search shows signs of life. If the event loop hangs or polling is stuck for more than 10 minutes, the signals stop, the entry `нет признаков жизни` ("no signs of life") is written to the log, and 2 minutes later systemd restarts the bot. A long Telegram outage does not count as a hang while the bot is searching for proxies and retrying requests. When started manually (without systemd), the watchdog is disabled.

The unit runs the bot as root because `weather-reporter` in the `workday` mode reads `/etc/weather-mail.conf` (which contains passwords). If you run it as another user, that user must have access to the database, the archives, `/etc/weather-bot.conf` and `/etc/weather-mail.conf`.

Useful commands:

```
systemctl status weather-bot
journalctl -u weather-bot -f
sudo systemctl restart weather-bot
```

## 13. Logging and diagnostics

The log goes to stderr and ends up in journald. The token in the log is replaced with `***`. The main messages (the log texts are in Russian):

| Message | Meaning |
|---|---|
| `белый список загружен: N польз.` ("whitelist loaded: N users") | the list has been read |
| `weather-bot 1.0.0 запущен …` ("weather-bot 1.0.0 started …") | the process has started (the connection has not been checked yet) |
| `прямое подключение к Telegram не удалось: <причина>` ("direct connection to Telegram failed: <reason>") | a direct request failed |
| `прямой доступ к Telegram не работает, перехожу на прокси` ("direct access to Telegram does not work, switching to proxies") | blocking detected |
| `проверяю кандидатов в прокси: N`, `рабочих прокси в пуле: N` ("checking proxy candidates: N", "working proxies in the pool: N") | the search is in progress |
| `использую прокси (в пуле: N)` ("using proxy (in pool: N)") | a proxy has been selected |
| `прокси исключён (<метод>: <причина>), в пуле осталось N` ("proxy excluded (<method>: <reason>), N left in the pool") | a proxy dropped out |
| `подключение к Telegram установлено: напрямую / через прокси …` ("connection to Telegram established: directly / via proxy …") | **the connection is up** |
| `бот: @имя` ("bot: @name") | the bot's name has been received |
| `пока не удалось подключиться к Telegram, повторяю попытки` ("could not connect to Telegram yet, retrying") | there is no connection yet |
| `связь с Telegram потеряна` and `связь с Telegram восстановлена` ("connection to Telegram lost" and "connection to Telegram restored") | the connection dropped and came back |
| `прямой доступ к Telegram снова работает` ("direct access to Telegram works again") | switching back from a proxy to a direct connection |
| `игнорирую сообщение от пользователя вне белого списка: id=…` ("ignoring a message from a user outside the whitelist: id=…") | an unknown user |
| `пропускаю устаревшее сообщение …` ("skipping an outdated message …") | a message older than `max_update_age` |
| `Telegram отклонил токен бота` ("Telegram rejected the bot token") | invalid token, the bot exits with code 1 |
| `нет признаков жизни …` ("no signs of life …") | the hang check triggered |

The `active` status in systemd does not prove a connection: rely on the line "подключение к Telegram установлено" ("connection to Telegram established"). For details, enable `log_level = DEBUG`.

Typical problems:

| Symptom | What to check |
|---|---|
| The bot does not respond to `/start` | whether "подключение к Telegram установлено" ("connection to Telegram established") is present; whether the user's ID is on the whitelist (see "вне белого списка" ("outside the whitelist") in the log) |
| `Telegram отклонил токен бота` ("Telegram rejected the bot token") | the token in `/etc/weather-bot.conf` |
| Constant "прокси исключён" ("proxy excluded") and frequent "связь потеряна" ("connection lost") | the free proxies are weak: set up your own SOCKS5 in `static_proxies` |
| «Не удалось получить статистику» ("Could not get the statistics") | `weather-bot --check-config`; run `weather-reporter` manually; the `workday` mode and access to `/etc/weather-mail.conf` |
| «Нет данных для построения графиков» ("No data to build charts") | there are no records in the database for the period |
| «База данных сейчас недоступна» ("The database is currently unavailable") | the `db` path, permissions on `/weather_fs/weather_data.db` |
| «В архиве нет данных» ("There is no data in the archive") for past days | whether `weather-archive-daily.timer` is running |
| The bot restarts every few minutes | `journalctl -u weather-bot` before the restart, the entry "нет признаков жизни" ("no signs of life") |

## 14. Security

* Access is only by a whitelist of numeric IDs; messages from others get no reply. The bot does not respond to anyone in groups.
* The token is stored in `/etc/weather-bot.conf` with permissions 600 and does not end up in the log.
* Communication with Telegram uses TLS with certificate verification, including through a proxy.
* The database is opened read-only, the programs are called without a shell, and archive paths are built from the parsed date (protection against path injection).
* The directory `/tmp/weather-bot` is created with permissions 0700 and checked at startup: it must not be a symbolic link and must be owned by the bot's user.
* The bot does not read the file `/etc/weather-mail.conf`.

## 15. Resources and storage wear

* **Storage.** The bot writes only to `/tmp/weather-bot` and the log. Make sure `/tmp` is in memory (`findmnt /tmp`, it should be `tmpfs`); otherwise the temporary files will wear out the flash drive. The journald log on a flash drive is also written to disk if persistent storage is enabled.
* **Memory.** About 40–60 MB at rest, up to 100 MB while selecting proxies (an estimate, not a measurement). The unit limit is 256 MB. If memory is short, reduce `check_concurrency` and `max_candidates`.
* **CPU.** The load is mostly during proxy selection and chart building (`weather-plot all` for a day takes about 1.6 s). No more than two processes run at the same time.

## 16. Tests and development

```
make test
```

The 78 tests use only the Python standard library. An installed `aiohttp` is not needed; the network layer is replaced by a stub. The tests do not touch the real Telegram. Stubs replace `weather-reporter` and `weather-plot`. Covered:

* parsing of dates and periods, configuration, the whitelist;
* calling the programs (arguments, exit codes, timeout, a missing program);
* all menu branches, automatic return, the archive, period entry;
* reading the database and formatting the weather;
* the proxy pool, retries and route switching, short polling through a proxy;
* monospaced reports, splitting of long messages, the watchdog, logging of connection state changes.

When you change the code, run `make test`. If you change the output or arguments of `weather-reporter` / `weather-plot`, check the parsing of the `записей: N` ("records: N") line and the text «Данные отсутствуют в запрошенном диапазоне» ("No data in the requested range").

A new sensor: add it to `SENSORS` in `weather_bot.py` (and make sure both external tools support it), and its chart to `PLOT_FILES`.

## 17. Known limitations

* Free proxies are unstable: pauses of a few seconds are possible when the proxy changes, and the first selection takes up to a few minutes.
* If a request reached Telegram but the response was lost, a retry may duplicate the message.
* The dialog state is kept in memory: after a restart, the selected period is forgotten.
* For relative periods, the charts are built at the moment «Графики» ("Charts") is pressed, not at the moment of the report.
* The archive for the current day appears only at the end of the day (it is generated by `weather-archive-daily`); current data is available through «Статистика» ("Statistics").
* A monospaced block in Telegram does not wrap long lines but scrolls them sideways.
* The real connection to Telegram and calls to the real `weather-reporter` and `weather-plot` are not verified by the tests; their operation has been confirmed only on your server.
