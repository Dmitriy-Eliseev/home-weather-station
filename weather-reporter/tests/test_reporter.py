#!/usr/bin/env python3
# Program:   weather-reporter
# File:      test_reporter.py
# Created:   2026-11-14
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-reporter.

Запуск:  python3 tests/test_reporter.py ./weather-reporter [путь_к_старой_версии]

Ожидаемый текст отчёта и числа считаются здесь, независимо от программы
(math.fsum, Python-форматирование). Если указан второй аргумент (прежняя версия
на C++), отчёты обеих программ дополнительно сверяются между собой.
"""
import math
import os
import random
import re
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

_args = [a for a in sys.argv[1:] if not a.startswith("-")]
if not _args:
    sys.exit(__doc__)
BIN = os.path.abspath(_args[0])
ORIG = os.path.abspath(_args[1]) if len(_args) > 1 else None
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]

os.environ["TZ"] = "Europe/Moscow"
time.tzset()

SCHEMA = '''CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,"DS18B20_temp" REAL,"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,"HTU21D_temp" REAL,"BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))'''
INS = 'INSERT INTO "Sensors data"("Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum","BMP280_temp","HTU21D_temp","BMP280_HTU21D_avg_temp") VALUES (?,?,?,?,?,?,?)'

# (полное имя, короткое имя, единица, средний род)
SENS = [
    ("Температура на улице (DS18B20)", "Температура на улице", "°C", False),
    ("Атмосферное давление (BMP280)", "Атмосферное давление", "мм рт. ст.", True),
    ("Влажность воздуха (HTU21D)", "Влажность воздуха", "%", False),
    ("Средняя температура в помещении (BMP280 & HTU21D)", "Температура в помещении", "°C", False),
]
BAR = "----------------------------------------------------------------"


def mkdb(path, rows):
    """rows: (ts, улица, давление, влажность, помещение)"""
    if os.path.exists(path):
        os.remove(path)
    c = sqlite3.connect(path)
    c.execute(SCHEMA)
    c.executemany(INS, ((ts, a, b, h, t, t, t) for ts, a, b, h, t in rows))
    c.commit()
    c.close()


def make_rows(now0, n=1920, seed=1, digits=3, step=1800, offset=300):
    """По умолчанию запись раз в 30 минут со сдвигом на 300 с, чтобы границы периодов не попадали на записи."""
    rnd = random.Random(seed)

    def v(lo, hi):
        return None if rnd.random() < 0.05 else round(rnd.uniform(lo, hi), digits)

    return [(now0 - step * i - offset, v(-15, 25), v(730, 770), v(30, 90), v(18, 24)) for i in range(n)]


def f2(x):
    s = "%.2f" % x
    return "0.00" if s == "-0.00" else s


def tstr(ts, sec):
    return time.strftime("%d.%m.%Y %H:%M:%S" if sec else "%d.%m.%Y %H:%M", time.localtime(ts))


def agg(rows, idx):
    vals = [r[idx] for r in rows if isinstance(r[idx], (int, float)) and math.isfinite(r[idx])]
    if not vals:
        return None
    return len(vals), math.fsum(vals) / len(vals), min(vals), max(vals)


def cov_pct(n, secs):
    """Покрытие, %: полученные записи от ожидаемых (одна запись в 120 с), не более 100."""
    return min(100.0, 100.0 * n / (secs / 120.0))


def cov_text(n, secs):
    """Ожидаемая строка о покрытии (None, если покрытие 90 % и выше)."""
    s = "%.2f" % cov_pct(n, secs)
    return "Покрытие данными: %s%%" % s if float(s) < 90 else None


def cov_variable(n, lo, hi):
    """Длина периода известна неточно (от lo до hi секунд): строка с <COV> и границы значения."""
    a, b = cov_text(n, lo), cov_text(n, hi)
    assert (a is None) == (b is None), "покрытие у границы 90 %: тест неоднозначен"
    if a is None:
        return None, None
    return "Покрытие данными: <COV>", (cov_pct(n, hi), cov_pct(n, lo))


def exp_simple(desc, rows, cov=None):
    L = ["      Статистика по погоде", "=================================",
         "Расчет для периода:", "  " + desc, "---------------------------------", "Диапазон данных:"]
    if rows:
        L += ["  с   " + tstr(min(r[0] for r in rows), False), "  по  " + tstr(max(r[0] for r in rows), False)]
    else:
        L += ["  Данные отсутствуют в запрошенном диапазоне."]
    if cov:
        L.append(cov)
    L += ["---------------------------------", "Время генерации:", "  <NOW>",
          "=================================", ""]
    for i, (_, short, unit, neuter) in enumerate(SENS):
        L.append(short + ":")
        a = agg(rows, i + 1)
        if a is None:
            L.append("  Данные отсутствуют.")
        else:
            w = ("Среднее:      ", "Минимальное:  ", "Максимальное: ") if neuter else \
                ("Средняя:      ", "Минимальная:  ", "Максимальная: ")
            for label, val in zip(w, (a[1], a[2], a[3])):
                L.append("  %s%s %s" % (label, f2(val), unit))
        L.append("")
    return "\n".join(L) + "\n"


def exp_detailed(desc, start, end, rows, cov=None):
    L = ["Отчет о погодных данных", "======================", "",
         "Запрошенный период: " + desc,
         "  Начало: %s (%d)" % (tstr(start, True), start),
         "  Окончание: %s (%d)" % (tstr(end, True), end), "", "Реальный диапазон данных:"]
    if rows:
        a, b = min(r[0] for r in rows), max(r[0] for r in rows)
        L += ["  Начало: %s (%d)" % (tstr(a, True), a), "  Окончание: %s (%d)" % (tstr(b, True), b)]
    else:
        L += ["  Данные отсутствуют в запрошенном диапазоне."]
    if cov:
        L.append(cov)
    L += [BAR, ""]
    for i, (full, _, _, _) in enumerate(SENS):
        L.append(full + ":")
        a = agg(rows, i + 1)
        if a is None:
            L.append("  Данные отсутствуют.")
        else:
            L += ["  Количество записей: %d" % a[0], "  Среднее значение: " + f2(a[1]),
                  "  Минимальное значение: " + f2(a[2]), "  Максимальное значение: " + f2(a[3])]
        L.append("")
    L += [BAR, "Отчет сгенерирован: <NOW>"]
    return "\n".join(L) + "\n"


_NOW_RE = re.compile(r"(Время генерации:\n  |Отчет сгенерирован: )(\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d)")


_COV_RE = re.compile(r"Покрытие данными: (\d+\.\d\d)%")


def norm(text, cov=None):
    """Подставляет <NOW> вместо времени генерации (проверяя, что оно свежее)."""
    def sub(m):
        t = time.mktime(time.strptime(m.group(2), "%d.%m.%Y %H:%M:%S"))
        assert abs(time.time() - t) < 15, "время генерации отчёта неверное: " + m.group(2)
        return m.group(1) + "<NOW>"
    text = _NOW_RE.sub(sub, text)
    if cov:                      # длина периода известна неточно: значение должно быть в пределах cov
        def sub_cov(m):
            v = float(m.group(1))
            assert cov[0] - 0.011 <= v <= cov[1] + 0.011, "покрытие вне ожидаемых пределов: %s" % v
            return "Покрытие данными: <COV>"
        text = _COV_RE.sub(sub_cov, text)
    return text


def run(args, cwd=None, timeout=90):
    t = time.time()
    p = subprocess.run([BIN] + args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    p.elapsed = time.time() - t
    return p


class Base(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wsr-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = self.tmp + "/w.db"
        self.out = self.tmp + "/out.txt"

    def read(self):
        with open(self.out, encoding="utf-8") as f:
            return f.read()


class TestReports(Base):
    def setUp(self):
        super().setUp()
        self.now0 = int(time.time())
        self.rows = make_rows(self.now0)
        mkdb(self.db, self.rows)

    def window(self, start):
        return [r for r in self.rows if r[0] >= start]

    def test_presets_simple(self):
        midnight = int(time.mktime(time.localtime(self.now0)[:3] + (0, 0, 0, 0, 0, -1)))
        cases = [("1h", "Последний 1 час", 3600), ("24h", "Последние сутки", 86400),
                 ("7d", "Последние 7 дней", 7 * 86400), ("31d", "Последний месяц (31 день)", 31 * 86400),
                 ("today", "С начала текущих суток", None)]
        for mode, desc, secs in cases:
            with self.subTest(mode=mode):
                sel = self.window(midnight if secs is None else self.now0 - secs)
                if secs is None:     # длина периода зависит от момента запуска (до 20 с)
                    cov, bounds = cov_variable(len(sel), self.now0 - midnight, self.now0 - midnight + 20)
                else:
                    cov, bounds = cov_text(len(sel), secs), None
                p = run([mode, self.db, self.out])
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(norm(self.read(), bounds), exp_simple(desc, sel, cov))

    def test_range_detailed_and_inclusive_bounds(self):
        a, b = self.rows[100][0], self.rows[50][0]        # обе границы - ровно на записях
        sel = [r for r in self.rows if a <= r[0] <= b]
        p = run(["range", str(a), str(b), self.db, self.out, "-D"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(norm(self.read()),
                         exp_detailed("Указанный диапазон времени", a, b, sel, cov_text(len(sel), b - a)))
        self.assertEqual(len(sel), 51)

    def test_from(self):
        a = self.now0 - 5 * 3600
        p = run(["from", str(a), self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        sel = self.window(a)
        cov, bounds = cov_variable(len(sel), 5 * 3600, 5 * 3600 + 20)
        self.assertEqual(norm(self.read(), bounds), exp_simple("С указанного времени до настоящего момента", sel, cov))

    def test_empty_range(self):
        p = run(["range", "1000", "2000", self.db, self.out])
        self.assertEqual(p.returncode, 0)
        self.assertIn("нет данных", p.stderr)
        self.assertEqual(norm(self.read()), exp_simple("Указанный диапазон времени", [], cov_text(0, 1000)))
        self.assertIn("Покрытие данными: 0.00%", self.read())

    def test_verbose_prints_report(self):
        p = run(["1h", "-v", self.db, self.out])
        self.assertEqual(p.returncode, 0)
        self.assertIn("Статистика по погоде", p.stdout)
        self.assertIn("Отчёт сохранён:", p.stdout)
        p = run(["1h", self.db, self.out])
        self.assertNotIn("Статистика по погоде", p.stdout)

    @unittest.skipUnless(ORIG, "прежняя версия не указана")
    def test_same_as_original(self):
        # Значения с одним знаком после точки: на «границах округления» (например, 730.495)
        # прежняя версия из-за float округляет неверно (730.49), и сравнение было бы ложным.
        # Данные плотные (запись раз в 2 минуты, покрытие около 100 %), чтобы строки о покрытии
        # не было: в прежней версии её нет.
        mkdb(self.db, make_rows(self.now0, n=31 * 720 + 100, digits=1, step=120, offset=60))
        for mode in ("1h", "24h", "7d", "31d"):
            out_new, out_old = self.tmp + "/new.txt", self.tmp + "/old.txt"
            self.assertEqual(run([mode, self.db, out_new]).returncode, 0)
            p = subprocess.run([ORIG, mode, self.db, out_old], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            with self.subTest(mode=mode):
                self.assert_same_up_to_ties(norm(open(out_new, encoding="utf-8").read()),
                                            norm(open(out_old, encoding="utf-8").read()))

    def assert_same_up_to_ties(self, new, old):
        """Тексты совпадают; числа могут отличаться не более чем на 0.01: при плотных данных среднее
        иногда попадает ровно на границу округления (5.575), и прежняя версия из-за float
        округляет в другую сторону."""
        nl, ol = new.split("\n"), old.split("\n")
        self.assertEqual(len(nl), len(ol))
        num = re.compile(r"-?\d+\.\d\d")
        for a, b in zip(nl, ol):
            ta, tb = num.split(a), num.split(b)
            self.assertEqual(ta, tb, "текст строки различается")
            for x, y in zip(num.findall(a), num.findall(b)):
                self.assertLessEqual(abs(float(x) - float(y)), 0.0101, "%r != %r" % (a, b))


class TestValues(Base):
    def test_null_text_and_infinity_are_ignored(self):
        now0 = int(time.time())
        rows = [(now0 - 100, 5.0, 750.0, 50.0, 20.0), (now0 - 200, None, None, None, None),
                (now0 - 300, "abc", 760.0, float("inf"), 21.0)]
        mkdb(self.db, rows)
        self.assertEqual(run(["1h", self.db, self.out]).returncode, 0)
        self.assertEqual(norm(self.read()), exp_simple("Последний 1 час", rows, cov_text(len(rows), 3600)))

    def test_all_null_sensor(self):
        now0 = int(time.time())
        rows = [(now0 - 100, None, 750.0, 50.0, 20.0), (now0 - 200, None, 751.0, 51.0, 21.0)]
        mkdb(self.db, rows)
        run(["1h", self.db, self.out])
        text = self.read()
        self.assertIn("Температура на улице:\n  Данные отсутствуют.\n", text)
        self.assertEqual(norm(text), exp_simple("Последний 1 час", rows, cov_text(len(rows), 3600)))

    def test_rounding_and_negative_zero(self):
        now0 = int(time.time())
        mkdb(self.db, [(now0 - 60, -0.004, 744.865, 61.0, 20.015)])
        run(["1h", self.db, self.out])
        text = self.read()
        self.assertIn("Средняя:      0.00 °C", text)            # не «-0.00»
        self.assertIn("Среднее:      744.87 мм рт. ст.", text)   # float дал бы 744.86
        self.assertIn("20.02 °C", text)                          # float дал бы 20.01


class TestWorkday(Base):
    """Режим workday: начало рабочего дня берётся из workday_start в файле настроек."""

    def setUp(self):
        super().setUp()
        self.now0 = int(time.time())
        self.rows = make_rows(self.now0, n=400)
        mkdb(self.db, self.rows)
        self.conf = self.tmp + "/weather-mail.conf"

    def config(self, text):
        with open(self.conf, "w", encoding="utf-8") as f:
            f.write(text)

    def check(self, start, desc, args_extra=()):
        """Отчёт за период от start (Epoch) до сейчас совпадает с ожидаемым."""
        p = run(["workday", "-c", self.conf] + list(args_extra) + [self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        sel = [r for r in self.rows if r[0] >= start]
        cov, bounds = cov_variable(len(sel), self.now0 - start, self.now0 - start + 20)
        self.assertEqual(norm(self.read(), bounds), exp_simple(desc, sel, cov))

    @staticmethod
    def local_ts(day_shift, h, m, s=0):
        lt = time.localtime()
        return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + day_shift, h, m, s, 0, 0, -1)))

    def test_start_already_passed_today(self):
        t = (self.now0 - 7200) // 60 * 60                    # 2 часа назад, с точностью до минуты
        self.config("[general]\nworkday_start = %s\n" % time.strftime("%H:%M", time.localtime(t)))
        self.check(t, "С начала рабочего дня (%s)" % time.strftime("%H:%M", time.localtime(t)))

    def test_start_not_yet_reached_means_yesterday(self):
        t = (self.now0 + 7200) // 60 * 60                    # через 2 часа: рабочий день начался вчера
        hhmm = time.strftime("%H:%M", time.localtime(t))
        self.config("[general]\nworkday_start = %s\n" % hhmm)
        self.check(t - 86400, "С начала рабочего дня (%s)" % hhmm)

    def test_default_is_0600(self):
        self.config("[general]\npoll_interval = 60\n")
        start = self.local_ts(0, 6, 0)
        if start > self.now0:
            start = self.local_ts(-1, 6, 0)
        self.check(start, "С начала рабочего дня (06:00)")

    def test_default_when_standard_config_missing(self):
        if os.path.exists("/etc/weather-mail.conf"):
            self.skipTest("на этой машине есть /etc/weather-mail.conf")
        p = run(["workday", self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("(06:00)", self.read())

    def test_seconds_in_value_and_in_title(self):
        self.config("[general]\nworkday_start = 07:05:09\n")
        start = self.local_ts(0, 7, 5, 9)
        if start > self.now0:
            start = self.local_ts(-1, 7, 5, 9)
        self.check(start, "С начала рабочего дня (07:05:09)")

    def test_ini_parsing_details(self):
        """Берётся [general]; ключ без учёта регистра; разделитель ':'; комментарии и чужие разделы."""
        self.config("# комментарий\n[mail]\npassword = p@ss:word=1\nworkday_start = 23:59\n\n"
                    "[general]\n; ещё комментарий\n   workday_start = 01:01\nWorkDay_Start :  7:05  \n"
                    "[other]\nworkday_start = 03:03\n")
        start = self.local_ts(0, 7, 5)
        if start > self.now0:
            start = self.local_ts(-1, 7, 5)
        self.check(start, "С начала рабочего дня (07:05)")

    def test_long_lines_are_skipped(self):
        self.config("[mail]\npassword = " + "x" * 5000 + "\n[general]\nworkday_start = 08:30\n")
        start = self.local_ts(0, 8, 30)
        if start > self.now0:
            start = self.local_ts(-1, 8, 30)
        self.check(start, "С начала рабочего дня (08:30)")

    def test_detailed_flag(self):
        self.config("[general]\nworkday_start = 06:00\n")
        p = run(["workday", "-D", "-c", self.conf, self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("С начала рабочего дня (06:00)", self.read())
        self.assertIn(BAR, self.read())

    def test_invalid_value(self):
        for bad in ("25:00", "06:60", "6", "abc", "", "06:00:60", "-1:00", "006:00"):
            with self.subTest(value=bad):
                self.config("[general]\nworkday_start = %s\n" % bad)
                p = run(["workday", "-c", self.conf, self.db, self.out])
                self.assertEqual(p.returncode, 1)
                self.assertIn("workday_start", p.stderr)
                self.assertFalse(os.path.exists(self.out))

    def test_config_errors(self):
        p = run(["workday", "-c", self.tmp + "/nope.conf", self.db, self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("файл настроек", p.stderr)
        p = run(["workday", self.db, self.out, "-c"])
        self.assertEqual(p.returncode, 2)

    def test_config_not_read_in_other_modes(self):
        p = run(["1h", "-c", self.tmp + "/nope.conf", self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)


class TestCoverage(Base):
    """Строка «Покрытие данными» выводится только при покрытии ниже 90 %."""

    def report(self, rows, args=("24h",)):
        mkdb(self.db, rows)
        p = run(list(args) + [self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        return self.read()

    @staticmethod
    def dense(count, now0=None):
        """Записи раз в 2 минуты, самая свежая - минуту назад."""
        now0 = now0 or int(time.time())
        return [(now0 - 60 - 120 * i, 5.0 + i % 7 / 10, 740.0 + i % 11 / 10, 60.0, 20.0) for i in range(count)]

    def test_full_and_excess_coverage_not_shown(self):
        now0 = int(time.time())
        every_minute = [(now0 - 30 - 60 * i, 5.0, 740.0, 60.0, 20.0) for i in range(1440)]   # 200 %
        for name, rows in (("720 записей (100 %)", self.dense(720)), ("1440 записей (200 %)", every_minute)):
            with self.subTest(name):
                self.assertNotIn("Покрытие", self.report(rows))

    def test_example_value_and_position(self):
        rows = self.dense(603)                                   # 603 / 720 = 83.75 %
        text = self.report(rows)
        self.assertIn("\nПокрытие данными: 83.75%\n", text)
        self.assertEqual(norm(text), exp_simple("Последние сутки", rows, "Покрытие данными: 83.75%"))
        lines = text.splitlines()                                # сразу после диапазона данных
        self.assertTrue(lines[lines.index("Покрытие данными: 83.75%") - 1].startswith("  по  "))
        self.assertEqual(lines[lines.index("Покрытие данными: 83.75%") + 1], "---------------------------------")

    def test_threshold_is_90_percent(self):
        self.assertNotIn("Покрытие", self.report(self.dense(648)))                    # ровно 90.00 %
        self.assertIn("Покрытие данными: 89.86%", self.report(self.dense(647)))       # 647 / 720

    def test_detailed_report_after_outage(self):
        now0 = int(time.time())
        a, b = now0 - 86400, now0
        rows = [(a + 60 + 120 * i, 5.0, 740.0 + i % 9 / 10, 60.0, 20.0) for i in range(718)]
        rows = [r for r in rows if not (a + 30000 <= r[0] < a + 30000 + 6 * 3600)]    # простой 6 часов
        self.assertLess(cov_pct(len(rows), b - a), 90)
        text = self.report(rows, ("range", str(a), str(b), "-D"))
        self.assertEqual(norm(text), exp_detailed("Указанный диапазон времени", a, b, rows, cov_text(len(rows), b - a)))

    def test_averages_do_not_depend_on_coverage_line(self):
        """Метод расчёта не менялся: те же записи дают те же числа, строка лишь добавляется."""
        rows = self.dense(603)
        text = self.report(rows)
        self.assertEqual(norm(text).replace("Покрытие данными: 83.75%\n", ""),
                         exp_simple("Последние сутки", rows))


class TestArguments(Base):
    def setUp(self):
        super().setUp()
        mkdb(self.db, make_rows(int(time.time()), n=20))

    def assert_usage_error(self, args):
        before = set(os.listdir(self.tmp))
        p = run(args, cwd=self.tmp)
        self.assertEqual(p.returncode, 2, (args, p.stderr))
        self.assertEqual(set(os.listdir(self.tmp)), before, "при ошибке аргументов файлы создаваться не должны")
        return p

    def test_bad_arguments(self):
        future = str(int(time.time()) + 10000)
        for args in ([], ["bogus"], ["24h", "-X"], ["range"], ["range", "1"], ["range", "a", "b"],
                     ["range", "5", "3", self.db, self.out], ["range", "5", "5", self.db, self.out],
                     ["range", "-5", "3"], ["from"], ["from", "abc"], ["from", "12x"],
                     ["from", future, self.db, self.out], ["24h", "a", "b", "c"], ["24h"] + ["x"] * 9):
            with self.subTest(args=args):
                self.assert_usage_error(args)

    def test_help_and_version(self):
        p = run(["--help"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("Использование:", p.stdout)
        p = run(["24h", "--version"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("weather-reporter", p.stdout)

    def test_detailed_flag_in_any_position(self):
        for args in (["-D", "24h", self.db, self.out], ["24h", "-D", self.db, self.out],
                     ["24h", self.db, "-D", self.out], ["24h", self.db, self.out, "-D"],
                     ["24h", self.db, self.out, "--detailed"]):
            with self.subTest(args=args):
                if os.path.exists(self.out):
                    os.remove(self.out)
                self.assertEqual(run(args).returncode, 0)
                self.assertTrue(self.read().startswith("Отчет о погодных данных"))
                self.assertEqual(sorted(os.listdir(self.tmp)), ["out.txt", "w.db"])

    def test_double_dash_allows_dash_paths(self):
        p = run(["24h", "--", self.db, "-out.txt"], cwd=self.tmp)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("-out.txt", os.listdir(self.tmp))


class TestRobustness(Base):
    def test_missing_database_creates_nothing(self):
        missing = self.tmp + "/nope.db"
        p = run(["24h", missing, self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("не удалось открыть базу данных", p.stderr)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_database_without_table(self):
        sqlite3.connect(self.db).close()
        p = run(["24h", self.db, self.out])
        self.assertEqual(p.returncode, 1)
        self.assertIn("no such table", p.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_waits_while_database_is_locked(self):
        mkdb(self.db, make_rows(int(time.time()), n=20))
        lock = sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)
        lock.execute("BEGIN EXCLUSIVE")
        def release():
            lock.execute("ROLLBACK")
            lock.close()
        threading.Timer(1.5, release).start()
        p = run(["24h", self.db, self.out])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreater(p.elapsed, 1.2)
        self.assertLess(p.elapsed, 8)

    def test_report_directory_missing(self):
        mkdb(self.db, make_rows(int(time.time()), n=5))
        p = run(["24h", self.db, self.tmp + "/nodir/out.txt"])
        self.assertEqual(p.returncode, 1)
        self.assertIn("не удалось создать файл отчёта", p.stderr)
        self.assertFalse(os.path.exists(self.tmp + "/nodir"))

    def test_atomic_write_keeps_old_report_on_failure(self):
        mkdb(self.db, make_rows(int(time.time()), n=5))
        with open(self.out, "w") as f:
            f.write("старый отчёт\n")
        os.mkdir(self.tmp + "/dir")
        p = run(["24h", self.db, self.tmp + "/dir"])      # каталог вместо файла: rename не пройдёт
        self.assertEqual(p.returncode, 1)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["dir", "out.txt", "w.db"], "временный файл не удалён")
        with open(self.out) as f:
            self.assertEqual(f.read(), "старый отчёт\n")

    def test_file_permissions_follow_umask(self):
        mkdb(self.db, make_rows(int(time.time()), n=5))
        um = os.umask(0)
        os.umask(um)
        self.assertEqual(run(["24h", self.db, self.out]).returncode, 0)
        self.assertEqual(os.stat(self.out).st_mode & 0o777, 0o666 & ~um)

    @unittest.skipIf(os.environ.get("WR_SKIP_PERF"), "WR_SKIP_PERF задан (например, сборка с санитайзерами)")
    def test_large_database_is_fast_and_light(self):
        now0 = int(time.time())
        n = 262800                                         # год записей раз в 2 минуты
        mkdb(self.db, ((now0 - 120 * i - 60, 3.5 + (i % 70) / 10, 744 + (i % 50) / 10, 50 + (i % 40), 20.5)
                       for i in range(n)))
        code = ("import resource,subprocess,sys;subprocess.run(sys.argv[1:],stdout=subprocess.DEVNULL);"
                "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")
        t = time.time()
        rss_kb = int(subprocess.run([sys.executable, "-I", "-c", code, BIN, "from", str(now0 - 400 * 86400),
                                     self.db, self.out], capture_output=True, text=True).stdout)
        elapsed = time.time() - t
        self.assertIn("Количество записей", run(["from", str(now0 - 400 * 86400), self.db, self.out, "-D"]) and self.read())
        self.assertIn("%d" % n, self.read())
        self.assertLess(rss_kb / 1024, 20, "расход памяти не должен зависеть от размера периода")
        # Порог щадящий: на Orange Pi Zero 2 год данных занимает около 3 с. Тест ловит
        # только грубые провалы (например, квадратичное время), а не медленное железо.
        self.assertLess(elapsed, 30)
        print("\n  год данных: %.2f с, %.1f МБ ОЗУ" % (elapsed, rss_kb / 1024), file=sys.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
