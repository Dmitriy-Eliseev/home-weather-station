[Русский](README.md) · **English**

# weather-reporter 2.2.0

A C program for the weather station (Orange Pi Zero 2, Ubuntu 24.04 arm64). It reads the SQLite database
`/weather_fs/weather_data.db` (read-only), calculates the mean, minimum and maximum of the four sensors
for the selected period and saves a **text report**. It replaces the `weather_stats_reporter` program (C++):
the modes, options, argument order and the look of the simple report are compatible with it.

All messages and reports are in Russian. Times in reports are the server's local time (Europe/Moscow)
with no time zone shown.

## Contents

1. [Quick start](#quick-start)
2. [Build and installation](#build-and-installation)
3. [Command line](#command-line)
4. [Modes](#modes)
5. [Output and exit codes](#output-and-exit-codes)
6. [How the statistics are calculated](#how-the-statistics-are-calculated)
7. [Report format](#report-format)
8. [Workday mode and the settings file](#workday-mode-and-the-settings-file)
9. [Database](#database)
10. [Using it from scripts and programs](#using-it-from-scripts-and-programs)
11. [Who calls weather-reporter](#who-calls-weather-reporter)
12. [Tests](#tests)
13. [Limitations](#limitations)

## Quick start

```bash
sudo apt install build-essential libsqlite3-dev
make && make test && sudo make install

weather-reporter 24h -v                  # report for the last day: to the default file and to the screen
weather-reporter today /weather_fs/weather_data.db /tmp/today.txt
```

## Build and installation

You need a C compiler (C11) and the SQLite headers: `sudo apt install build-essential libsqlite3-dev`.

| Command | What it does |
| --- | --- |
| `make` | build (`-std=c11 -O2`, strict warnings) |
| `make test` | build and run the tests (needs python3, standard library only) |
| `sudo make install` | install to `/usr/local/bin/weather-reporter` |
| `sudo make uninstall` | remove |
| `make clean` | delete the built binary |

Makefile variables: `INSTALL_DIR` (default `/usr/local/bin`), `DESTDIR`, `CC`, `CFLAGS`.

## Command line

```
weather-reporter <mode> [options] [<db_path> [<report_path>]]
```

The mode (and its parameters) comes first, then the optional database path, then the optional path of the
report file. Options may be placed anywhere.

| Option | Meaning |
| --- | --- |
| `-D`, `--detailed` | detailed report (the default is the simple one) |
| `-v`, `--verbose` | also print the report text to the screen (the file is still saved) |
| `-c`, `--config <file>` | weather-mail settings file (default `/etc/weather-mail.conf`); needed only by the `workday` mode |
| `-h`, `--help` | help (stdout, exit code 0) |
| `--version` | program version |
| `--` | only paths follow (if a path starts with `-`) |

Default paths: database `/weather_fs/weather_data.db`, report `/weather_fs/weather_stats_report.txt`.

## Modes

| Mode | Period | Note |
| --- | --- | --- |
| `1h` | the last 1 hour | back from "now" |
| `24h` | the last day | 86400 s back |
| `today` | from the start of the current day (00:00 local time) until now | |
| `workday` | from the start of the working day until now | start taken from `workday_start` (default 06:00) |
| `7d` | the last 7 days | |
| `31d` | the last month (31 days) | |
| `range <start> <end>` | arbitrary range | Epoch seconds, start < end; both boundaries are included |
| `from <start>` | from the given moment until now | Epoch seconds, the start must be in the past |

The time arguments of `range` and `from` are always **Epoch Time in seconds** (UTC), not milliseconds.

Examples:

```bash
weather-reporter 24h                                    # simple report to the default path
weather-reporter 24h -D -v                              # detailed, also printed to the screen
weather-reporter range 1794873600 1794960000 /weather_fs/weather_data.db /tmp/r.txt
weather-reporter from 1758106037 -D /weather_fs/weather_data.db /tmp/r.txt
weather-reporter workday --config /etc/weather-mail.conf /weather_fs/weather_data.db /tmp/w.txt
```

### Report for an arbitrary calendar day

You need the `range` boundaries: midnight of the desired day and midnight of the next one. The next day is
reliably computed as "start + 36 hours → date → midnight" (the expression `date -d "DATE 00:00:00 +1 day"` is
parsed incorrectly: `+1` is taken as a time zone):

```bash
D=2026-11-17; S=$(date -d "$D 00:00:00" +%s)
N=$(date -d "@$((S + 36*3600))" +%F); E=$(date -d "$N 00:00:00" +%s)
weather-reporter range "$S" "$E" /weather_fs/weather_data.db /tmp/$D.txt
```

## Output and exit codes

| Code | When | What is printed |
| --- | --- | --- |
| 0 | the report was saved | stdout: `Отчёт сохранён: <path> (записей: N)` ("Report saved: <path> (records: N)") |
| 0 | no data in the period | the report is still written; stderr: `Предупреждение: в заданном диапазоне нет данных` ("Warning: no data in the given range") |
| 1 | runtime error (no database, it did not open, no directory for the report, cannot write, settings file error) | stderr: `Ошибка: <причина>` ("Error: <reason>") |
| 2 | invalid arguments | stderr: `Ошибка: <причина>` ("Error: <reason>") and `Справка: <программа> --help` ("Help: <program> --help") |

- N is the number of database rows in the period.
- Writing is **atomic**: into a temporary file next to the target, then `rename`. A reader never sees a
  half-written report, and the old report is not damaged by a failure. File permissions are 0666 subject to `umask`.
- The report directory must exist: the program does not create it.
- The database is opened read-only; if the station is writing to it at that moment, the program waits up to 10 s.

## How the statistics are calculated

- One aggregate SQL query over `"Timestamp" BETWEEN start AND end` (**both boundaries are included**).
- For each of the four sensors: the mean, minimum, maximum and the number of values.
- Skipped (for each sensor separately): `NULL`, text, infinity and values with an absolute value greater
  than 1e300. Integers are treated as valid.
- The mean is the arithmetic mean over the records of the period, **not** time-weighted: each record has
  already been averaged by the station over a cycle (about 30 measurements over ≈120 s).
- Pressure is stored in the database directly in mmHg; the program does not convert it.
- **Data coverage** = number of records / expected number (period length / 120 s), at most
  100 %. In the simple report the line `Покрытие данными: NN.NN%` ("Data coverage: NN.NN%") is printed only if the coverage is **below
  90 %**; in the detailed one it is always printed. If there is no data at all, the line `Покрытие данными: 0.00%` is always present.
- The program does not invent data in gaps (for example, during a power outage).

| Sensor (column) | What it measures | Unit |
| --- | --- | --- |
| `DS18B20_temp` | outdoor temperature | °C |
| `BMP280_press` | atmospheric pressure | mmHg |
| `HTU21D_hum` | air humidity | % |
| `BMP280_HTU21D_avg_temp` | indoor temperature | °C |

## Report format

The report text itself is in Russian and is shown below exactly as the program produces it, with English
explanations alongside.

### Simple report (default)

```
      Статистика по погоде
=================================
Расчет для периода:
  Последние сутки
---------------------------------
Диапазон данных:
  с   17.11.2026 03:53
  по  18.11.2026 03:53
---------------------------------
Время генерации:
  18.11.2026 03:53:26
=================================

Температура на улице:
  Средняя:      -2.71 °C
  Минимальная:  -5.00 °C
  Максимальная: -1.00 °C

Атмосферное давление:
  Среднее:      746.20 мм рт. ст.
  Минимальное:  745.00 мм рт. ст.
  Максимальное: 747.40 мм рт. ст.

Влажность воздуха:
  ... (%)

Температура в помещении:
  ... (°C)
```

Gloss: "Weather statistics" / "Calculation for the period: Last day" / "Data range: from ... to ..." /
"Generation time" / "Outdoor temperature: Mean, Minimum, Maximum" / "Atmospheric pressure: Mean, Minimum,
Maximum (in mm Hg)" / "Air humidity" / "Indoor temperature".

- "Диапазон данных" (data range) is the time of the first and last **actual** record (to the minute), not
  the requested boundaries.
- Period names in the "Расчет для периода" (calculation for the period) line: "Последний 1 час" (last 1 hour),
  "Последние сутки" (last day), "С начала текущих суток" (since the start of the current day),
  "С начала рабочего дня (ЧЧ:ММ)" (since the start of the working day (HH:MM); with seconds if they are set),
  "Последние 7 дней" (last 7 days), "Последний месяц (31 день)" (last month (31 days)),
  "Указанный диапазон времени" (specified time range),
  "С указанного времени до настоящего момента" (from the specified time until now).

### Detailed report (`-D`)

The title is "Отчет о погодных данных" (weather data report), then the line "Запрошенный период: <name>"
(requested period: <name>) with the start and end (with seconds and the Epoch in parentheses) and
"Реальный диапазон данных" (actual data range), a separator of 64 hyphens, and then, for each sensor:

```
Температура на улице (DS18B20):
  Количество записей: 721
  Среднее значение: -2.71
  Минимальное значение: -5.00
  Максимальное значение: -1.00
```

Gloss: "Outdoor temperature (DS18B20)": "Number of records", "Mean value", "Minimum value", "Maximum value".

The block names are: "Температура на улице (DS18B20)" (outdoor temperature), "Атмосферное давление (BMP280)"
(atmospheric pressure), "Влажность воздуха (HTU21D)" (air humidity), "Средняя температура в помещении
(BMP280 & HTU21D)" (mean indoor temperature). The report ends with the line
`Отчет сгенерирован: ДД.ММ.ГГГГ ЧЧ:ММ:СС` ("Report generated: DD.MM.YYYY HH:MM:SS"). There are no units in the detailed report. For
parsing by a program the detailed format is more convenient: the keywords are stable, and numbers have two
decimals and a point.

### No data

Instead of numbers the report says "Данные отсутствуют." ("Data is missing.", per sensor) and "Данные отсутствуют в
запрошенном диапазоне." ("Data is missing in the requested range.", per period). If only some sensors have data,
the others are marked the same way.

## Workday mode and the settings file

Start of the working day = today at `workday_start`; if that time has not yet come, yesterday at the same time.

The parameter is read from the `[general]` section of the settings file (default `/etc/weather-mail.conf`;
another file via `-c`):

```ini
[general]
workday_start = 08:30
```

- `HH:MM` and `HH:MM:SS` are accepted (in the Russian messages: `ЧЧ:ММ` and `ЧЧ:ММ:СС`); the separator is `=` or `:`; the key is case-insensitive; comments are `#` and `;`.
- The rest of the file contents (it holds passwords) is not parsed and not printed.
- No parameter, or no file at the default path → 06:00.
- A nonexistent file given explicitly via `-c`, or a wrong time format → exit code 1:
  `Ошибка: не удалось открыть файл настроек …` ("Error: could not open the settings file …") / `параметр workday_start в …: ожидается ЧЧ:ММ или ЧЧ:ММ:СС` ("parameter workday_start in …: HH:MM or HH:MM:SS expected").

## Database

The `"Sensors data"` table in `/weather_fs/weather_data.db`:

```sql
CREATE TABLE "Sensors data" (
  "ID" INTEGER UNIQUE, "Timestamp" INTEGER UNIQUE,   -- Epoch Time, seconds
  "DS18B20_temp" REAL, "BMP280_press" REAL, "HTU21D_hum" REAL,
  "BMP280_temp" REAL, "HTU21D_temp" REAL, "BMP280_HTU21D_avg_temp" REAL,
  PRIMARY KEY("ID" AUTOINCREMENT));
```

The station writes a record about once every 120 s (about 720 records per day). The program reads only
the four sensor columns and `Timestamp`; `BMP280_temp` and `HTU21D_temp` are not used. The database
is opened with `SQLITE_OPEN_READONLY` and a `busy_timeout` of 10 s, so it is safe to run the program
in parallel with the station and other programs; it never creates or modifies the database.

## Using it from scripts and programs

Do not rewrite the calculation in new code: call the program and read the report file.

```python
import subprocess

p = subprocess.run(["/usr/local/bin/weather-reporter", "24h", "-D",
                    "/weather_fs/weather_data.db", "/tmp/r.txt"],
                   capture_output=True, text=True, timeout=60)
if p.returncode == 2:
    raise ValueError(p.stderr.strip())        # argument error (the caller's fault)
if p.returncode == 1:
    raise RuntimeError(p.stderr.strip())      # database or file system
no_data = "нет данных" in p.stderr            # warning; the exit code is 0 in that case
text = open("/tmp/r.txt", encoding="utf-8").read()
```

(`"нет данных"` is the Russian phrase "no data" from the warning message.)

- Pass the arguments as a list (no shell), set a timeout, and read the report only after exit code 0.
- There is no separate "output to stdout" mode: write to a temporary file and read it.
- A single number from the simple report (the mean temperature for the day):
  `awk '/^Температура на улице:/{f=1} f&&/Средняя:/{print $2; exit}' /tmp/r.txt`
  (the patterns match the Russian report text "Температура на улице:" = "Outdoor temperature:" and "Средняя:" = "Mean:").

## Who calls weather-reporter

| Program | How it uses it |
| --- | --- |
| `weather-mail` | e-mail commands: 2 → `1h`, 3 → `24h`, 4 → `today`, 5 → `workday --config <file>`, 6 → `7d`, 7 → `31d`; simple report (no `-D`), timeout `reporter_timeout` (60 s) |
| `weather-archive-daily` | daily at 23:59:55: `today` (or `range` for the specified day) → `/weather_station_archive/YYYY-MM-DD.txt` |
| `weather-archive-check` | after the server boots, creates a missed archive for yesterday (via `weather-archive-daily`) |

The output format (period names, the words "Средняя/Минимальная…" ("Mean/Minimum…"), exit codes) must not be changed without
agreement: these programs depend on it.

## Tests

`make test` runs 36 tests (one depends on the environment and may be skipped): comparison with a reference
implementation in Python (tolerance ±0.01), all modes, boundary values, gaps and `NULL`, database locking, invalid
arguments, atomic writing, `workday` and settings-file parsing. After any code change, run
`make test`.

## Limitations

- There are no calendar periods such as "yesterday" or "last week" — use `range` (see above).
- The constant `STATION_CYCLE_SEC = 120` (used for the coverage calculation) is hard-coded: if the station's
  polling period changes, it must be changed (as must `GAP_SEC` in weather-plot).
- Dates and day boundaries use the system's local time; on a machine set to UTC the days will be shifted, and on a day
  with a clock change the length is not 24 h.
- A new sensor requires changes to the program and the tests.
- Output is in Russian only.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
