[Русский](README.md) · **English**

# weather-mail 1.2.1

A mail interface to the weather station (Orange Pi Zero 2, Ubuntu 24.04 arm64). A Python 3 program
(standard library only) that runs as a systemd service. Once a minute it logs in to the mailbox
(IMAP), reads incoming messages, replies to commands from whitelisted senders (SMTP) and deletes the
processed messages. By mail you can get the current weather, statistics for a period, the archive for a
date and (with a technical command) a copy of the database.

Replies are in Russian. Times are the server's local time (Europe/Moscow).

## Contents

1. [Quick start](#quick-start)
2. [User commands](#user-commands)
3. [Technical commands: get-weather-db](#technical-commands-get-weather-db)
4. [How a message is processed](#how-a-message-is-processed)
5. [Security](#security)
6. [weather-mail.conf settings](#weather-mailconf-settings)
7. [Whitelist](#whitelist)
8. [Program command line](#program-command-line)
9. [systemd service](#systemd-service)
10. [Connecting Gmail](#connecting-gmail)
11. [Operation and diagnostics](#operation-and-diagnostics)
12. [Interaction with other programs](#interaction-with-other-programs)
13. [Installation and tests](#installation-and-tests)
14. [Limitations](#limitations)

## Quick start

```bash
sudo make install                              # program, service, configs (existing ones are not overwritten)
sudo nano /etc/weather-mail.conf               # mail: provider, username, password
sudo nano /etc/email-whitelist.conf            # allowed addresses
weather-mail --check-config                    # check the settings
weather-mail --test-mail                       # check IMAP and SMTP login (no messages are sent)
sudo systemctl start weather-mail
journalctl -u weather-mail -f
```

`weather-reporter` (for statistics) must be installed, and the archives (for date requests) must be running.

## User commands

The user writes a message to the weather-mail mailbox address. The command can be given in the **subject** or
at the **start of the body**; the subject is parsed first, then the body. The command is determined by the first
significant character (leading spaces, line breaks and invisible characters are skipped).

| Command | Reply |
| --- | --- |
| `1` | current weather |
| `2` | current weather + report for the last hour |
| `3` | + report for the last 24 hours |
| `4` | + report since the start of the current day |
| `5` | + report since the start of the working day (`workday_start`, 06:00 by default) |
| `6` | + report for the last 7 days |
| `7` | + report for the last month (31 days) |
| `ДД.ММ.ГГГГ` or `ГГГГ-ММ-ДД` (i.e. `DD.MM.YYYY` or `YYYY-MM-DD`) | archive for the given date: a text report and 4 plots |
| anything else | treated as command 1 (the reply states that the command was not recognised) |

- A **date** in the subject or body can appear anywhere (for example, "Архив за 15.11.2026" ("Archive for
  15.11.2026")). If the message contains a date, the other commands are ignored. If there are several dates, the
  first one is processed. A nonexistent date (30.02.2026) produces the message "дата некорректна" ("the date is invalid").
- Reply subject: `Weather-Mail` (commands 1–7), `Weather-Archive` (date archive).
- Quoted earlier correspondence, signatures and forwarded parts are discarded (lines starting with `>`, `--`,
  "... wrote:", "Исходное сообщение" ("Original message"), etc.), so that a reply to our reply does not trigger a new command.
  Dates in our replies are written in words ("8 ноября 2026" ("8 November 2026")) for the same reason.
- A message in HTML format is parsed as text.

### Reply to commands 1–7

The message contains (key lines are in bold):

1. "Запрошено: …" ("Requested: …") and the time the message was processed;
2. a "Текущая погода" ("Current weather") block: outdoor temperature, pressure (mmHg), humidity, indoor temperature,
   time of the last record; if the record is older than `stale_minutes`, a warning "данные
   устарели … станция не работает" ("data is stale … the station is not working"); if the database could not be read or is empty, the corresponding message;
3. for commands 2–7: an attachment `weather_stats_<mode>.txt` (the simple weather-reporter report) or the line
   "Не удалось сформировать отчёт со статистикой: <причина>" ("Failed to generate the statistics report: <reason>") (program missing, timeout, error, report
   larger than `max_attachment_mb`);
4. a short guide to the commands.

### Reply to a date

Attachments (if the files exist in the archive): `weather_ГГГГ-ММ-ДД.txt` (i.e. `weather_YYYY-MM-DD.txt`) and four plots
`temperature_ds18b20_ГГГГ-ММ-ДД.png`, `pressure_bmp280_…`, `humidity_htu21d_…`, `temperature_bmp280_htu21d_…`.
The files are taken from `archive_dir` and `plot_archive_dir` (filled by weather-archive-daily). If there is not a single file,
"В архиве отсутствуют запрошенные данные" ("The requested data is missing from the archive"). Files that did not fit into `max_attachment_mb` are listed as
"Не отправлено из-за ограничения размера" ("Not sent due to the size limit").

## Technical commands: get-weather-db

This command is **not shown in the guide** sent to users: it is used by programs (see the instructions
"Getting a database copy by mail" and the `get_weather_db.py` client).

```
get-weather-db <ID>
```

`<ID>` is a request code of 6 Latin letters and digits (for example `a12zF9`). weather-mail does **not** invent it;
it returns it as received. The command goes in the subject or the first line of the body; it is checked before
all other commands and dates.

| Situation | Reply subject | Body | Attachment |
| --- | --- | --- | --- |
| success | `Weather-DB <ID>` | `<ID> ДД.ММ.ГГГГ ЧЧ:ММ:СС` (i.e. `<ID> DD.MM.YYYY HH:MM:SS`; the copy creation time) | `weather_data_<ID>.db` (`application/x-sqlite3`) |
| error | `Weather-DB <ID>` | `<ID> ОШИБКА: <причина>` (`<ID> ERROR: <reason>`) | none |
| ID missing or invalid | `Weather-DB` | `Неверная команда. Формат: get-weather-db <код из 6 латинских букв и цифр>` ("Invalid command. Format: get-weather-db <code of 6 Latin letters and digits>") | none |

The reply contains **no** guide, current weather or other content of ordinary replies: only the code, the time
and the copy.

- **How the copy is made.** Through the SQLite backup API from a read-only connection: the copy is consistent even
  if the station is writing to the database at that moment. The original is not modified. Waiting for the database lock is up to 10 s,
  the total wait for the copy is up to 30 s (otherwise the error "база данных занята, копию создать не удалось" ("the database is busy, the copy could not be created")), so that
  a stuck station write does not hang the service.
- **Size.** If the copy is larger than `max_attachment_mb` (20 MB by default), only the newest
  records go into the **copy**, so that the file is about 97% of the limit (old records are cut off, then `VACUUM`).
  The original is not changed. The message carries no indication of truncation (it is a single line); the fact is written to the log:
  `копия базы усечена до K из N записей` (database copy truncated to K of N records). If even truncation does not help, the error "копия базы данных
  (N МБ) больше допустимого размера вложения" ("the database copy (N MB) is larger than the allowed attachment size").
- **Practical ceiling.** Gmail accepts messages up to 25 MB including base64 encoding (+33%), so
  the attachment can be no more than ~18 MB. There is no point raising `max_attachment_mb` above that.
- **Memory.** The service is limited by `MemoryMax=256M`; peak memory when sending is roughly 5 times the attachment size.
- The same restrictions as for the other commands apply: whitelist, replies-per-minute limit, message age.

## How a message is processed

Each cycle (once per `poll_interval`, 60 s by default):

1. the whitelist is read (a read error skips the cycle), and the IMAP connection is made (on a dropped connection,
   quick retries `connect_retries`);
2. all non-deleted messages in the mailbox are selected (no more than `max_messages_per_cycle`);
3. for each message, its fate is decided from the headers. **Deleted without a reply:** the sender is not on the
   whitelist; a message from the program itself; a message older than `max_age_hours` (6 h by default); an automatic message
   (`Auto-Submitted` other than `no`, `Precedence: bulk/junk/list`); the replies-per-minute limit is exceeded. Duplicates
   (the same `Message-ID` that has already been answered) are deleted without a second reply;
4. otherwise the body is downloaded (if the message is no larger than `max_message_kb`, 1 MB by default), and a reply is built and
   sent (with `In-Reply-To`, `References`, `Auto-Submitted: auto-replied`);
5. after successful sending the message is deleted (`trash` — to the Trash folder, `expunge` — permanently).

If the reply **could not be sent** (SMTP failure), the message stays in the mailbox and is processed in the next
cycle. If the address is rejected by the mail server, the message is deleted. When polling fails, the pause grows
(×2 for each failure, up to a maximum of 2 minutes).

## Security

- It replies only to addresses on the whitelist; other messages are deleted without a reply. The sender address in a
  message can be forged, so this protects against stray messages, not against a targeted attack: do not
  keep other people's addresses in the list, and use a dedicated mailbox with an app password.
- Protection against mail loops: automatic messages and the program's own are ignored, the `Auto-Submitted` header is set in replies,
  and the `rate_limit_per_minute` limit applies per address.
- The password is stored in `/etc/weather-mail.conf` with mode 600 (owner root); `%` in the password is allowed.
- Service hardening: `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=full`, `ProtectHome`, `MemoryMax=256M`.
- The database is opened read-only, so user commands cannot modify it. weather-reporter is launched
  with an argument list, without a shell.
- Configuration contents and passwords cannot be obtained by mail.

## weather-mail.conf settings

The file `/etc/weather-mail.conf` (or `-c`), INI format. Comments only on separate lines. After
changes: `systemctl reload weather-mail` (SIGHUP; on error the old configuration is kept).
A sample is in `weather-mail.conf.example`.

### [mail] section

| Parameter | Default | Meaning |
| --- | --- | --- |
| `provider` | `custom` | `gmail` or `custom`; for gmail the servers and deletion to Trash are configured automatically |
| `username` | (required) | the full mailbox address |
| `password` | (required) | password (for Gmail, an app password; spaces in it are allowed) |
| `imap_host` | `imap.gmail.com` for gmail | IMAP server |
| `imap_security` | `ssl` | `ssl` (port 993), `starttls` or `none` (port 143) |
| `imap_port` | by security | IMAP port |
| `imap_folder` | `INBOX` | inbox folder |
| `smtp_host` | `smtp.gmail.com` for gmail | SMTP server |
| `smtp_security` | `ssl` | `ssl` (465), `starttls` (587), `none` (25) |
| `smtp_port` | by security | SMTP port |
| `smtp_username`, `smtp_password` | same as IMAP | if SMTP uses a different login and password |
| `from_address` | = `username` | sender address of replies |
| `from_name` | `Weather Mail` | sender name |
| `delete_mode` | `trash` for gmail, otherwise `expunge` | how to delete processed messages |
| `trash_folder` | auto-detected | name of the Trash folder (for example `[Gmail]/Trash`) |

### [general] section

| Parameter | Default | Meaning |
| --- | --- | --- |
| `whitelist_file` | (required) | whitelist file |
| `poll_interval` | 60 | polling period, s (5…3600) |
| `max_age_hours` | 6 | older messages are deleted without a reply |
| `rate_limit_per_minute` | 10 | replies per minute to one address |
| `max_messages_per_cycle` | 100 | messages per poll |
| `max_message_kb` | 1024 | for messages larger than this, the body is not read and the command is taken from the subject only |
| `net_timeout` | 30 | network timeout, s (5…60) |
| `reporter_timeout` | 60 | weather-reporter timeout, s (5…120) |
| `ip_version` | `auto` | `4` — IPv4 only (if the server has no IPv6 access to the internet) |
| `connect_retries` | 2 | quick IMAP connection retries within a poll (0…5) |
| `max_attachment_mb` | 20 | attachment size limit: report, archive, database copy |
| `db_path` | `/weather_fs/weather_data.db` | database |
| `reporter_path` | `/usr/local/bin/weather-reporter` | statistics program |
| `tmp_dir` | `/tmp` | directory for temporary files |
| `archive_dir` | `/weather_station_archive` | archive of text reports |
| `plot_archive_dir` | `/weather_station_plot_archive` | archive of plots |
| `workday_start` | `06:00` | start of the working day for command 5 (the same value is read by weather-reporter and weather-plot) |
| `stale_minutes` | 10 | how many minutes without records before warning about stale data |
| `pressure_unit` | `auto` | pressure units in the database: `auto`, `pa`, `hpa`, `mmhg` (auto: >20000 — Pa, >850 — hPa, otherwise mmHg) |
| `log_level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |

A configuration error at startup gives exit code 2 (the service is not restarted in that case).

## Whitelist

The file from `whitelist_file` (`/etc/email-whitelist.conf` by default): one address per line, case-insensitive,
empty lines and lines starting with `#` are ignored. The file is read on every poll: **no service restart
is needed**.

## Program command line

```
weather-mail [-c <file>] [--once] [--check-config] [--test-mail] [--version]
```

| Option | Action |
| --- | --- |
| `-c`, `--config` | settings file (`/etc/weather-mail.conf` by default) |
| `--once` | run one polling cycle and exit |
| `--check-config` | check the settings and exit |
| `--test-mail` | check IMAP and SMTP login (no messages are sent or deleted) |
| `--version` | version |

Signals: `SIGHUP` — reread the configuration, `SIGTERM`/`SIGINT` — graceful shutdown.
Exit codes: 0 — normal, 2 — configuration error.

## systemd service

`weather-mail.service`: `Type=notify` (the program itself sends `READY=1` and `WATCHDOG=1`), `WatchdogSec=300`
(a hung program is restarted), `Restart=on-failure`, `RestartSec=10`,
`RestartPreventExitStatus=2`, `ExecReload` — SIGHUP, depends on `network-online.target` and the `/weather_fs` directory.
To run as a non-root user, set `User=`/`Group=` with read access to the database and archives.

```bash
systemctl status weather-mail          systemctl reload weather-mail
systemctl restart weather-mail         journalctl -u weather-mail -f
```

## Connecting Gmail

1. Create a **separate** mailbox for the program (not a personal one).
2. Enable two-step verification.
3. Create an app password at <https://myaccount.google.com/apppasswords> and put it in `password`
   (the regular password will not work).
4. Enable IMAP: Settings → Forwarding and POP/IMAP.
5. Check: `weather-mail --test-mail`.

## Operation and diagnostics

Log: `journalctl -u weather-mail`. Messages you may see in it (the log text is in Russian; an English gloss is given in parentheses):

| Message | Meaning |
| --- | --- |
| `ответ <адрес>: команда N` / `архив` / `get-weather-db …` (reply to <address>: command N / archive / get-weather-db …) | the message was processed |
| `удалено без ответа: не из белого списка - N, …` (deleted without a reply: not on the whitelist - N, …) | summary of skipped messages |
| `лимит N ответов в минуту для … исчерпан` (limit of N replies per minute for … exhausted) | the rate limit triggered |
| `ошибка цикла опроса (подряд: N)` (polling cycle error (consecutive: N)) | network/mail failure, polling becomes less frequent |
| `Gmail: нужен пароль приложения …` (Gmail: an app password is required …) | Gmail authentication problem |
| `не удалось отправить ответ … повтор в следующем цикле` (failed to send the reply … retry in the next cycle) | SMTP failure, the message stayed in the mailbox |
| `weather-reporter: код N: …` / `превышено время ожидания` (weather-reporter: code N: … / timeout exceeded) | statistics could not be produced |
| `копия базы данных …: база занята дольше 30 с` (database copy …: database busy for more than 30 s) | the station is holding the database for a long time |
| `копия базы усечена до K из N записей` (database copy truncated to K of N records) | the database is larger than the attachment limit |
| `конфигурация перечитана` / `не перечитана` (configuration reloaded / not reloaded) | result of `reload` |

Typical problems:

| Symptom | What to check |
| --- | --- |
| no reply | `journalctl`, `weather-mail --test-mail`, the address is on the whitelist, the message is not older than `max_age_hours` |
| "Network is unreachable" | `ip_version = 4` |
| the reply arrives with a delay of up to a minute | this is the polling period `poll_interval` |
| no report in the reply | the `reporter_path` path, `journalctl` (weather-reporter exit code) |
| "В архиве отсутствуют запрошенные данные" ("The requested data is missing from the archive") | no files for the date: weather-archive-daily / weather-archive-check |
| data is stale | the station is not writing to the database (check the station) |
| temporary files need to be removed | at startup the service removes the `/tmp/weather-mail-*` directories itself after a crash |

## Interaction with other programs

| Program | How it is related |
| --- | --- |
| weather-reporter | launched for commands 2–7: `<reporter_path> <mode> [--config <file>] <db_path> <file>`; simple report, timeout `reporter_timeout` |
| weather-archive-daily, weather-archive-check | fill `archive_dir` and `plot_archive_dir`, from which the date reply is taken |
| weather-plot | not called itself; plots are taken ready-made from the archive |
| get_weather_db.py | client of the technical command `get-weather-db` for other projects |

Command 5 passes weather-reporter the option `--config <weather-mail settings file>`, so that `workday_start`
is stored in one place.

## Installation and tests

```bash
sudo make install       # /usr/local/bin/weather-mail, service, configs in /etc (existing ones are kept)
make check              # syntax check
make test               # tests
sudo make uninstall     # remove the program and service (configs stay)
sudo make purge         # the same plus the configs
```

Makefile variables: `PREFIX` (`/usr/local`), `SYSCONFDIR` (`/etc`), `UNITDIR`, `DESTDIR`.

`make test` runs 30 tests (one may be skipped depending on the environment): the `get-weather-db` command
(parsing, reply, copy while the station is writing, a hung database, truncation to the limit, the original is not modified,
a full cycle through a fake IMAP/SMTP) and the failure when a temporary directory cannot be created. For the other
commands (1–7, archive) this archive has no automated tests.

## Limitations

- Polling happens once per `poll_interval`: there is no instant reply.
- One message — one command (for dates, the first date).
- Free text ("what's the weather?") is not understood: by default the program replies with the current weather.
- It accepts forwarded messages/HTML, but does not read attachments of incoming messages.
- The sender is verified by the address in the `From` header (no DKIM/SPF).
- A database copy larger than the limit is truncated (newest records only); the full database cannot be obtained by mail.
- All data comes from the database and archives; the program itself measures and stores nothing, except
  short-lived temporary files in `tmp_dir`.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
