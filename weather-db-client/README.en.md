[Русский](README.md) · **English**

# weather-db-client — a copy of the weather station database by mail

A client for the technical `get-weather-db` command of [weather-mail](../weather-mail/README.en.md): it requests a copy of
the database from the station by mail, verifies the received file and saves it. It is meant for other projects that need a fresh
database but have no (or do not want) direct access to the station server.

## What this is for

weather-mail can send a **copy of the weather station database** by mail (`/weather_fs/weather_data.db`, table `"Sensors data"`). This is a technical channel for other projects: they need a fresh database but have no access to the station server (or do not want it). The project sends a message with the command and a couple of minutes later receives a reply with the database file.

The command has been in weather-mail since version **1.1.0**. A ready-made Python client is `get_weather_db.py` (this directory).

## How it works

```
project ──mail "get-weather-db a12zF9"──► weather-mail mailbox ──► station server
project ◄──mail "a12zF9 21.11.2026 08:27:12" + weather_data_a12zF9.db── weather-mail mailbox
```

Every `poll_interval` seconds (60 by default) weather-mail logs in to its mailbox, takes a message from an allowed address, makes a **consistent copy of the database** (the SQLite backup mechanism: copying is safe while the station is writing) and replies to the sender's address. The source database is not modified.

## Protocol (what you can rely on)

**Request.** A message to the weather-mail mailbox address.

- The command `get-weather-db <ID>` goes in the message **subject** (or the first line of the body). The command is case-insensitive.
- `<ID>` is a unique request code: **exactly 6 characters, Latin letters and digits** (`a12zF9`). The code is invented by the **sender** (randomly, `secrets`); weather-mail only returns it as received, with the same case.
- The command takes precedence over everything else: dates and ordinary commands (`1`…`7`) in the same message are ignored.
- The message must be ordinary: **without** the headers `Auto-Submitted` and `Precedence: bulk/junk/list` — weather-mail silently deletes such messages.

**Successful reply.**

- Subject: `Weather-DB <ID>`.
- Body (one line): `<ID> ДД.ММ.ГГГГ ЧЧ:ММ:СС` (i.e. `<ID> DD.MM.YYYY HH:MM:SS`) — the copy creation time, **the server's local time** (Europe/Moscow), without a time zone. Example: `a12zF9 21.11.2026 08:27:12`.
- Exactly one attachment: `weather_data_<ID>.db` (type `application/x-sqlite3`) — a SQLite file.
- Nothing else is in the message: no instructions, no current weather.
- Headers: `In-Reply-To` and `References` = the `Message-ID` of the request, `Auto-Submitted: auto-replied`.

**Error reply** (no attachment):

| Reply text | Cause |
|---|---|
| `<ID> ОШИБКА: не удалось создать копию базы данных` (`<ID> ERROR: failed to create a database copy`) | no database, corrupted file, no access |
| `<ID> ОШИБКА: база данных занята, копию создать не удалось` (`<ID> ERROR: the database is busy, the copy could not be created`) | the station held the lock for longer than ~30 s |
| `<ID> ОШИБКА: копия базы данных (N МБ) больше допустимого размера вложения (M МБ)` (`<ID> ERROR: the database copy (N MB) is larger than the allowed attachment size (M MB)`) | the copy could not be fitted into `max_attachment_mb` even after truncation (practically never happens) |
| `<ID> ОШИБКА: не удалось создать временный каталог` (failed to create a temporary directory) / `…прочитать копию…` (…read the copy…) | a problem with `tmp_dir` on the server |

The subject of an error reply is also `Weather-DB <ID>`.

**Invalid command** (ID missing, not 6 characters, or not Latin letters/digits): subject `Weather-DB`, body `Неверная команда. Формат: get-weather-db <код из 6 латинских букв и цифр>` ("Invalid command. Format: get-weather-db <code of 6 Latin letters and digits>"). There is no ID in such a reply — it can be matched to the request only by `In-Reply-To`.

