[Русский](APP_ARCHITECTURE.md) · **English**

# App architecture

Package `ru.weatherstation.app`, sources in `weather-app/app/src/main/java/ru/weatherstation/app/` (~4350 lines of Kotlin).
There are no third-party libraries: networking, TLS, SMTP/IMAP, MIME, SQLite and charts are written on top of the standard Android APIs.
The UI is built programmatically (no XML layouts); the colors are a light/dark palette matching the web interface.

## 1. Modules

| File | Purpose |
|---|---|
| `Prefs.kt` | All settings and service state (`SharedPreferences`): server address, mail, intervals, `lastUpdate`, `lastSource`, `lastVerifyMs`, `lastMailEndMs`, `pendingId`, `pendingSentMs`, `staleIds`. |
| `Secrets.kt` | Encryption of the mail password (Android Keystore, AES-GCM; the key is recreated on failure). |
| `Fmt.kt` | Formatting of numbers (comma, 2 decimal places), time, averaging sizes. |
| `Proto.kt` | Parsing of the binary `WBR1` page (65-byte records, CRC32) and of the `/v1/info` and `/v1/digest` responses. |
| `Db.kt` | `WeatherDb`: the local SQLite database (`weather.db`), row insertion/deletion, block checksums. |
| `Queries.kt` | Queries for the cards, statistics and charts, choice of the averaging size (`pickBucket`). |
| `Forecast.kt` | Forecast based on the pressure trend. |
| `Lan.kt` | `LanClient`: the `weather-base` HTTP client, address validation (`hostProblem` — local addresses only). |
| `Net.kt` | Detection of the network type (Wi-Fi/Ethernet/mobile, metered or not, whether there is Internet). |
| `Sync.kt` | Synchronization over the network (`Sync.lan`) and merging of a database file (`Sync.mergeFile`). |
| `Tls.kt` | TLS sockets with host name verification, line-based I/O (`LineIo`). |
| `Smtp.kt`, `Imap.kt`, `Mime.kt` | Minimal SMTP and IMAP clients, MIME message parsing. |
| `MailRequest.kt` | The whole cycle of requesting the database by e-mail. |
| `Updater.kt` | The single update entry point (button, automatic update, background). |
| `UpdateJob.kt` | `UpdateJobService` and `JobSetup` (JobScheduler). |
| `Ui.kt`, `ChartView.kt` | UI construction, `Canvas` charts, `ChartStore` (passes series to the full-screen chart). |
| `MainActivity.kt`, `FullChartActivity.kt`, `SettingsActivity.kt` | Screens. |

## 2. Server protocol (brief; in full — [`weather-base/PROTOCOL.en.md`](../../weather-base/PROTOCOL.en.md))

HTTP/1.1, port 8753, read-only:

* `GET /v1/info` — version, row count, minimum/maximum ID, pressure units, block size.
* `GET /v1/rows?after=<id>&upto=<id>&limit=<n>&fmt=bin|tsv` — a page of rows; binary format `WBR1`,
  65 bytes per record, page CRC32.
* `GET /v1/digest[?verify=1]` — a CRC32 for each block of 1024 IDs (to detect changes
  in the already downloaded part).
* `GET /healthz` — service health check.

## 3. Update over the network (`Sync.lan`)

1. `/v1/info`. If there is no server (connection timeout 1.5 s) — the LAN is unavailable.
2. If the local maximum ID is greater than the server's, the extra rows are deleted (the database on the server was
   recreated/truncated).
3. Download, page by page, of the rows with an ID greater than the local maximum.
4. **Verification** (digest): performed forcibly, once every 24 hours, or if the row count does not match.
   Blocks with a mismatching CRC are re-downloaded entirely; the "tail" beyond the server maximum is deleted.

Only data that actually differs is written to the local database — this spares the phone's flash memory.

## 4. Unified update (`Updater`)

```
refresh(force)
 ├─ server found (probe /v1/info) ──► Sync.lan; on success the wait for the e-mail reply is cancelled,
 │                                      the request ID goes to the unneeded list
 └─ no server, Internet available, e-mail configured ──► updateByMail
```

Rules for the e-mail update:

* An automatic request is skipped on a mobile/metered network unless `mailAutoMobile` is enabled.
* Automatic requests are sent no more often than every `mailRealtimeMin` minutes (counted from `lastMailEndMs`, i.e. the end of
  the previous exchange).
* If there is a sent request that has not expired (`mailTimeoutMin`), the app keeps waiting for it
  instead of sending a new one.
* A forced update (⟳) forgets the pending request (its ID goes to the unneeded list) and sends a new one;
  if a wait is already in progress in this process, it does nothing.
* Automatic update while the app is open: every 30 s a LAN check; e-mail — on every 4th tick if the LAN
  is absent, subject to the time restriction.
