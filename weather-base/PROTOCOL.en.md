[Русский](PROTOCOL.md) · **English**

# weather-base protocol (version 1)

The `weather-base` server listens on TCP port **8753** and responds over **HTTP/1.1** (`GET`/`HEAD` only).
HTTP was chosen because Android has it "out of the box" (`HttpURLConnection`), and it can be debugged
with plain `curl`. There is no authentication: the server is intended for the local network only.

All numbers in binary responses are **little-endian**. All responses carry `Content-Length`,
and the connection can be reused (keep-alive). Any error is an HTTP 4xx/5xx code and a body
`{"error":"..."}`; `503` means the database is temporarily unavailable (retry later).

The reference implementation of the client algorithm: `tests/wb_sync_client.py`.

## Data

The table `"Sensors data"` (`ID`, `Timestamp`, `DS18B20_temp`, `BMP280_press`, `HTU21D_hum`,
`BMP280_temp`, `HTU21D_temp`, `BMP280_HTU21D_avg_temp`) is transferred in full, all 8 columns,
so the local copy has the same schema as the server database (and the same form as the file
that arrives by e-mail). Records with `ID <= 0` are not transferred.

### Binary record (65 bytes)

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | NULL mask: bit *i* (0..5) — the *i*-th floating-point field is NULL; bit 6 — `Timestamp` is NULL |
| 1 | 8 | `ID` (int64) |
| 9 | 8 | `Timestamp` (int64, Unix time, s) |
| 17 | 8×6 | `DS18B20_temp`, `BMP280_press`, `HTU21D_hum`, `BMP280_temp`, `HTU21D_temp`, `BMP280_HTU21D_avg_temp` (IEEE 754 double; NULL → 0.0) |

## GET /v1/info

Cheap (cached by the modification time of the database file). Example:

```json
{"proto":1,"server":"weather-base 1.0.0","time":1795261635,"rows":1180,"min_id":1,
 "max_id":1180,"max_ts":1795242112,"chunk":1024,"pressure_unit":"mmhg"}
```

* `proto` — the protocol version (the client must check that it understands it);
* `time` — the server time (Unix, s);
* `rows`, `min_id`, `max_id`, `max_ts` — the number of records, the smallest/largest `ID`, the largest `Timestamp`
  (zeros for an empty database);
* `chunk` — the checksum block size (1024);
* `pressure_unit` — the units in which pressure is stored in the database: `mmhg`, `hpa`, `pa` or `auto`
  (`auto` — determine by magnitude, as the web interface does).

## GET /v1/rows

Records in ascending `ID` order.

| Parameter | Default | Meaning |
|---|---|---|
| `after` | 0 | only records with `ID > after` |
| `upto` | unlimited | only records with `ID <= upto` |
| `limit` | 20000 | maximum number of records (1…50000) |
| `fmt` | `bin` | `bin` — binary, `tsv` — text for debugging |

Body of `fmt=bin`:

```
"WBR1"            4 bytes
count             uint32 - number of records
flags             uint32 - bit 0: "more records exist" (fewer were returned than the server has)
records           count × 65 bytes
crc32             uint32 - CRC-32 (as java.util.zip.CRC32) of records
```

The same information is in the `X-Rows` and `X-More` headers. If `more = 1`, repeat the request with
`after` = the `ID` of the last received record.

## GET /v1/digest

```json
{"chunk":1024,"count":2,"scan_age":0,"crc":[194829282,1483940532]}
```

Block *k* (zero-based) consists of the records with `ID` from `k·1024+1` to `(k+1)·1024`. `crc[k]` is the CRC-32 of the binary
records of this block, taken consecutively in ascending `ID` order (in the form used by `/v1/rows`); for an empty
block it is 0. `count` is the number of blocks (up to the last one that has records). `scan_age` is how many
seconds ago the server last re-read the whole database.

`?verify=1` — the client asks for a fresh check of the whole database (the server performs it no more than once every
30 s, and only if the database file has changed; otherwise it answers from the cache).

## Client synchronization algorithm

1. `GET /v1/info`. If `proto` is unknown — stop. If the server's `max_id` is less than the
   local one, delete the local records with `ID > max_id`.
2. **New records** (all that is needed in 99.9% of cases): `GET /v1/rows?after=<local max ID>`,
   repeat until `more = 0`. Insert the records in a single transaction (`INSERT OR REPLACE`).
   The volume is tens of bytes per minute; only new rows are written to the storage.
3. **When to verify the content** (steps 4–5): on the "force update" button, once a
   day, or if after step 2 the local `max ID` equals `info.max_id` but the number of local
   records is not equal to `info.rows` (something was deleted on the server).
4. `GET /v1/digest?verify=1`, compute the CRC-32 of the local blocks in the same way and compare.
5. For each block *k* with a mismatch: `GET /v1/rows?after=k·1024&upto=(k+1)·1024&limit=1024`,
   in one transaction delete the local records of this range and insert the received ones.
   Then delete the records with `ID > count·1024`. Only the changed blocks are rewritten.

If a record in a block has been moved to a different `Timestamp`, a `UNIQUE(Timestamp)` conflict is possible with a neighboring block that has not yet been
fixed — `INSERT OR REPLACE` resolves it, and the next check
fixes up whatever remains.

## How the server spares the storage and the CPU

* The database is opened read-only, SQLite temporary structures are in RAM; there are no temporary files.
* After the database file changes, the server re-reads only the last blocks. A full
  re-read happens on the first request, when the file is replaced, on `verify=1`, and at least once an hour.
* Read transactions are short: the data is copied to memory and only then sent,
  so a slow client does not delay the station's writes.