**Silence** is also a reply: a message not from a whitelisted address, an automatic one, older than 6 hours (`max_age_hours`) or over the reply limit (10 per minute per address) is deleted without a reply.

## What a project needs for this to work

1. **Its own mailbox** (SMTP for sending, IMAP for reading). For Gmail — an app password (not the account password) and two-step verification enabled.
2. **This mailbox's address on the whitelist** on the station server: `/etc/email-whitelist.conf` (one address per line). The whitelist is reread on every poll; no restart is needed. The request is sent from this address, and the reply comes back to it. The address of the weather-mail mailbox itself must not be on the whitelist (it deletes messages from itself).
3. **The weather-mail mailbox address** (whom to write to) — ask the owner; do not record it in the repository (and do not commit `client.ini`).
4. Know that weather-mail is running: `systemctl status weather-mail` on the station server.

## Option 1: the ready-made `get_weather_db.py` client

Python 3 standard library only.

```bash
cd weather-db-client          # directory in the cloned repository
cp client.ini.example client.ini && chmod 600 client.ini     # fill in
./get_weather_db.py -c client.ini -o /srv/project/weather_data.db
# 4qX9Zb 21.11.2026 08:27:12: копия сохранена в /srv/project/weather_data.db (записей: 41234)
# (i.e. "copy saved to /srv/project/weather_data.db (records: 41234)")
```

`client.ini` settings: `[client] weather_address`; `[smtp] host, security (ssl|starttls|none), port, username, password, from_address`; `[imap] host, security, port, username, password, folder`. For Gmail, spaces in the app password may be left in.

Options: `--timeout 300` (how long to wait for the reply), `--poll 15` (how often to check the mailbox), `--delete-reply` (delete the reply message after receiving it — useful for regular requests, otherwise the mailbox fills up).

What the client does: generates an ID → sends the request → every `--poll` seconds looks in IMAP for a message with the subject `Weather-DB <ID>` **from the weather-mail address** → parses the body (success or `ОШИБКА`, i.e. "ERROR") → saves the attachment to a temporary file next to the target → **verifies** it (`PRAGMA integrity_check`, presence of the table `"Sensors data"`) → atomically renames it to the final name. On failure no final file appears, and the old one is left untouched.

Exit code: `0` — the copy was received and verified; `1` — error (text in stderr: an `ОШИБКА` reply, timeout, attachment is not SQLite, mail failure); `2` — invalid arguments.

**From your own code:**

```python
import configparser, get_weather_db as gd
cp = configparser.ConfigParser(interpolation=None); cp.read("client.ini", encoding="utf-8")
request_id, created, rows = gd.request_db(cp, "/srv/project/weather_data.db",
                                          timeout=300, poll=15, delete_reply=True)
```

The exception `gd.DbRequestError` is an expected failure (the text is human-readable); `OSError`, `smtplib.SMTPException`, `imaplib.IMAP4.error` — a communication failure.

**Regular runs** (once a day at 03:10: an example systemd timer `OnCalendar=*-*-* 03:10:00` with `Type=oneshot` and the command above, or cron `10 3 * * * …`). There is no need to request a copy more often than once every few minutes: each request is a full database file, and the database only grows.

## Option 2: manually

1. Pick an ID (6 characters, Latin letters and digits), for example `a12zF9`.
2. From an allowed address, send a message to the weather-mail mailbox with the subject `get-weather-db a12zF9` and any body.
3. After 1–3 minutes, find the message `Weather-DB a12zF9` in your mailbox and save the attachment `weather_data_a12zF9.db`.

## Timing and sizes

- Reply delay: up to `poll_interval` (60 s) + mail delivery. Usually 1–3 minutes; when there are connectivity failures weather-mail polls less often (up to 2 minutes between attempts). Wait **at least 5 minutes** before considering a request lost.
- Size: the database grows by roughly 70–100 KB per day (≈720 records). The attachment is no larger than `max_attachment_mb` (20 MB by default; Gmail does not accept messages larger than 25 MB including ~+33% encoding, so there is no point raising the limit above ~18 MB). **If the database is larger than the limit, only the newest records go into the copy** (to about 97% of the limit), and the original is not changed.  The message itself does not change: it carries no indication of truncation (the server log says `копия базы усечена до K из N записей`, i.e. "database copy truncated to K of N records"). 20 MB is on the order of 700 days of data.
- The copy creation time in the reply is the moment copying finished, not the time of the station's last record.