* The background job calls `Updater.refreshBlocking(false)`, also waiting for the e-mail thread.

### E-mail exchange (`MailRequest`)

1. A `get-weather-db <ID>` message is sent via SMTP; the ID is 6 random characters `A-Za-z0-9`.
   `pendingId`/`pendingSentMs` are saved immediately to survive a process restart.
2. Every `mailPollSec` seconds the reply is looked for: via IMAP `UID SEARCH OR SUBJECT id TEXT id`, and the result
   is filtered by subject (contains the ID and "weather-db"). If the search returned 0 (Yandex's index lags) —
   a fallback path: read the Subject headers of the last 50 messages.
3. The reply: subject `Weather-DB <ID>`, a body line `<ID> ДД.ММ.ГГГГ ЧЧ:ММ:СС` (i.e. DD.MM.YYYY HH:MM:SS; the server time, time zone
   from the settings), an attachment `weather_data_<ID>.db` (up to 20 MB). If the body contains `<ID> ОШИБКА: …` (ERROR: …) —
   the error is shown to the user.
4. The attachment is downloaded to a temporary file and checked: it is SQLite, the required table exists, `quick_check`.
5. `Sync.mergeFile`: the source's rows are accepted up to its maximum ID, newer local rows
   are kept. `lastUpdate` only moves forward.
6. The messages are deleted: `UID STORE \Deleted` + `UID EXPUNGE` (with UIDPLUS; otherwise a plain `EXPUNGE` only if
   there are no foreign flagged messages) — in INBOX and in the "Sent" folder (found by the `\Sent` flag).
7. A request with no reply within `mailTimeoutMin` is cancelled. Its ID goes to the **unneeded list**:
   up to 20 entries, kept for 7 hours; when suitable Internet is available (not mobile/metered), once every 10 minutes
   the mailbox is cleaned of messages with these codes. The button in the settings clears the list.

The server ignores requests older than 6 hours; every reply contains the whole database — which is why on a mobile network
automatic requests are off by default. There is no database size limit.

## 5. Background work

`JobScheduler`, job 1001: periodic (30 min by default, minimum 15), network `UNMETERED`, battery
not low, persisted across reboot (`RECEIVE_BOOT_COMPLETED`). The system chooses
the start time itself; on Xiaomi shells without lifting the restrictions the background runs less often or not at all.
`UpdateJobService` runs `Updater.refreshBlocking(false)` on a worker thread and finishes the job
after the exchange ends.

## 6. UI and data

* The "now" cards: the last record; it is considered stale when older than 330 s.
* Statistics: minimum/average/maximum and the number of measurements over a period; ranges — day, 1 h, 24 h, 7 and 31 days,
  a custom period.
* Charts: `pickBucket` limits the number of points (800); when the step is below the threshold (150 s) raw points are drawn,
  otherwise "round" averaging intervals from 5 minutes to a day are used; the min–max range is shown.
  Gaps in the data are not joined.
* Forecast: the pressure change over 3 hours; thresholds of ±0.3 / 1.0 / 2.5 mmHg per 3 h and pressure levels
  of 748 / 762 / 765 mmHg; requires at least 8 points over ≥ 2 hours and fresh data (no older than 15 minutes).
* Pressure units: per the server, mmHg, hPa, Pa, or auto-detect (factor 0.750062).

## 7. Threads and state

* Network and mail operations run on worker threads; the result is passed to the UI via `Handler`.
* The local database instance is shared; writes are synchronized (one merge at a time).
* The update state (whether a wait is in progress, the current ID) is kept in `Updater` and in `Prefs` to survive
  `Activity` recreation.

## 8. Security

* Only the `INTERNET`, `ACCESS_NETWORK_STATE`, `RECEIVE_BOOT_COMPLETED` permissions.
* The mail password is AES-GCM under an Android Keystore key (`Secrets`); it does not end up in logs or backups
  (`allowBackup=false`).
* TLS with host name verification (`endpointIdentificationAlgorithm="HTTPS"`).
* Plain HTTP — only to private addresses (`LanClient.hostProblem`); `usesCleartextTraffic=true` in the manifest
  is required for this, and the restriction is enforced by the code.
* The app deletes from the mailbox only messages with the station's subject and the codes of its own requests.

## 9. Known limitations

* The e-mail reply contains the whole database: noticeable traffic and time; the database size is not limited.
* Background work on Android depends on the manufacturer's shell; the exact interval is not guaranteed.
* The message protocol is designed for the specific `weather-mail` server service.
* The app has no automated tests: the code was verified by compilation and on real devices;
  `weather-base` has tests (`make test`).
* Background operation on other people's Wi-Fi networks has not been tested yet.
