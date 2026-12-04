[Русский](README.md) · **English**

# weather-archive-daily and weather-archive-check

A project of two bash scripts and systemd units for the weather station (Orange Pi Zero 2, Ubuntu 24.04
arm64). They maintain the **daily archive**: for each day, a text report and four charts. Both are installed
by a single `Makefile`.

| Program | What it does | When it runs |
| --- | --- | --- |
| `weather-archive-daily` | builds the archive for a day: a report (weather-reporter) and 4 charts (weather-plot) | by a systemd timer every day at 23:59:55, or manually |
| `weather-archive-check` | checks the archive for yesterday and, if it is missing but there is data in the database, creates it | by a systemd service once after every server boot (after time synchronization via NTP), or manually |

Why the second one is needed: if the server's power was off at 23:59:55 (for example, from 23:59:54 to
00:00:01), the daily run does not happen, and a timer with `Persistent=false` does not catch up.
After the server is switched on, `weather-archive-check` notices that there is no archive for yesterday and creates it.

The programs' messages are in Russian. Times are the server's local time (Europe/Moscow).

## Contents

1. [Quick start](#quick-start)
2. [Where the archive is stored](#where-the-archive-is-stored)
3. [weather-archive-daily](#weather-archive-daily)
4. [weather-archive-check](#weather-archive-check)
5. [systemd units](#systemd-units)
6. [Environment variables](#environment-variables)
7. [Installation and the Makefile](#installation-and-the-makefile)
8. [Diagnostics](#diagnostics)
9. [Who uses the archive](#who-uses-the-archive)
10. [Tests](#tests)
11. [Limitations](#limitations)

## Quick start

```bash
# weather-reporter and weather-plot must be installed, as well as python3
make test
sudo make install

systemctl list-timers weather-archive-daily.timer     # schedule of the daily run
systemctl status weather-archive-check.service        # the after-boot check service is enabled
weather-archive-daily 2026-11-15                      # build the archive for a date manually
weather-archive-check                                 # check yesterday manually
```

## Where the archive is stored

| What | Path |
| --- | --- |
| text report | `/weather_station_archive/YYYY-MM-DD.txt` |
| charts | `/weather_station_plot_archive/YYYY-MM-DD/temperature_ds18b20.png`, `pressure_bmp280.png`, `humidity_htu21d.png`, `temperature_bmp280_htu21d.png` |

Database: `/weather_fs/weather_data.db` (table `"Sensors data"`, opened read-only).
The archive directories are created by the script when needed (`mkdir -p`).

## weather-archive-daily

```
weather-archive-daily               archive the current day (as of now)
weather-archive-daily 2026-11-15    rebuild the archive for the given day
weather-archive-daily --help        help
```

Order of operation (two independent steps):

1. **Report.** For the current day: `weather-reporter today <DB> <directory>/YYYY-MM-DD.txt`. For a given date
   (and when run right after midnight): `weather-reporter range <00:00 of the day> <00:00 of the next day> …`.
2. **Charts.** `weather-plot all day YYYY-MM-DD <DB> -O <charts directory>/YYYY-MM-DD`.

Details:

- **Run after midnight.** If the script started in the first 5 minutes of the new day (00:00–00:04:59),
  the **past** day is archived (message "Запуск после полуночи: архивируются прошедшие сутки …" ("Run after midnight: the past day is being archived …")).
  From 00:05 on, the current day is archived. This way a delay in the timer's start does not spoil the archive.
- **The steps are independent:** if the report fails, the charts are still built (and vice versa).
- **A repeated run** overwrites the files for the same day (the result is the same, nothing accumulates).
- **The date** must be `YYYY-MM-DD` and must exist (`2026-02-30` is an error). The start of the next day
  is computed as "midnight + 36 h → date → midnight", so a clock change does not break the calculation.
- **Empty days.** If there is no data for the day, weather-reporter creates a report saying "Данные отсутствуют" ("Data is missing"), while
  weather-plot creates no charts and returns 1 — in that case the script returns 1 ("not completely filled").

| Exit code | Meaning |
| --- | --- |
| 0 | everything was done |
| 1 | at least one step failed; weather-reporter, weather-plot or the database is missing; the directories cannot be created |
| 2 | invalid arguments |

Output: the lines `Отчёт за …` ("Report for …"), `Графики за …` ("Charts for …"), the output of the programs themselves, and the final `Архив за ГГГГ-ММ-ДД готов.` ("Archive for YYYY-MM-DD is ready.") or
`Архив за … заполнен не полностью.` ("Archive for … is not completely filled.", on stderr).

## weather-archive-check

```
weather-archive-check               check yesterday
weather-archive-check 2026-11-15    check the given day
weather-archive-check --help        help
```

Order of operation:

1. **Archive check.** The archive for a day is considered complete if there is a **non-empty** report `YYYY-MM-DD.txt` and
   **all four** non-empty charts. If it is complete: "Архив … уже есть, ничего делать не нужно" ("The archive … already exists, nothing to do"), code 0.
2. **Is there data.** If the archive is missing or incomplete, the script counts the database records for that day
   (`Timestamp` from 00:00:00 inclusive to 00:00:00 of the next day, exclusive). The database is opened read-only
   (via `python3 -I`, isolated mode). If there is not a single record: "создавать не из чего, ничего не
   делаем" ("nothing to create it from, doing nothing"), code 0.
3. **Creation.** If there are records, `weather-archive-daily YYYY-MM-DD` is called (it builds both the report and the
   charts). It rebuilds the missing part in full: existing files for that day are overwritten.

Safeguards:

- **Clock not synchronized.** If the system date is earlier than `MIN_DATE` (default 2026-01-01), the script
  refuses to work (code 1): the Orange Pi has no battery-backed clock, and before NTP synchronization "yesterday" cannot
  be computed. The service in any case starts only after `time-sync.target`; this is a second line of defence.
- **The day has not ended yet.** Today's or a future date is an error (code 1): it is too early to archive.
- **Partial save.** If the power went off while weather-archive-daily was running (the report is written, the charts
  are not), the check will find the incomplete archive and finish it. The programs write files atomically (a temporary file
  and a rename), so a truncated file never appears.
- Checking yesterday is safe at any time of day. If the power went off at 23:30 and was
  restored in the morning, the archive will be created from what managed to be recorded before the outage.

| Exit code | Meaning |
| --- | --- |
| 0 | the archive already existed, was created, or there is nothing to create it from |
| 1 | error: the database or weather-archive-daily is missing, the database cannot be read, the archive was created incompletely, the clock is not synchronized, the date has not passed |
| 2 | invalid arguments |

Example messages: `Архив за 2026-11-24 неполный, не хватает: отчёт 2026-11-24.txt график …` ("Archive for 2026-11-24 is incomplete, missing: report 2026-11-24.txt chart …"),
`В базе 720 записей за 2026-11-24, создаём архив.` ("The database has 720 records for 2026-11-24, creating the archive."), `Архив за 2026-11-24 создан.` ("Archive for 2026-11-24 created.")

## systemd units

| File | Purpose |
| --- | --- |
| `weather-archive-daily.timer` | `OnCalendar=*-*-* 23:59:55`, `AccuracySec=1s`, `Persistent=false` |
| `weather-archive-daily.service` | a one-shot job (`Type=oneshot`), started by the timer |
| `weather-archive-check.service` | a one-shot job after boot: `Wants=`/`After=time-sync.target`, `WantedBy=multi-user.target` |

- `AccuracySec=1s` is needed so that systemd starts the job exactly on time, not with a shift of up to a minute.
- `Persistent=false`: a missed run is not caught up by the timer. `weather-archive-check` does that
  (otherwise, after power-on a "current" archive would be run rather than the missed day).
- Both services: `TimeoutStartSec=30min`, `Nice=10`, `IOSchedulingClass=best-effort` (priority 7),
  `MemoryMax=256M`, `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectHome=yes`,
  `RequiresMountsFor=` for the station and archive disks. To run as a user other than root, set `User=`/`Group=` with
  permission to read `/weather_fs/weather_data.db` and to write to both archive directories.
- At boot, `weather-archive-check.service` waits for `time-sync.target`: for NTP synchronization
  (systemd-timesyncd or chrony). If the network is unavailable, the service starts later, when the time is synchronized.

## Environment variables

The paths can be overridden (for tests and non-standard installations):

| Variable | Where | Default |
| --- | --- | --- |
| `REPORTER` | daily | `/usr/local/bin/weather-reporter` |
| `PLOTTER` | daily | `/usr/local/bin/weather-plot` |
| `DB_PATH` | both | `/weather_fs/weather_data.db` |
| `REPORT_DIR` | both | `/weather_station_archive` |
| `PLOT_DIR` | both | `/weather_station_plot_archive` |
| `ARCHIVER` | check | `/usr/local/bin/weather-archive-daily` |
| `MIN_DATE` | check | `2026-01-01` (the clock is considered unsynchronized before this date) |
| `ARCHIVE_NOW` | both | Epoch Time of "now", for tests only |

It is worth moving `MIN_DATE` forward at the turn of the year if stricter protection is wanted (not required).

## Installation and the Makefile

You need: bash, python3 (for the database check and the tests), and `weather-reporter` and `weather-plot` installed.

| Command | What it does |
| --- | --- |
| `make check` | syntax check of both scripts |
| `make test` | tests of both scripts |
| `sudo make install` | installs the scripts to `/usr/local/bin`, the units to `/etc/systemd/system`, enables the timer `weather-archive-daily.timer` and the service `weather-archive-check.service` |
| `sudo make uninstall` | disables and removes everything |
| `make help` | short help |

Variables: `PREFIX` (`/usr/local`), `BINDIR`, `UNITDIR` (`/etc/systemd/system`), `DESTDIR` (for building packages).

After installation, disable the old timers, otherwise the archive will be filled twice:

```bash
systemctl disable --now weather-station-reporter.timer weather-station-plot-reporter.timer
```

## Diagnostics

```bash
systemctl list-timers weather-archive-daily.timer            # when the next run is
journalctl -u weather-archive-daily.service                  # log of the daily job
journalctl -u weather-archive-check.service                  # log of the after-boot check
systemctl start weather-archive-daily.service                # run the daily job now
systemctl start weather-archive-check.service                # run the check now
ls -l /weather_station_archive | tail; ls /weather_station_plot_archive/2026-11-24
```

| Symptom | What to check |
| --- | --- |
| no archive for a day | `journalctl -u weather-archive-daily.service`; run `weather-archive-daily YYYY-MM-DD` manually |
| `программа … не найдена или не исполняема` ("program … not found or not executable") | whether weather-reporter and weather-plot are installed, the `REPORTER`/`PLOTTER` variables |
| `база данных … недоступна` ("database … unavailable") | the `DB_PATH` path, permissions, whether `/weather_fs` is mounted |
| `не удалось создать каталоги архива` ("could not create the archive directories") | whether the archive disk is mounted, write permissions |
| no archive after a power outage | `journalctl -u weather-archive-check.service` (whether there was data in the database for that day) |
| `системное время … несинхронизированное` ("system time … unsynchronized") | not synchronized by NTP; check `timedatectl` |
| no chart built for a day | there is no data in the database for that day (weather-plot returns 1 and creates no file) |

## Who uses the archive

- **weather-mail** serves the ready-made files from the archive in reply to an e-mail with a date (the text report and 4 charts).
- Other projects may read the files directly; the file and directory names (see above) must not be changed.

## Tests

`make test`: 18 tests of `weather-archive-daily` and 21 tests of `weather-archive-check` (one depends on the environment and is
skipped). They check: the order of the steps, a run after midnight and the 00:05 boundary, month and year transitions,
a leap day, invalid dates and arguments, the failure of each step, missing programs and database, a repeated run;
for the check: a complete/incomplete/empty archive, day boundaries in the database (the start is included, the end is not), no data,
an unsynchronized clock, a creation failure, the database is not modified, the systemd units (including `systemd-analyze verify`
when available). The main checks use fake programs; you can run them with the real weather-reporter and
weather-plot like this: `python3 tests/test_archive.py ./weather-archive-daily <reporter_path> <plot_path>`.

## Limitations

- Days are archived strictly by the server's local time; on a machine in another time zone the boundaries will shift.
- The `weather-archive-check` check runs only at boot (and manually); if an archive disappears while the
  server is running, it will not start by itself — run `weather-archive-check YYYY-MM-DD` or `weather-archive-daily YYYY-MM-DD`.
- The day checked is "yesterday": if the server was off for several days, the earlier missed days must be
  filled in manually (`weather-archive-check <date>` for each one).
- If the data for a day is partly lost (the power went off), the archive is built from what is available; weather-reporter
  shows the data coverage.
- Old archives are not deleted: the directories grow by about 1 report file and 4 PNGs per day.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