## What to do with the copy

- It is an ordinary SQLite file, independent of the original. Table `"Sensors data"`: `ID`, `Timestamp` (Epoch, seconds), `DS18B20_temp` (outdoor, °C), `BMP280_press` (pressure, **mmHg**), `HTU21D_hum` (humidity, %), `BMP280_temp`, `HTU21D_temp`, `BMP280_HTU21D_avg_temp` (indoor, °C). A record is written about every 120 s.
- Check data freshness separately: `SELECT MAX("Timestamp") FROM "Sensors data"` — if the station was not working, the copy will be "fresh" by creation time but contain stale data.
- Reports and plots can be built from the copy with the weather-reporter and weather-plot programs by giving the path to the copy instead of the default database (`weather-reporter 24h /srv/project/weather_data.db /tmp/r.txt`; `weather-plot all 24h /srv/project/weather_data.db -O /tmp/plots`). Details are in the READMEs of [weather-reporter](../weather-reporter/README.en.md) and [weather-plot](../weather-plot/README.en.md).
- Do not open the copy for writing in the place from which other programs read it: update the file as a whole through an atomic replacement (as the client does).

## Diagnostics

| Symptom | Likely cause and what to do |
|---|---|
| No reply, the client ended with a timeout | the address is not on the whitelist; the request has `Auto-Submitted`; weather-mail is not running (`systemctl status weather-mail`, `journalctl -u weather-mail -n 50`); the message went to spam; a connectivity failure on the weather-mail side (the log shows `ошибка цикла опроса`, i.e. "polling cycle error") |
| A `Weather-DB` reply without an ID | the ID is not 6 characters or contains non-Latin characters/non-digits |
| `ОШИБКА: … занята` (ERROR: … busy) | the station held the database for a long time; retry in a minute |
| `ОШИБКА: … больше допустимого размера` (ERROR: … larger than the allowed size) | increase `max_attachment_mb` in `/etc/weather-mail.conf` (and run `systemctl reload weather-mail`) |
| Client: "неожиданный текст ответа" ("unexpected reply text") | a message with the same subject but a different format arrived — an incompatible weather-mail version (1.1.0+ is required) |
| Client: "не база погодной станции" ("not a weather station database") | the attachment is corrupted or was altered by the mail system; retry |
| Many replies lost in a short time | the limit of 10 replies per minute per address |

## Security

- Anyone who can send a message **from a whitelisted address** (and forging "From" is not hard) will receive the weather database. The data is not secret, but still keep the whitelist restricted and do not add other people's addresses to it.
- The ID is not a password: it is only used to match a reply to a request.
- `client.ini` contains the mail password: mode 600, do not add it to the repository.
- The reply contains no passwords or server paths, apart from a general description of the error.

## What not to do

* Do not change the weather-mail reply format without need — clients depend on it.
* Do not generate IDs on the weather-mail side: only the requester creates it.
* Do not send requests with automatic-message headers (`Auto-Submitted`, `Precedence: bulk`).

## Contents and tests

- `get_weather_db.py` is the client, `client.ini.example` is a sample configuration.
- The server-side command is implemented in `weather-mail.py` (`parse_db_request`, `make_db_copy`, `build_db_reply`);
  its tests are `../weather-mail/tests/test_get_weather_db.py`.
- `tests/test_client.py` (7 tests) checks the client against the real weather-mail code in memory, without a network.
  Run: `python3 tests/test_client.py`. The tests expect the `../weather-mail` directory to be alongside
  (as in this repository); otherwise they are skipped.
- Check with real mail manually: send `get-weather-db a12zF9` and wait for the reply.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
