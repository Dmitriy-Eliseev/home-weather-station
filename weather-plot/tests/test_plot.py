#!/usr/bin/env python3
# Program:   weather-plot
# File:      test_plot.py
# Created:   2026-11-17
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-plot.

Запуск:  python3 tests/test_plot.py ./weather-plot

Проверяются аргументы и коды возврата, имена и размеры файлов, атомарность записи,
правильность осей (метки времени на круглых часах) и положение линий на картинке:
PNG разбирается стандартной библиотекой (zlib), положение точек, разрывов и линий
статистики проверяется по пикселям.  Переменная WP_SKIP_PERF=1 пропускает тест
большой базы.
"""

import math
import os
import re
import resource
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib

_args = [a for a in sys.argv[1:] if not a.startswith("-")]
if not _args:
    sys.exit(__doc__)
BIN = os.path.abspath(_args[0])
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]

os.environ["TZ"] = "Europe/Moscow"
time.tzset()

SCHEMA = '''CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,"DS18B20_temp" REAL,"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,"HTU21D_temp" REAL,"BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))'''
INS = 'INSERT INTO "Sensors data"("Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum","BMP280_temp","HTU21D_temp","BMP280_HTU21D_avg_temp") VALUES (?,?,?,?,?,?,?)'

SENSORS = ["DS18B20_temp", "BMP280_press", "HTU21D_hum", "BMP280_HTU21D_avg_temp"]
FILES = {"DS18B20_temp": "temperature_ds18b20.png", "BMP280_press": "pressure_bmp280.png",
         "HTU21D_hum": "humidity_htu21d.png", "BMP280_HTU21D_avg_temp": "temperature_bmp280_htu21d.png"}

GAP = 600
T0 = 1_700_006_400            # круглое время (кратно 3600 и по Москве тоже: смещение +3 ч)


def mkdb(path, rows):
    """rows: (ts, улица, давление, влажность, помещение)"""
    if os.path.exists(path):
        os.remove(path)
    c = sqlite3.connect(path)
    c.execute(SCHEMA)
    c.executemany(INS, ((ts, a, b, h, t, t, t) for ts, a, b, h, t in rows))
    c.commit()
    c.close()


def run(args, timeout=120):
    t = time.time()
    p = subprocess.run([BIN] + args, capture_output=True, text=True, timeout=timeout)
    p.elapsed = time.time() - t
    return p


# ------------------------------------------------------------------ разбор PNG

def read_png(path):
    """-> (ширина, высота, строки пикселей: список bytearray по 3 байта на пиксель)"""
    with open(path, "rb") as f:
        data = f.read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "не PNG"
    pos, idat = 8, []
    w = h = bd = ct = il = None
    while pos < len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", body)
        elif typ == b"IDAT":
            idat.append(body)
    assert bd == 8 and ct == 2 and il == 0, (bd, ct, il)       # cairo пишет 8-битный RGB без альфа-канала
    bpp = 3
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    rows, prev = [], bytearray(stride)
    for y in range(h):
        base = y * (stride + 1)
        f = raw[base]
        line = bytearray(raw[base + 1:base + 1 + stride])
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif f == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        elif f != 0:
            raise AssertionError("неизвестный фильтр PNG %d" % f)
        rows.append(line)
        prev = line
    return w, h, rows


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", head[16:24])


def px(img, x, y):
    w, h, rows = img
    x, y = int(round(x)), int(round(y))
    if not (0 <= x < w and 0 <= y < h):
        return (255, 255, 255)
    r = rows[y]
    return (r[3 * x], r[3 * x + 1], r[3 * x + 2])


def is_data(c):          # синяя линия данных (в том числе сглаженная)
    return c[2] - c[1] >= 30 and c[0] < 170


def is_mean(c):          # красная
    return c[0] > 180 and c[1] < 150 and c[2] < 150


def is_min(c):           # бирюзовая
    return c[0] < 120 and c[1] > 110 and c[2] > 110 and abs(c[1] - c[2]) < 30


def is_max(c):           # оранжевая
    return c[0] > 190 and 100 < c[1] < 190 and c[2] < 120


def is_shade(c):         # серая заливка разрыва (237), а не сетка (220)
    return all(235 <= v <= 239 for v in c)


def find_near(img, x, y, pred, r=3):
    return any(pred(px(img, x + dx, y + dy)) for dx in range(-r, r + 1) for dy in range(-r, r + 1))


# ------------------------------------------------------------------ вывод -v

LAYOUT_RE = re.compile(r"^(\w+): изображение (\d+)x(\d+), область графика ([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+), "
                       r"ось Y (\S+)\.\.(\S+) шаг (\S+)$", re.M)


class Layout:
    def __init__(self, stderr, column):
        m = [m for m in LAYOUT_RE.finditer(stderr) if m.group(1) == column]
        assert m, "нет строки о размерах для %s:\n%s" % (column, stderr)
        g = m[0].groups()
        self.w, self.h = int(g[1]), int(g[2])
        self.x0, self.y0, self.x1, self.y1 = map(float, g[3:7])
        self.lo, self.hi, self.step = float(g[7]), float(g[8]), float(g[9])
        xs = re.search(r"^%s: метки X \((\d+)\):(.*)$" % column, stderr, re.M)
        self.xticks = []
        for it in xs.group(2).split():
            t, lab = it.split("=", 1)
            self.xticks.append((int(t), lab))
        ys = re.search(r"^%s: метки Y \((\d+)\):(.*)$" % column, stderr, re.M)
        self.yticks = ys.group(2).split()

    def X(self, t, start, end):
        return self.x0 + (t - start) * (self.x1 - self.x0) / (end - start)

    def Y(self, v):
        return self.y1 - (v - self.lo) * (self.y1 - self.y0) / (self.hi - self.lo)


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wp-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = self.tmp + "/w.db"
        self.out = self.tmp + "/out.png"

    def rows(self, start, end, step=120, f=None, skip=()):
        """Записи на [start, end); f(i, t) -> (улица, давление, влажность, помещение)."""
        f = f or (lambda i, t: (5.0 + (i % 10) / 10, 740.0 + (i % 7) / 10, 60.0 + (i % 5), 21.0 + (i % 3) / 10))
        r = []
        for i, t in enumerate(range(start, end, step)):
            if any(a <= t < b for a, b in skip):
                continue
            r.append((t,) + tuple(f(i, t)))
        return r


# ------------------------------------------------------------------ тесты

class TestArguments(Base):
    def setUp(self):
        super().setUp()
        mkdb(self.db, self.rows(T0, T0 + 3600))

    def test_no_arguments_and_help(self):
        p = run([])
        self.assertEqual(p.returncode, 2)
        self.assertIn("Использование", p.stderr)
        p = run(["--help"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("Режимы", p.stdout)
        p = run(["--version"])
        self.assertEqual(p.returncode, 0)
        self.assertRegex(p.stdout, r"^weather-plot \d+\.\d+\.\d+\n$")

    def test_bad_arguments(self):
        cases = [
            (["NOPE", "24h", "-o", self.out], "неизвестный датчик"),
            (["DS18B20_temp", "week", "-o", self.out], "неизвестный режим"),
            (["DS18B20_temp", "24h"], "не указан"),
            (["all", "24h"], "-O"),
            (["all", "24h", "-o", self.out], "каталог"),
            (["DS18B20_temp", "24h", "-o", self.out, "-O", self.tmp], "нельзя использовать вместе"),
            (["DS18B20_temp", "range", "1", "-o", self.out], "range"),
            (["DS18B20_temp", "range", "abc", "5", "-o", self.out], "range"),
            (["DS18B20_temp", "range", "100", "100", "-o", self.out], "меньше"),
            (["DS18B20_temp", "range", "200", "100", "-o", self.out], "меньше"),
            (["DS18B20_temp", "from", "-o", self.out], "from"),
            (["DS18B20_temp", "from", str(2 ** 40), "-o", self.out], "меньше"),
            (["DS18B20_temp", "day", "31.02.2026", "-o", self.out], "day"),
            (["DS18B20_temp", "day", "2026-13-01", "-o", self.out], "day"),
            (["DS18B20_temp", "day", "вчера", "-o", self.out], "day"),
            (["DS18B20_temp", "day", "-o", self.out], "day"),
            (["DS18B20_temp", "24h", "-o"], "после -o"),
            (["DS18B20_temp", "24h", "--bogus", "-o", self.out], "неизвестная опция"),
            (["DS18B20_temp", "24h", self.db, "лишнее", "-o", self.out], "лишние"),
        ]
        for args, text in cases:
            with self.subTest(args=args):
                p = run(args)
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertIn(text, p.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_options_in_any_position_and_double_dash(self):
        a = str(T0)
        b = str(T0 + 3600)
        p = run(["-o", self.out, "DS18B20_temp", "range", a, b, self.db])
        self.assertEqual(p.returncode, 0, p.stderr)
        os.remove(self.out)
        p = run(["DS18B20_temp", "range", a, b, "--", self.db, "-o", self.out])
        self.assertEqual(p.returncode, 2)        # после "--" "-o" - уже путь к базе, а лишний аргумент - ошибка
        dash = self.tmp + "/-w.db"
        shutil.copy(self.db, dash)
        p = run(["DS18B20_temp", "range", a, b, "-o", self.out, "--", dash])
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_day_formats_equivalent(self):
        # сутки 2023-11-14 по Москве; записи только внутри
        day0 = int(time.mktime((2023, 11, 14, 0, 0, 0, 0, 0, -1)))
        mkdb(self.db, self.rows(day0 - 7200, day0 + 86400 + 7200, step=600))
        for arg in ("2023-11-14", "14.11.2023"):
            with self.subTest(arg=arg):
                p = run(["DS18B20_temp", "day", arg, self.db, "-o", self.out])
                self.assertEqual(p.returncode, 0, p.stderr)
                n = int(re.search(r"точек: (\d+)", p.stdout).group(1))
                self.assertEqual(n, 86400 // 600 + 1)          # обе границы включаются
                self.assertEqual(png_size(self.out), (1600, 800))


class TestWorkday(Base):
    """Режим workday: начало берётся из workday_start файла настроек (как в weather-reporter)."""

    def conf(self, text):
        path = self.tmp + "/weather-mail.conf"
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    @staticmethod
    def expected_start(sec, now):
        """Сегодня в sec секунд от полуночи, а если ещё не наступило - вчера."""
        lt = time.localtime(now)
        for back in (0, 1):
            t = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - back, sec // 3600, sec // 60 % 60, sec % 60, 0, 0, -1)))
            if t <= now:
                return t
        raise AssertionError

    def points(self, args):
        p = run(args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return int(re.search(r"точек: (\d+)", p.stdout).group(1))

    def make_data(self):
        now = int(time.time())
        mkdb(self.db, self.rows(now - 50 * 3600, now - 1, step=600))
        return now

    def check(self, sec, conf_text):
        now = self.make_data()
        cfg = self.conf(conf_text)
        start = self.expected_start(sec, now)
        want = sum(1 for t in range(now - 50 * 3600, now - 1, 600) if t >= start)
        got = self.points(["DS18B20_temp", "workday", "-c", cfg, self.db, "-o", self.out])
        self.assertEqual(got, want)

    def test_start_from_config(self):
        self.check(8 * 3600 + 30 * 60, "[general]\nworkday_start = 08:30\n")

    def test_seconds_and_other_syntax(self):
        self.check(7 * 3600 + 15 * 60 + 30, "# комментарий\n[general]\nWorkday_Start: 07:15:30\n")

    def test_default_is_six_when_parameter_missing(self):
        self.check(6 * 3600, "[general]\nreporter_path = /x\n")

    def test_parameter_outside_general_is_ignored(self):
        self.check(6 * 3600, "[other]\nworkday_start = 09:00\n[general]\n")

    def test_time_not_yet_reached_means_yesterday(self):
        sec = (time.localtime().tm_hour * 3600 + time.localtime().tm_min * 60 + 3600) % 86400
        self.check(sec, "[general]\nworkday_start = %02d:%02d:%02d\n" % (sec // 3600, sec // 60 % 60, sec % 60))

    def test_all_sensors(self):
        now = self.make_data()
        cfg = self.conf("[general]\nworkday_start = 06:00\n")
        p = run(["all", "workday", "--config", cfg, self.db, "-O", self.tmp])
        self.assertEqual(p.returncode, 0, p.stderr)
        for f in FILES.values():
            self.assertTrue(os.path.exists(self.tmp + "/" + f))

    def test_errors(self):
        self.make_data()
        p = run(["DS18B20_temp", "workday", "-c", self.tmp + "/нет.conf", self.db, "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("файл настроек", p.stderr)
        cfg = self.conf("[general]\nworkday_start = 25:99\n")
        p = run(["DS18B20_temp", "workday", "-c", cfg, self.db, "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("workday_start", p.stderr)
        p = run(["DS18B20_temp", "workday", "-c"])
        self.assertEqual(p.returncode, 2)
        self.assertFalse(os.path.exists(self.out))

    def test_help_mentions_workday(self):
        p = run(["--help"])
        self.assertIn("workday", p.stdout)
        self.assertIn("--config", p.stdout)


class TestFiles(Base):
    def test_sizes_by_period(self):
        cases = [(3600, (1200, 600)), (3 * 3600, (1200, 600)), (86400, (1600, 800)),
                 (36 * 3600, (1600, 800)), (7 * 86400, (1900, 950)), (9 * 86400, (1900, 950)),
                 (31 * 86400, (2200, 1100))]
        for span, size in cases:
            with self.subTest(span=span):
                mkdb(self.db, self.rows(T0, T0 + span, step=max(120, span // 700)))
                p = run(["DS18B20_temp", "range", str(T0), str(T0 + span), self.db, "-o", self.out])
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(png_size(self.out), size)

    def test_all_writes_four_archive_files(self):
        mkdb(self.db, self.rows(T0, T0 + 86400))
        d = self.tmp + "/arch"
        os.mkdir(d)
        p = run(["all", "range", str(T0), str(T0 + 86400), self.db, "-O", d])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(sorted(os.listdir(d)), sorted(FILES.values()))
        for name in FILES.values():
            self.assertEqual(png_size(d + "/" + name), (1600, 800))

    def test_single_sensor_with_outdir_uses_archive_name(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        p = run(["HTU21D_hum", "range", str(T0), str(T0 + 3600), self.db, "-O", self.tmp])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(os.listdir(self.tmp).count("humidity_htu21d.png"), 1)

    def test_no_data_means_no_file_and_rc1(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        p = run(["DS18B20_temp", "range", str(T0 + 10 ** 6), str(T0 + 10 ** 6 + 3600), self.db, "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("нет данных", p.stderr)
        self.assertFalse(os.path.exists(self.out))
        d = self.tmp + "/a"
        os.mkdir(d)
        p = run(["all", "range", str(T0 + 10 ** 6), str(T0 + 10 ** 6 + 3600), self.db, "-O", d])
        self.assertEqual(p.returncode, 1)
        self.assertEqual(os.listdir(d), [])

    def test_sensor_without_values_is_skipped_others_drawn(self):
        mkdb(self.db, self.rows(T0, T0 + 3600, f=lambda i, t: (5.0, None, 60.0, 21.0)))
        d = self.tmp + "/a"
        os.mkdir(d)
        p = run(["all", "range", str(T0), str(T0 + 3600), self.db, "-O", d])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("BMP280_press", p.stderr)
        self.assertEqual(sorted(os.listdir(d)), sorted(set(FILES.values()) - {"pressure_bmp280.png"}))

    def test_bad_values_are_ignored(self):
        rows = self.rows(T0, T0 + 3600)
        mkdb(self.db, rows)
        c = sqlite3.connect(self.db)
        c.execute('UPDATE "Sensors data" SET "DS18B20_temp"=? WHERE "Timestamp"=?', ("abc", T0))
        c.execute('UPDATE "Sensors data" SET "DS18B20_temp"=? WHERE "Timestamp"=?', (float("inf"), T0 + 120))
        c.execute('UPDATE "Sensors data" SET "DS18B20_temp"=? WHERE "Timestamp"=?', (float("-inf"), T0 + 240))
        c.execute('UPDATE "Sensors data" SET "DS18B20_temp"=NULL WHERE "Timestamp"=?', (T0 + 360,))
        c.commit()
        c.close()
        p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out, "-v"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("точек: %d" % (len(rows) - 4), p.stdout)
        lay = Layout(p.stderr, "DS18B20_temp")
        self.assertTrue(math.isfinite(lay.lo) and math.isfinite(lay.hi))

    def test_missing_database_not_created(self):
        p = run(["DS18B20_temp", "24h", self.tmp + "/nope.db", "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertFalse(os.path.exists(self.tmp + "/nope.db"))
        self.assertFalse(os.path.exists(self.out))

    def test_database_without_table(self):
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE x (a)")
        c.close()
        p = run(["DS18B20_temp", "24h", self.db, "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertFalse(os.path.exists(self.out))

    def test_database_is_not_modified(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        before = (os.path.getsize(self.db), os.stat(self.db).st_mtime_ns)
        os.chmod(self.db, 0o444)
        p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(before, (os.path.getsize(self.db), os.stat(self.db).st_mtime_ns))
        self.assertEqual(sorted(os.listdir(self.tmp)), ["out.png", "w.db"])    # ни journal, ни tmp

    def test_output_directory_missing(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.tmp + "/no/dir/o.png"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("не удалось", p.stderr)

    def test_atomic_write_keeps_old_file_on_failure(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        os.mkdir(self.out)                                  # rename на каталог не удастся
        p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out])
        self.assertEqual(p.returncode, 1)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["out.png", "w.db"])   # временный файл убран
        os.rmdir(self.out)
        with open(self.out, "wb") as f:
            f.write(b"old")
        p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out])
        self.assertEqual(p.returncode, 0)
        with open(self.out, "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(sorted(os.listdir(self.tmp)), ["out.png", "w.db"])

    def test_file_permissions_follow_umask(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        for um, mode in ((0o022, 0o644), (0o077, 0o600)):
            with self.subTest(umask=oct(um)):
                old = os.umask(um)
                try:
                    p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out])
                finally:
                    os.umask(old)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(os.stat(self.out).st_mode & 0o777, mode)
                os.remove(self.out)

    def test_waits_while_database_is_locked(self):
        mkdb(self.db, self.rows(T0, T0 + 3600))
        c = sqlite3.connect(self.db, timeout=1, isolation_level=None, check_same_thread=False)
        c.execute("BEGIN EXCLUSIVE")
        t = threading.Timer(1.5, lambda: c.execute("COMMIT"))
        t.start()
        try:
            p = run(["DS18B20_temp", "range", str(T0), str(T0 + 3600), self.db, "-o", self.out])
        finally:
            t.join()
            c.close()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreaterEqual(p.elapsed, 1.0)


class TestAxes(Base):
    def layout(self, start, end, f=None, step=120, column="DS18B20_temp", skip=()):
        mkdb(self.db, self.rows(start - 3600, end + 3600, step=step, f=f, skip=skip))
        p = run([column, "range", str(start), str(end), self.db, "-o", self.out, "-v"])
        self.assertEqual(p.returncode, 0, p.stderr)
        return Layout(p.stderr, column)

    def check_time_ticks(self, lay, start, end, min_count, max_count):
        ts = [t for t, _ in lay.xticks]
        self.assertTrue(min_count <= len(ts) <= max_count, ts)
        self.assertEqual(ts, sorted(ts))
        self.assertTrue(all(start <= t < end for t in ts))
        steps = {b - a for a, b in zip(ts, ts[1:])}
        if steps and max(steps) <= 86400 + 3600:
            self.assertEqual(len(steps), 1, steps)
        step = min(steps) if steps else None
        # круглые местные часы: секунды от местной полуночи кратны шагу (для шагов короче суток)
        if step is not None and step < 86400:
            for t in ts:
                lt = time.localtime(t)
                self.assertEqual((lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec) % step, 0, (t, step))
        # подписи не слипаются
        px_step = (lay.x1 - lay.x0) * (step or 0) / (end - start)
        self.assertGreater(px_step, 60)
        return step

    def test_time_ticks_for_standard_periods(self):
        now = int(time.time()) // 3600 * 3600
        for span, lo, hi in ((3600, 6, 20), (86400, 8, 16), (7 * 86400, 6, 16), (31 * 86400, 8, 24)):
            with self.subTest(span=span):
                start, end = now - span, now
                lay = self.layout(start, end, step=max(120, span // 600))
                self.check_time_ticks(lay, start, end, lo, hi)

    def test_labels(self):
        lay = self.layout(T0, T0 + 86400)                         # сутки: часы, дата у полуночи/первой метки
        labs = [l for _, l in lay.xticks]
        self.assertTrue(all(re.fullmatch(r"\d\d:\d\d(/\d\d\.\d\d)?", l) for l in labs), labs)
        self.assertIn("/", labs[0])                               # дата у первой метки
        lay = self.layout(T0, T0 + 3600)                          # час внутри суток: дат нет
        self.assertTrue(all(re.fullmatch(r"\d\d:\d\d", l) for _, l in lay.xticks), lay.xticks)
        lay = self.layout(T0, T0 + 31 * 86400, step=3600)         # месяц: только даты
        self.assertTrue(all(re.fullmatch(r"\d\d\.\d\d", l) for _, l in lay.xticks), lay.xticks)
        ts = [t for t, _ in lay.xticks]
        for t in ts:                                              # метки на местной полуночи
            self.assertEqual(time.strftime("%H:%M:%S", time.localtime(t)), "00:00:00")
        self.assertEqual(len({b - a for a, b in zip(ts, ts[1:])}), 1)

    def test_date_changes_are_labelled(self):
        lay = self.layout(T0, T0 + 3 * 86400, step=600)
        prev = None
        for t, lab in lay.xticks:
            d = time.strftime("%d.%m", time.localtime(t))
            if d != prev:
                self.assertTrue(lab.endswith("/" + d), (t, lab))
            else:
                self.assertNotIn("/", lab)
            prev = d

    def test_y_axis_covers_data_with_nice_ticks(self):
        f = lambda i, t: (-3.37 + 8 * math.sin(i / 50), 740.0, 60.0, 21.0)
        rows = self.rows(T0, T0 + 86400, f=f)
        lo_d, hi_d = min(r[1] for r in rows), max(r[1] for r in rows)
        lay = self.layout(T0, T0 + 86400, f=f)
        self.assertLess(lay.lo, lo_d)
        self.assertGreater(lay.hi, hi_d)
        mant = lay.step / 10 ** math.floor(math.log10(lay.step))
        self.assertTrue(any(abs(mant - m) < 1e-6 for m in (1, 2, 5)), lay.step)
        vals = [float(v) for v in lay.yticks]
        self.assertGreaterEqual(len(vals), 3)
        self.assertTrue(all(lay.lo - 1e-9 <= v <= lay.hi + 1e-9 for v in vals))
        for a, b in zip(vals, vals[1:]):
            self.assertAlmostEqual(b - a, lay.step, delta=lay.step * 0.05 + 1e-9)
        self.assertTrue(all(abs(v / lay.step - round(v / lay.step)) < 0.02 for v in vals))

    def test_flat_data_does_not_blow_up_noise(self):
        lay = self.layout(T0, T0 + 3600, f=lambda i, t: (7.0, 745.0, 50.0, 21.0))
        self.assertGreaterEqual(lay.hi - lay.lo, 2.0)                       # минимальный размах для температуры
        self.assertLess(lay.lo, 7.0 - 0.9)
        self.assertGreater(lay.hi, 7.0 + 0.9)
        lay = self.layout(T0, T0 + 3600, f=lambda i, t: (7.0, 745.0, 50.0, 21.0), column="BMP280_press")
        self.assertGreaterEqual(lay.hi - lay.lo, 2.0)

    def test_humidity_axis_stays_within_0_100(self):
        for lo_v, hi_v in ((97.0, 100.0), (0.0, 3.0), (30.0, 80.0)):
            with self.subTest(lo=lo_v, hi=hi_v):
                lay = self.layout(T0, T0 + 3600, f=lambda i, t: (5.0, 745.0, lo_v + (hi_v - lo_v) * (i % 30) / 29, 21.0),
                                  column="HTU21D_hum")
                self.assertGreaterEqual(lay.lo, 0.0)
                self.assertLessEqual(lay.hi, 100.0)
                self.assertLess(lay.lo, lo_v + 1e-9)
                self.assertGreater(lay.hi, hi_v - 1e-9)


class TestPixels(Base):
    """Положение линий проверяется по пикселям картинки."""

    START, END = T0, T0 + 3600
    GAP_FROM, GAP_TO = T0 + 1200, T0 + 2400         # 20 минут без записей
    LAST_BEFORE, FIRST_AFTER = T0 + 1080, T0 + 2400  # соседние записи: разрыв рисуется между ними

    def setUp(self):
        super().setUp()
        f = lambda i, t: (10.0 + (t - T0) / 360.0, 745.0, 60.0, 21.0)      # температура: линейный рост 10..20
        self.data = self.rows(self.START, self.END, f=f, skip=[(self.GAP_FROM, self.GAP_TO)])
        mkdb(self.db, self.data)

    def draw(self, column="DS18B20_temp", start=None, end=None):
        start, end = start or self.START, end or self.END
        p = run([column, "range", str(start), str(end), self.db, "-o", self.out, "-v"])
        self.assertEqual(p.returncode, 0, p.stderr)
        return Layout(p.stderr, column), read_png(self.out)

    def X(self, lay, t):
        return lay.X(t, self.START, self.END)

    def test_data_points_are_at_right_place(self):
        lay, img = self.draw()
        self.assertEqual((img[0], img[1]), (lay.w, lay.h))
        picks = [self.data[3], self.data[8], self.data[len(self.data) // 2], self.data[-3], self.data[-1]]
        for ts, v, *_ in picks:
            with self.subTest(t=ts - T0):
                self.assertTrue(find_near(img, self.X(lay, ts), lay.Y(v), is_data),
                                "нет точки данных у (%.1f, %.1f)" % (self.X(lay, ts), lay.Y(v)))

    def test_nothing_is_drawn_where_there_is_no_data(self):
        lay, img = self.draw()
        xa, xb = self.X(lay, self.GAP_FROM + 60), self.X(lay, self.GAP_TO - 60)
        for x in range(int(xa) + 1, int(xb)):
            for y in range(int(lay.y0) + 2, int(lay.y1) - 2):
                self.assertFalse(is_data(px(img, x, y)), "линия данных внутри разрыва (%d, %d)" % (x, y))

    def test_gap_is_shaded_and_data_area_is_not(self):
        lay, img = self.draw()
        y = lay.y0 + 4
        xa, xb = self.X(lay, self.LAST_BEFORE), self.X(lay, self.FIRST_AFTER)
        inside = sum(is_shade(px(img, x, y)) for x in range(int(xa) + 2, int(xb) - 1))
        self.assertGreater(inside, 0.8 * (xb - xa - 3))
        outside = sum(is_shade(px(img, x, y)) for x in range(int(lay.x0) + 2, int(xa) - 2))
        outside += sum(is_shade(px(img, x, y)) for x in range(int(xb) + 3, int(lay.x1) - 1))
        self.assertEqual(outside, 0)

    def test_short_pause_is_not_a_gap(self):
        skip = [(T0 + 1200, T0 + 1200 + GAP - 120)]         # пауза чуть короче порога
        mkdb(self.db, self.rows(self.START, self.END, skip=skip))
        lay, img = self.draw()
        y = lay.y0 + 4
        self.assertFalse(any(is_shade(px(img, x, y)) for x in range(int(lay.x0) + 2, int(lay.x1) - 1)))

    def test_missing_edges_of_period_are_shaded(self):
        mkdb(self.db, self.rows(T0 + 1200, T0 + 2400))      # данные только в середине часа
        lay, img = self.draw()
        y = lay.y0 + 4
        left = sum(is_shade(px(img, x, y)) for x in range(int(lay.x0) + 2, int(self.X(lay, T0 + 1200)) - 1))
        right = sum(is_shade(px(img, x, y)) for x in range(int(self.X(lay, T0 + 2400)) + 8, int(lay.x1) - 1))
        self.assertGreater(left, 0.8 * (self.X(lay, T0 + 1200) - lay.x0 - 3))
        self.assertGreater(right, 0.8 * (lay.x1 - self.X(lay, T0 + 2400) - 9))

    def test_stat_lines_at_mean_min_max(self):
        lay, img = self.draw()
        vals = [r[1] for r in self.data]
        mean = math.fsum(vals) / len(vals)
        for name, v, pred in (("среднее", mean, is_mean), ("минимум", min(vals), is_min), ("максимум", max(vals), is_max)):
            with self.subTest(name):
                y = lay.Y(v)
                found = any(pred(px(img, x, y + dy)) for x in range(int(lay.x0) + 3, int(lay.x1) - 3)
                            for dy in (-1, 0, 1))
                self.assertTrue(found, "нет линии %s на y=%.1f" % (name, y))

    def test_lines_span_the_whole_plot_width(self):
        lay, img = self.draw()
        vals = [r[1] for r in self.data]
        y = lay.Y(math.fsum(vals) / len(vals))
        for xa, xb in ((lay.x0, lay.x0 + (lay.x1 - lay.x0) / 4), (lay.x1 - (lay.x1 - lay.x0) / 4, lay.x1)):
            self.assertTrue(any(is_mean(px(img, x, y + dy)) for x in range(int(xa) + 2, int(xb) - 2)
                                for dy in (-1, 0, 1)))

    def test_edges_are_tight_no_big_empty_margins(self):
        lay, img = self.draw()
        w, h = lay.w, lay.h
        self.assertLess(lay.x0, 0.09 * w)
        self.assertGreater(lay.x1, 0.985 * w)
        self.assertGreater(lay.y1, 0.88 * h)
        self.assertLess(lay.y0, 0.20 * h)

    def test_isolated_point_is_drawn(self):
        t = T0 + 1800
        mkdb(self.db, [(T0 + 60, 12.0, 745.0, 60.0, 21.0), (t, 15.0, 745.0, 60.0, 21.0), (T0 + 3500, 18.0, 745.0, 60.0, 21.0)])
        lay, img = self.draw()
        self.assertTrue(find_near(img, self.X(lay, t), lay.Y(15.0), is_data, r=2))

    def test_single_record(self):
        mkdb(self.db, [(T0 + 1800, 15.0, 745.0, 60.0, 21.0)])
        lay, img = self.draw()
        self.assertTrue(find_near(img, self.X(lay, T0 + 1800), lay.Y(15.0), is_data, r=2))
        self.assertGreaterEqual(lay.hi - lay.lo, 2.0)

    def test_dense_data_keeps_spikes(self):
        """Секунда на запись: на пиксель приходится 3 точки; кратковременный выброс не должен пропасть."""
        spike = T0 + 1801
        rows = [(t, 20.0 if t == spike else 10.0, 745.0, 60.0, 21.0) for t in range(T0, T0 + 3600)]
        mkdb(self.db, rows)
        lay, img = self.draw()
        self.assertTrue(find_near(img, self.X(lay, spike), lay.Y(20.0) + 3, is_data, r=2))
        self.assertTrue(find_near(img, self.X(lay, T0 + 900), lay.Y(10.0), is_data, r=2))
        # вблизи выброса линия вертикальна: между 10 и 20 есть закрашенные пиксели
        mid = lay.Y(15.0)
        self.assertTrue(any(is_data(px(img, self.X(lay, spike) + dx, mid)) for dx in range(-2, 3)))

    def test_four_sensors_use_their_own_columns(self):
        f = lambda i, t: (5.0, 745.0 + (t - T0) / 3600.0, 40.0 + 40 * (t - T0) / 3600.0, 22.0)
        mkdb(self.db, self.rows(self.START, self.END, f=f))
        for column, col in (("BMP280_press", 2), ("HTU21D_hum", 3)):
            with self.subTest(column=column):
                lay, img = self.draw(column)
                rows = self.rows(self.START, self.END, f=f)
                for r in (rows[2], rows[len(rows) // 2], rows[-2]):
                    self.assertTrue(find_near(img, self.X(lay, r[0]), lay.Y(r[col]), is_data), (column, r[0] - T0))


class TestPerformance(Base):
    @unittest.skipIf(os.environ.get("WP_SKIP_PERF"), "пропущено (WP_SKIP_PERF)")
    def test_year_of_data_is_fast_and_light(self):
        n = 365 * 720
        end = int(time.time())
        start = end - n * 120
        rows = ((start + i * 120, 5.0 + (i % 50) / 10, 745.0 + (i % 70) / 10, 60.0 + i % 30, 21.0 + (i % 9) / 10) for i in range(n))
        mkdb(self.db, rows)
        d = self.tmp + "/a"
        os.mkdir(d)
        before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        p = run(["all", "range", str(start), str(end), self.db, "-O", d], timeout=300)
        self.assertEqual(p.returncode, 0, p.stderr)
        rss = max(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, before) / 1024.0
        print("\n  год данных, 4 графика: %.2f с, %.1f МБ ОЗУ" % (p.elapsed, rss), file=sys.stderr)
        self.assertLess(rss, 120)
        self.assertLess(p.elapsed, 60)
        self.assertEqual(len(os.listdir(d)), 4)


if __name__ == "__main__":
    unittest.main(verbosity=1)
