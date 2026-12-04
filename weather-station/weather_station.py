#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Program:   weather-station
# File:      weather_station.py
# Created:   2026-11-07
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""
Веб-интерфейс погодной станции.

* Только стандартная библиотека Python (http.server, sqlite3, gzip, ...).
* База данных открывается строго на чтение (mode=ro); временные таблицы и
  сортировки SQLite держит в памяти (temp_store=MEMORY), поэтому на накопитель
  ничего не пишется. Страница читается с диска один раз при старте.
* Работает под systemd как Type=notify со сторожевым таймером (watchdog):
  отдельный поток периодически обращается к собственному HTTP-серверу и
  только при успешном ответе шлёт systemd сигнал WATCHDOG=1. Если сервер
  завис - сигналы прекращаются и systemd перезапускает сервис.

Настройка через переменные окружения (значения по умолчанию в скобках):
  WEATHER_DB             путь к базе SQLite   (/weather_fs/weather_data.db)
  WEATHER_HOST           адрес привязки       (0.0.0.0)
  WEATHER_PORT           порт                 (200)
  WEATHER_PRESSURE_UNIT  единицы давления в базе: auto | hpa | pa | mmhg (auto)
"""

import contextlib
import gzip
import http.client
import json
import math
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

DB_PATH = os.environ.get("WEATHER_DB", "/weather_fs/weather_data.db")
HOST = os.environ.get("WEATHER_HOST", "0.0.0.0")
PORT = int(os.environ.get("WEATHER_PORT", "200"))
PRESSURE_UNIT = os.environ.get("WEATHER_PRESSURE_UNIT", "auto").strip().lower()
INDEX_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")

TABLE = '"Sensors data"'
COL_TS = '"Timestamp"'
COL_OUT = '"DS18B20_temp"'
COL_PRESS = '"BMP280_press"'
COL_HUM = '"HTU21D_hum"'
COL_IN = '"BMP280_HTU21D_avg_temp"'
# Порядок важен: он же порядок колонок в ответах API.
METRICS = (("out", COL_OUT), ("press", COL_PRESS), ("hum", COL_HUM), ("in", COL_IN))

MAX_TS = 4102444800            # 01.01.2100, верхняя граница для проверки параметров
MAX_POINTS = 800               # сколько точек максимум отдаём на график
RAW_STEP_LIMIT = 150           # если среднее расстояние между точками <= этого, отдаём сырые данные
NICE_BUCKETS = (300, 600, 900, 1200, 1800, 3600, 7200, 10800, 14400, 21600, 43200, 86400)

# 1 гПа = 0.750062 мм рт. ст.
HPA_TO_MMHG = 0.750062


# --------------------------------------------------------------------------
# Вспомогательное
# --------------------------------------------------------------------------

_last_log = {}


def log_throttled(key, message, every=600.0):
    """Печатает в stderr (journald) не чаще одного раза за `every` секунд на ключ,
    чтобы при проблемах не раздувать журнал и не изнашивать накопитель."""
    now = time.monotonic()
    if now - _last_log.get(key, -1e12) >= every:
        _last_log[key] = now
        print(message, file=sys.stderr, flush=True)


class ApiError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


def num(value, factor=1.0, digits=2):
    """Приводит значение из БД к float (или None) с округлением."""
    if value is None:
        return None
    try:
        v = float(value) * factor
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, digits)


# --------------------------------------------------------------------------
# База данных (только чтение)
# --------------------------------------------------------------------------

_db_slots = threading.BoundedSemaphore(4)


@contextlib.contextmanager
def open_db():
    """Короткоживущее соединение только для чтения. Ограничено 4 одновременными."""
    if not _db_slots.acquire(timeout=10):
        raise ApiError(503, "Сервер занят, повторите запрос чуть позже")
    con = None
    try:
        uri = "file:%s?mode=ro" % quote(DB_PATH)
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        con.execute("PRAGMA query_only = ON")
        con.execute("PRAGMA temp_store = MEMORY")   # никаких временных файлов на диске
        con.execute("PRAGMA cache_size = -2048")    # ~2 МБ
        yield con
    except sqlite3.Error as exc:
        log_throttled("db", "Ошибка базы данных (%s): %s" % (DB_PATH, exc))
        raise ApiError(503, "База данных недоступна")
    finally:
        if con is not None:
            con.close()
        _db_slots.release()


_pressure_cache = (None, 1.0)


def pressure_factor(con):
    """Коэффициент пересчёта давления из единиц базы в мм рт. ст."""
    global _pressure_cache
    if PRESSURE_UNIT == "mmhg":
        return 1.0
    if PRESSURE_UNIT == "hpa":
        return HPA_TO_MMHG
    if PRESSURE_UNIT == "pa":
        return HPA_TO_MMHG / 100.0
    # auto: определяем по порядку величины самого свежего значения
    stamp, factor = _pressure_cache
    if stamp is not None and time.monotonic() - stamp < 600:
        return factor
    row = con.execute(
        "SELECT %s FROM %s WHERE %s IS NOT NULL ORDER BY %s DESC LIMIT 1"
        % (COL_PRESS, TABLE, COL_PRESS, COL_TS)
    ).fetchone()
    if row is None:
        return 1.0
    try:
        v = float(row[0])
    except (TypeError, ValueError):
        return 1.0
    if v > 20000:        # Паскали (~101325)
        factor = HPA_TO_MMHG / 100.0
    elif v > 850:        # гектопаскали (~1013)
        factor = HPA_TO_MMHG
    else:                # уже мм рт. ст. (~760)
        factor = 1.0
    _pressure_cache = (time.monotonic(), factor)
    return factor


def parse_range(params):
    try:
        t0 = int(params["from"][0])
        t1 = int(params["to"][0])
    except (KeyError, IndexError, ValueError):
        raise ApiError(400, "Некорректные параметры from/to")
    if not (0 <= t0 <= t1 <= MAX_TS):
        raise ApiError(400, "Некорректный период")
    return t0, t1


def pick_bucket(span, count):
    """Размер интервала усреднения для графика, секунды (0 = сырые данные)."""
    if span <= MAX_POINTS * RAW_STEP_LIMIT and count <= 1500:
        return 0
    need = int(math.ceil(max(span, 1) / float(MAX_POINTS)))
    for b in NICE_BUCKETS:
        if b >= need:
            return b
    return int(math.ceil(need / 86400.0)) * 86400


# --------------------------------------------------------------------------
# Запросы API
# --------------------------------------------------------------------------

def q_info(_params):
    with open_db() as con:
        lo, hi = con.execute("SELECT MIN(%s), MAX(%s) FROM %s" % (COL_TS, COL_TS, TABLE)).fetchone()
    return {"now": int(time.time()), "min": lo, "max": hi}


def q_latest(_params):
    with open_db() as con:
        row = con.execute(
            "SELECT %s, %s, %s, %s, %s FROM %s ORDER BY %s DESC LIMIT 1"
            % (COL_TS, COL_OUT, COL_PRESS, COL_HUM, COL_IN, TABLE, COL_TS)
        ).fetchone()
        if row is None:
            return {"ts": None}
        k = pressure_factor(con)
    return {
        "ts": row[0],
        "out": num(row[1]),
        "press": num(row[2], k),
        "hum": num(row[3]),
        "in": num(row[4]),
    }


def q_stats(params):
    t0, t1 = parse_range(params)
    aggs = ", ".join("MIN(%s), AVG(%s), MAX(%s)" % (c, c, c) for _, c in METRICS)
    with open_db() as con:
        row = con.execute(
            "SELECT COUNT(*), MIN(%s), MAX(%s), %s FROM %s WHERE %s BETWEEN ? AND ?"
            % (COL_TS, COL_TS, aggs, TABLE, COL_TS),
            (t0, t1),
        ).fetchone()
        k = pressure_factor(con) if row[0] else 1.0
    result = {"from": t0, "to": t1, "count": row[0], "first": row[1], "last": row[2]}
    for i, (key, _) in enumerate(METRICS):
        f = k if key == "press" else 1.0
        base = 3 + i * 3
        result[key] = {
            "min": num(row[base], f, 3),
            "avg": num(row[base + 1], f, 3),
            "max": num(row[base + 2], f, 3),
        }
    return result


def q_series(params):
    t0, t1 = parse_range(params)
    with open_db() as con:
        cnt, first, last = con.execute(
            "SELECT COUNT(*), MIN(%s), MAX(%s) FROM %s WHERE %s BETWEEN ? AND ?"
            % (COL_TS, COL_TS, TABLE, COL_TS),
            (t0, t1),
        ).fetchone()
        out = {"bucket": 0, "t": []}
        for key, _ in METRICS:
            out[key] = {"avg": [], "min": None, "max": None}
        if not cnt:
            return out
        k = pressure_factor(con)
        bucket = pick_bucket(last - first, cnt)
        out["bucket"] = bucket
        cols = ", ".join(c for _, c in METRICS)
        if bucket == 0:
            rows = con.execute(
                "SELECT %s, %s FROM %s WHERE %s BETWEEN ? AND ? ORDER BY %s"
                % (COL_TS, cols, TABLE, COL_TS, COL_TS),
                (t0, t1),
            ).fetchall()
            for r in rows:
                out["t"].append(r[0])
                for i, (key, _) in enumerate(METRICS):
                    out[key]["avg"].append(num(r[1 + i], k if key == "press" else 1.0))
        else:
            # Каждый интервал считается отдельным запросом по индексу времени.
            # GROUP BY по выражению заставил бы SQLite сортировать все строки периода
            # в памяти (на периоде в год это >100 МБ), а так память не растёт.
            aggs = ", ".join("AVG(%s), MIN(%s), MAX(%s)" % (c, c, c) for _, c in METRICS)
            sql = ("SELECT COUNT(*), CAST(AVG(%s) AS INTEGER), %s FROM %s WHERE %s BETWEEN ? AND ?"
                   % (COL_TS, aggs, TABLE, COL_TS))
            for key, _ in METRICS:
                out[key]["min"] = []
                out[key]["max"] = []
            for b in range(first // bucket, last // bucket + 1):
                r = con.execute(sql, (max(b * bucket, t0), min((b + 1) * bucket - 1, t1))).fetchone()
                if not r[0]:
                    continue
                out["t"].append(r[1])
                for i, (key, _) in enumerate(METRICS):
                    f = k if key == "press" else 1.0
                    out[key]["avg"].append(num(r[2 + i * 3], f))
                    out[key]["min"].append(num(r[3 + i * 3], f))
                    out[key]["max"].append(num(r[4 + i * 3], f))
    return out


# --------------------------------------------------------------------------
# Краткосрочный прогноз (по тенденции давления за последние 3 часа)
# --------------------------------------------------------------------------

FORECAST_WINDOW = 3 * 3600      # анализируемое окно, с
FORECAST_MIN_SPAN = 2 * 3600    # минимум данных для прогноза, с
FORECAST_MIN_POINTS = 8
FORECAST_MAX_AGE = 900          # свежесть последней записи, с

PRECIP_WORD = {"rain": "дождь", "snow": "снег", "sleet": "дождь со снегом"}


def slope_per_hour(points):
    """Наклон прямой наименьших квадратов, единиц в час. points: [(t_сек, значение)]."""
    n = len(points)
    if n < 2:
        return None
    tm = sum(t for t, _ in points) / float(n)
    vm = sum(v for _, v in points) / float(n)
    den = sum((t - tm) ** 2 for t, _ in points)
    if den == 0:
        return None
    return sum((t - tm) * (v - vm) for t, v in points) / den * 3600.0


def trend_label(p3):
    if p3 <= -2.5:
        return "быстро падает"
    if p3 <= -1.0:
        return "падает"
    if p3 <= -0.3:
        return "медленно падает"
    if p3 < 0.3:
        return "почти не меняется"
    if p3 < 1.0:
        return "медленно растёт"
    if p3 < 2.5:
        return "растёт"
    return "быстро растёт"


def build_forecast(rows, now):
    """rows: [(timestamp, давление мм рт. ст., температура на улице)] по возрастанию времени."""
    pts_p = [(t, p) for t, p, _ in rows if p is not None]
    pts_t = [(t, o) for t, _, o in rows if o is not None]
    if len(pts_p) < FORECAST_MIN_POINTS or pts_p[-1][0] - pts_p[0][0] < FORECAST_MIN_SPAN:
        return {"ok": False, "reason": "для прогноза нужны измерения хотя бы за последние 2 часа"}
    age = now - pts_p[-1][0]
    if age > FORECAST_MAX_AGE:
        return {"ok": False, "reason": "нет свежих данных от станции"}

    span = pts_p[-1][0] - pts_p[0][0]
    p3 = slope_per_hour(pts_p) * 3.0
    tail = [v for _, v in pts_p[-5:]]
    lvl = sum(tail) / len(tail)
    t_out = None
    if pts_t:
        tt = [v for _, v in pts_t[-3:]]
        t_out = sum(tt) / len(tt)
    st = slope_per_hour(pts_t)
    t3 = st * 3.0 if st is not None else None

    if t_out is None:
        precip = "rain"
    elif t_out <= 0.0:
        precip = "snow"
    elif t_out < 2.0:
        precip = "sleet"
    else:
        precip = "rain"
    word = PRECIP_WORD[precip]
    notes = []

    if p3 <= -2.5:
        code, title = "storm", "Резкое ухудшение погоды"
        text = "Давление быстро падает. В ближайшие часы вероятны осадки (%s) и усиление ветра." % word
    elif p3 <= -1.0:
        if lvl >= 765:
            code, title = "cloudy", "Облачность увеличится"
            text = "Давление падает, но остаётся высоким: небо затянет, осадки маловероятны."
        else:
            code, title = precip, "Вероятны осадки"
            text = "Давление заметно падает: облачность усилится, ожидаются осадки (%s)." % word
    elif p3 <= -0.3:
        code, title = "cloudy", "Облачность увеличится"
        if lvl < 748:
            text = "Давление медленно падает и уже низкое: погода ухудшается, возможны небольшие осадки (%s)." % word
        else:
            text = "Давление медленно падает: погода постепенно ухудшается, осадки маловероятны."
    elif p3 < 0.3:
        if lvl >= 762:
            code, title = "clear", "Погода без изменений"
            text = "Давление высокое и устойчивое: сохранится спокойная, преимущественно сухая погода."
        elif lvl <= 748:
            code, title = "cloudy", "Пасмурно, без резких перемен"
            text = "Давление низкое и почти не меняется: сохранится облачная погода, местами возможны осадки (%s)." % word
        else:
            code, title = "partly", "Погода без существенных изменений"
            text = "Давление почти не меняется: резких перемен в ближайшие часы не ожидается."
    elif p3 < 1.0:
        code, title = "partly", "Постепенное улучшение"
        text = "Давление медленно растёт: облачность будет уменьшаться, осадки маловероятны."
    elif p3 < 2.5:
        code, title = "clear", "Улучшение погоды"
        text = "Давление растёт: ожидается прояснение, осадки прекратятся."
    else:
        code, title = "clear", "Быстрое прояснение"
        text = "Давление быстро растёт: погода быстро улучшается, возможны порывистый ветер и похолодание."

    if t3 is not None:
        if t3 >= 2.0:
            notes.append("Температура на улице заметно растёт.")
        elif t3 <= -2.0:
            notes.append("Температура на улице заметно падает.")
    if code == "sleet":
        notes.append("При температуре около нуля возможен гололёд.")

    return {
        "ok": True,
        "code": code,
        "title": title,
        "text": text,
        "notes": notes,
        "trend": trend_label(p3),
        "press": round(lvl, 1),
        "press_change": round(p3, 2),
        "temp_change": round(t3, 2) if t3 is not None else None,
        "hours": round(span / 3600.0, 1),
    }


def q_forecast(_params):
    with open_db() as con:
        last = con.execute("SELECT MAX(%s) FROM %s" % (COL_TS, TABLE)).fetchone()[0]
        if last is None:
            return {"ok": False, "reason": "в базе пока нет данных"}
        k = pressure_factor(con)
        rows = con.execute(
            "SELECT %s, %s, %s FROM %s WHERE %s BETWEEN ? AND ? ORDER BY %s"
            % (COL_TS, COL_PRESS, COL_OUT, TABLE, COL_TS, COL_TS),
            (last - FORECAST_WINDOW, last),
        ).fetchall()
    conv = [(r[0], num(r[1], k, 3), num(r[2], 1.0, 3)) for r in rows]
    return build_forecast(conv, int(time.time()))


ROUTES = {
    "/api/forecast": q_forecast,
    "/api/info": q_info,
    "/api/latest": q_latest,
    "/api/stats": q_stats,
    "/api/series": q_series,
}

# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

try:
    with open(INDEX_PATH, "rb") as _f:
        INDEX_HTML = _f.read()
except OSError as _exc:
    print("Не удалось прочитать %s: %s" % (INDEX_PATH, _exc), file=sys.stderr)
    sys.exit(1)
INDEX_GZ = gzip.compress(INDEX_HTML, 9)   # сжимаем один раз, хранится в памяти

SECURITY_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
     "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'"),
)


class Handler(BaseHTTPRequestHandler):
    server_version = "WeatherStation/1.0"
    timeout = 15                      # не держим «подвисшие» соединения

    def log_message(self, fmt, *args):  # журнал запросов отключён (меньше записей на диск)
        pass

    def do_GET(self):
        self._handle(True)

    def do_HEAD(self):
        self._handle(False)

    def _write(self, status, body, ctype, headers=(), send_body=True):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in SECURITY_HEADERS:
            self.send_header(k, v)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _json(self, status, obj, send_body):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = [("Cache-Control", "no-store")]
        if len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 5)
            headers.append(("Content-Encoding", "gzip"))
        headers.append(("Vary", "Accept-Encoding"))
        self._write(status, body, "application/json; charset=utf-8", headers, send_body)

    def _handle(self, send_body):
        try:
            parts = urlsplit(self.path)
            path = parts.path
            if path in ("/", "/index.html"):
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    self._write(200, INDEX_GZ, "text/html; charset=utf-8",
                                [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding"),
                                 ("Cache-Control", "no-cache")], send_body)
                else:
                    self._write(200, INDEX_HTML, "text/html; charset=utf-8",
                                [("Cache-Control", "no-cache")], send_body)
            elif path == "/healthz":
                self._write(200, b"ok\n", "text/plain; charset=utf-8",
                            [("Cache-Control", "no-store")], send_body)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            elif path in ROUTES:
                try:
                    data = ROUTES[path](parse_qs(parts.query))
                except ApiError as exc:
                    self._json(exc.status, {"error": exc.message}, send_body)
                else:
                    self._json(200, data, send_body)
            else:
                self._write(404, b"Not found\n", "text/plain; charset=utf-8", (), send_body)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass                      # клиент ушёл - не страшно
        except Exception as exc:      # непредвиденная ошибка - сообщаем и не падаем
            log_throttled("handler", "Ошибка обработки запроса %r: %r" % (self.path, exc), 60)
            try:
                self._json(500, {"error": "Внутренняя ошибка сервера"}, send_body)
            except Exception:
                pass

    def handle_one_request(self):
        try:
            BaseHTTPRequestHandler.handle_one_request(self)
        except (socket.timeout, ConnectionError):
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def handle_error(self, request, client_address):
        log_throttled("server", "Ошибка соединения с %s: %r" % (client_address[0], sys.exc_info()[1]), 60)


# --------------------------------------------------------------------------
# systemd: уведомления и watchdog
# --------------------------------------------------------------------------

def sd_notify(message):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.connect(addr)
        sock.sendall(message.encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def self_check():
    """True, если собственный HTTP-сервер отвечает."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        try:
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            return resp.status == 200 and resp.read(16).startswith(b"ok")
        finally:
            conn.close()
    except (OSError, http.client.HTTPException):
        return False


def watchdog_loop():
    try:
        usec = int(os.environ.get("WATCHDOG_USEC", "0"))
    except ValueError:
        usec = 0
    if usec <= 0:
        return                         # запущены не под systemd с WatchdogSec - сторож не нужен
    interval = max(1.0, usec / 1e6 / 3.0)
    while True:
        if self_check():
            sd_notify("WATCHDOG=1")
        else:
            log_throttled("watchdog", "Самопроверка не пройдена, WATCHDOG не отправлен", 60)
        time.sleep(interval)


def main():
    server = Server((HOST, PORT), Handler)

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    threading.Thread(target=watchdog_loop, name="watchdog", daemon=True).start()
    sd_notify("READY=1\nSTATUS=Слушаю %s:%d" % (HOST, PORT))
    print("Веб-интерфейс запущен: %s:%d, база %s" % (HOST, PORT, DB_PATH), file=sys.stderr, flush=True)
    try:
        server.serve_forever(poll_interval=1.0)
    finally:
        sd_notify("STOPPING=1")
        server.server_close()


if __name__ == "__main__":
    main()
