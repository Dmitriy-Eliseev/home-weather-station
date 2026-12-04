[Русский](README.md) · **English**

# weather-plot 1.1.0

A C program for the weather station (Orange Pi Zero 2, Ubuntu 24.04 arm64). It reads the SQLite database
`/weather_fs/weather_data.db` (read-only) and draws a **PNG chart** of one sensor, or of all four at once,
for the selected period. Drawing and PNG writing are done by the cairo library. It replaces the
`weather_plot_from_db` program (C++/Matplot++/gnuplot): a chart for one day is built in about 1.6 s instead of an hour.

All labels are in Russian. Times on the charts are the server's local time (Europe/Moscow) with no time
zone shown. The X axis is always real time, not the record number.

## Contents

1. [Quick start](#quick-start)
2. [Build and installation](#build-and-installation)
3. [Command line](#command-line)
4. [Sensors and file names](#sensors-and-file-names)
5. [Modes](#modes)
6. [Output and exit codes](#output-and-exit-codes)
7. [What is drawn in the image](#what-is-drawn-in-the-image)
8. [Workday mode and the settings file](#workday-mode-and-the-settings-file)
9. [Database](#database)
10. [Using it from scripts and programs](#using-it-from-scripts-and-programs)
11. [Who calls weather-plot](#who-calls-weather-plot)
12. [Tests](#tests)
13. [Limitations](#limitations)

## Quick start

```bash
sudo apt install build-essential libsqlite3-dev libcairo2-dev pkg-config fonts-dejavu-core
make && make test && sudo make install

weather-plot BMP280_press 24h -o /tmp/pressure.png          # one chart
weather-plot all day 2026-11-15 -O /tmp/plots-2026-11-15    # all four for one day (the directory must exist)
```

## Build and installation

You need a C compiler (C11), the SQLite and cairo headers, and `pkg-config`; at run time you need the DejaVu Sans
font (without it Russian text may be rendered incorrectly).

| Command | What it does |
| --- | --- |
| `make` | build (`-std=c11 -O2`, strict warnings) |
| `make check-cairo` | check that cairo is found |
| `make test` | build and run the tests (needs python3, standard library only) |
| `sudo make install` | install to `/usr/local/bin/weather-plot` |
| `sudo make uninstall` | remove |
| `make clean` | delete the built binary |

Makefile variables: `INSTALL_DIR` (default `/usr/local/bin`), `DESTDIR`, `CC`, `CFLAGS`, `PKGCONFIG`.

## Command line

```
weather-plot <sensor|all> <mode> [options] [<db_path>]
```

Default database: `/weather_fs/weather_data.db`. Options may be placed anywhere.

| Option | Meaning |
| --- | --- |
| `-o`, `--output <file>` | PNG file (for a single sensor) |
| `-O`, `--outdir <directory>` | directory for files with the archive names (also usable for a single sensor) |
| `-c`, `--config <file>` | weather-mail settings file (default `/etc/weather-mail.conf`); needed only by the `workday` mode |
| `-v`, `--verbose` | details on stderr: sizes, plot area, Y axis, axis ticks (for tests and debugging) |
| `-h`, `--help` | help |
| `--version` | program version |
| `--` | only paths follow (if a path starts with `-`) |

Either `-o` or `-O` is required; they cannot be used together; `all` requires `-O`.
The directory for `-o` and `-O` must exist: the program does not create it.

## Sensors and file names

The sensor name is the database column name (case-sensitive).

| Argument | What it draws | File in `-O` mode |
| --- | --- | --- |
| `DS18B20_temp` | outdoor temperature, °C | `temperature_ds18b20.png` |
| `BMP280_press` | atmospheric pressure, mmHg | `pressure_bmp280.png` |
| `HTU21D_hum` | air humidity, % | `humidity_htu21d.png` |
| `BMP280_HTU21D_avg_temp` | indoor temperature, °C | `temperature_bmp280_htu21d.png` |
| `all` | all four in one run (reads the database once) | requires `-O` |

The file names in `-O` are the same as in the former archive, so external consumers keep working.

## Modes

| Mode | Period | Note |
| --- | --- | --- |
| `1h` | the last 1 hour | back from "now" |
| `24h` | the last day | |
| `today` | from the start of the current day (00:00 local time) until now | |
| `workday` | from the start of the working day until now | start taken from `workday_start` (default 06:00) |
| `7d` | the last 7 days | |
| `31d` | the last month (31 days) | |
| `day <date>` | the specified whole day, 00:00:00–23:59:59 local time | format `YYYY-MM-DD` or `DD.MM.YYYY` |
| `range <start> <end>` | arbitrary range | Epoch seconds (UTC), start < end |
| `from <start>` | from the given moment until now | Epoch seconds, the start must be in the past |

- A nonexistent or unparsable date in `day` (for example `2026-02-30`) is an argument error, code 2.
  A date in the future is not an argument error but a period with no data (warning, code 1).
- There is deliberately no "last N points" mode: the X axis is always real time.

Examples:

```bash
weather-plot BMP280_press 24h -o /tmp/pressure.png
weather-plot all today -O /var/www/html/plots
weather-plot all day 2026-11-15 -O /weather_station_plot_archive/2026-11-15
weather-plot DS18B20_temp range 1794873600 1794960000 /weather_fs/weather_data.db -o t.png
weather-plot all workday -c /etc/weather-mail.conf -O /tmp/plots
```

## Output and exit codes

| Code | When | What is printed |
| --- | --- | --- |
| 0 | at least one chart was created, no errors | for each file on stdout: `График сохранён: <path> (точек: N)` ("Chart saved: <path> (points: N)") |
| 1 | no data for any of the requested sensors, or a database or file write error | stderr: `Предупреждение: нет данных для датчика <name> в заданном диапазоне, график не создан` ("Warning: no data for sensor <name> in the given range, chart not created") or `Ошибка: <причина>` ("Error: <reason>") |
| 2 | invalid arguments | stderr: `Ошибка: <причина>` ("Error: <reason>") and `Справка: <программа> --help` ("Help: <program> --help") |

- **An empty period is code 1** (unlike weather-reporter, which returns 0). No file is created in this case.
  If with `all` only some sensors have data, charts are created for those that do, and the sensors with no data
  get a warning.
- The file is written atomically: into a temporary file next to the target, then `rename`; an existing file
  is overwritten, and the old one is not damaged by a failure.
- Typical argument errors: `опции -o и -O нельзя использовать вместе` ("options -o and -O cannot be used together"),
  `для режима all нужен каталог (-O), а не файл (-o)` ("mode all needs a directory (-O), not a file (-o)"), `не указан файл (-o) или каталог (-O)` ("no file (-o) or directory (-O) specified"),
  `режим day требует дату: day ГГГГ-ММ-ДД или day ДД.ММ.ГГГГ` ("mode day requires a date: day YYYY-MM-DD or day DD.MM.YYYY").

## What is drawn in the image

A colour RGB image (8 bits) on a white background; the height is half the width. The size depends on the period length:

| Period length | Size |
| --- | --- |
| up to 3 h (`1h`) | 1200×600 |
| up to 36 h (`24h`, `today`, `day`) | 1600×800 |
| up to 9 days (`7d`) | 1900×950 |
| longer (`31d`, a long `range`) | 2200×1100 |

Elements:

- **Title** `<Name> [<device>]`, for example "Температура на улице [DS18B20]" ("Outdoor temperature [DS18B20]"); the subtitle is the period
  (dates in local time).
- **Data** is a blue curve.
- **Legend:** "Среднее: …" ("Mean: …", a red horizontal line), "Минимум: …" ("Minimum: …", turquoise), "Максимум: …" ("Maximum: …", orange).
  The values are calculated the same way as in weather-reporter (arithmetic mean over the records), so the numbers
  on the image and in the text report agree (to within ±0.01).
- **X axis** is real time. The ticks are "nice" and no more frequent than they fit: every 2 hours for a day,
  days with the date on a second line for a week and a month.
- **Y axis** uses "round" steps (0.2, 0.5, 1, 2 …). Each sensor has a minimum scale span so that
  noise does not look like a trend: 2 °C for temperatures and pressure, 10 % for humidity (humidity is limited to
  the range 0…100 %). Labels: "Температура, °C" ("Temperature, °C"), "Атмосферное давление, мм рт. ст." ("Atmospheric pressure, mmHg"), "Влажность воздуха, %" ("Air humidity, %").
- **Data gaps.** If the interval between adjacent records is more than 600 s (`GAP_SEC`), the line is broken and the gap
  is filled with light grey. The same applies at the start and end of the period: if the data begins later than the start of the period,
  an empty area is left on the left, filled with grey. The station writes about every 120 s, so such gaps mean
  a real stop (for example, a power outage).
- **Decimation.** At most 4 points per pixel column (first, minimum, maximum, last): the picture
  is the same, with less work. The statistics (mean, minimum, maximum) are calculated over all records.

### Debug output `-v`

Three lines per sensor on stderr (the Russian text is "image", "plot area", "Y axis", "step", "X ticks", "Y ticks"):

```
DS18B20_temp: изображение 1600x800, область графика 81.90 95.30 1586.00 759.00, ось Y -5.24..-0.760018 шаг 0.5
DS18B20_temp: метки X (12): 1794862800=00:00 1794870000=02:00 …
DS18B20_temp: метки Y (9): -5.0 -4.5 … -1.0
```

The plot area is `x0 y0 x1 y1` in pixels; the tests use it to check the PNG pixels.

## Workday mode and the settings file

Start of the working day = today at `workday_start`; if that time has not yet come, yesterday at the same time.
It works the same way as in weather-reporter. The parameter is read from the `[general]` section:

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

The `"Sensors data"` table in `/weather_fs/weather_data.db`; the program reads `Timestamp` (Epoch, seconds)
and the four sensor columns. The station writes a record about once every 120 s (about 720 per day). Values that are
`NULL`, text, infinity, or have an absolute value greater than 1e300 are skipped for each sensor separately.
The period boundaries are included (`Timestamp BETWEEN start AND end`). The database is opened with
`SQLITE_OPEN_READONLY` and a `busy_timeout` of 10 s, so it is safe to run the program in parallel with the
station and other programs; it never creates or modifies the database. Pressure is stored in the database
directly in mmHg.

## Using it from scripts and programs

```python
import subprocess

p = subprocess.run(["/usr/local/bin/weather-plot", "all", "24h", "-O", "/tmp/plots"],
                   capture_output=True, text=True, timeout=120)
if p.returncode == 2:
    raise ValueError(p.stderr.strip())     # argument error (the caller's fault)
if p.returncode == 1:
    # either no data ("нет данных" in stderr, Russian for "no data") or a database/write error
    print("no charts:", p.stderr.strip())
```

- Pass the arguments as a list (no shell), set a timeout, and open the PNG only after exit code 0.
- Create the output directory in advance (`mkdir -p`).
- A whole day for a past date is easiest to build with the `day` mode rather than by computing the boundaries.
- To check the image, open the PNG in a viewer; on the Pi, measure the speed with: `time weather-plot all 24h -O <directory>`.

## Who calls weather-plot

| Program | How it uses it |
| --- | --- |
| `weather-archive-daily` | daily at 23:59:55: `weather-plot all day <date> <DB> -O /weather_station_plot_archive/<date>` |
| `weather-archive-check` | after the server boots, creates a missed archive for yesterday (via `weather-archive-daily`) |

The PNG file names and exit codes must not be changed without agreement: these programs and weather-mail depend on them
(it serves the ready-made files from the archive).

## Tests

`make test` runs 44 tests: 36 earlier ones and 8 for the `workday` mode. They check the statistics arithmetic, data
gaps, plot area, axis ticks, sizes, argument parsing, database locking and atomic writing;
pixel checks go through a custom PNG decoder (no external libraries). A run on the Orange Pi
takes about 155 seconds (a single one-year period takes about 49 s). After any code change, run
`make test`.

## Limitations

- The sensors are defined by the `SENSORS[]` array in the code; a new sensor requires changes to the program and the tests.
- The constant `GAP_SEC = 600` (line break) is hard-coded; if the station's polling period changes, it must be
  changed (as must `STATION_CYCLE_SEC` in weather-reporter).
- Dates and day boundaries use the system's local time; on a machine set to UTC the days will be shifted, and on a day
  with a clock change the length is not 24 h.
- An empty period is code 1 and no file is created.
- PNG only, Russian only, DejaVu Sans font.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
