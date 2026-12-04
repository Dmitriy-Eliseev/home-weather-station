# Program:   weather-base
# File:      wb_sync_client.py
# Created:   2026-12-02
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Эталонный клиент протокола weather-base (Python, только стандартная библиотека).

Показывает алгоритм, который должно повторить Android-приложение:
  1. /v1/info                  - узнать, что на сервере;
  2. /v1/rows?after=<max ID>   - дописать новые записи (обычный, самый дешёвый случай);
  3. /v1/digest + /v1/rows     - при необходимости найти и исправить изменённые блоки.

Локальная база имеет ту же таблицу "Sensors data", что и серверная.
"""
import json
import sqlite3
import struct
import urllib.request
import zlib

REC = struct.Struct("<Bqq6d")          # маска NULL, ID, Timestamp, 6 double - 65 байт
COLS = ('"ID","Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum",'
        '"BMP280_temp","HTU21D_temp","BMP280_HTU21D_avg_temp"')
SCHEMA = ('CREATE TABLE IF NOT EXISTS "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,'
          '"DS18B20_temp" REAL,"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,'
          '"HTU21D_temp" REAL,"BMP280_HTU21D_avg_temp" REAL,PRIMARY KEY("ID" AUTOINCREMENT))')


def pack(row):
    """Строка таблицы (ID, ts, 6 значений; None = NULL) -> двоичная запись протокола."""
    mask = 0
    ts = row[1]
    if ts is None:
        mask |= 0x40
        ts = 0
    vals = []
    for i, v in enumerate(row[2:8]):
        if v is None:
            mask |= 1 << i
            v = 0.0
        vals.append(float(v))
    return REC.pack(mask, row[0], ts, *vals)


def unpack(rec):
    f = REC.unpack(rec)
    mask = f[0]
    ts = None if mask & 0x40 else f[2]
    vals = [None if mask & (1 << i) else f[3 + i] for i in range(6)]
    return (f[1], ts, *vals)


def parse_rows(data):
    """Тело ответа /v1/rows (fmt=bin) -> (список строк, есть_ещё). Проверяет целостность."""
    if data[:4] != b"WBR1":
        raise ValueError("не WBR1")
    count, flags = struct.unpack_from("<II", data, 4)
    body = data[12:12 + count * REC.size]
    if len(body) != count * REC.size or len(data) != 12 + len(body) + 4:
        raise ValueError("неверная длина ответа")
    (crc,) = struct.unpack_from("<I", data, 12 + len(body))
    if crc != zlib.crc32(body):
        raise ValueError("контрольная сумма не совпала")
    rows = [unpack(body[i * REC.size:(i + 1) * REC.size]) for i in range(count)]
    return rows, bool(flags & 1)


def local_digest(con, chunk, nchunks):
    """CRC32 блоков локальной базы - так же, как на сервере."""
    crcs = [0] * nchunks
    cur, crc = -1, 0
    for row in con.execute('SELECT %s FROM "Sensors data" WHERE "ID">0 ORDER BY "ID"' % COLS):
        c = (row[0] - 1) // chunk
        if c >= nchunks:
            break
        if c != cur:
            if cur >= 0:
                crcs[cur] = crc
            cur, crc = c, 0
        crc = zlib.crc32(pack(row), crc)
    if cur >= 0:
        crcs[cur] = crc
    return crcs


class Client:
    def __init__(self, base_url, timeout=10):
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=self.timeout) as r:
            return r.read()

    def info(self):
        return json.loads(self.get("/v1/info"))

    def digest(self, verify=False):
        return json.loads(self.get("/v1/digest" + ("?verify=1" if verify else "")))

    def rows(self, after, upto=None, limit=20000):
        q = "/v1/rows?after=%d&limit=%d" % (after, limit)
        if upto is not None:
            q += "&upto=%d" % upto
        return parse_rows(self.get(q))


def _insert(con, rows):
    con.executemany('INSERT OR REPLACE INTO "Sensors data" (%s) VALUES (?,?,?,?,?,?,?,?)' % COLS, rows)


def sync(con, client, verify=False):
    """Синхронизирует локальную базу con (sqlite3.Connection) с сервером.

    Возвращает словарь со статистикой: сколько записей добавлено, сколько блоков исправлено.
    """
    con.execute(SCHEMA)
    stats = {"appended": 0, "repaired_chunks": 0, "verified": False}
    info = client.info()
    chunk = info["chunk"]

    # Сервер «откатился» назад - лишние записи в хвосте удаляем.
    with con:
        con.execute('DELETE FROM "Sensors data" WHERE "ID">?', (info["max_id"],))

    # 1. Новые записи: самый частый и самый дешёвый путь.
    after = con.execute('SELECT COALESCE(MAX("ID"),0) FROM "Sensors data"').fetchone()[0]
    while True:
        rows, more = client.rows(after)
        if rows:
            with con:
                _insert(con, rows)
            stats["appended"] += len(rows)
            after = rows[-1][0]
        if not more:
            break

    # 2. Когда проверять содержимое: по просьбе пользователя или если число записей
    #    не сошлось (признак удалений на сервере).
    local_count, local_max = con.execute('SELECT COUNT(*),COALESCE(MAX("ID"),0) FROM "Sensors data"').fetchone()
    if local_max == info["max_id"] and local_count != info["rows"]:
        verify = True
    if not verify:
        return stats

    dg = client.digest(verify=True)
    stats["verified"] = True
    n = dg["count"]
    mine = local_digest(con, chunk, n)
    bad = [k for k in range(n) if mine[k] != dg["crc"][k]]
    for k in bad:
        lo, hi = k * chunk, (k + 1) * chunk            # ID в (lo, hi]
        rows, _ = client.rows(lo, upto=hi, limit=chunk)
        with con:
            con.execute('DELETE FROM "Sensors data" WHERE "ID">? AND "ID"<=?', (lo, hi))
            _insert(con, rows)
        stats["repaired_chunks"] += 1
    with con:                                          # блоки за концом серверного списка
        con.execute('DELETE FROM "Sensors data" WHERE "ID">?', (n * chunk,))
    return stats
