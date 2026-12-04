#!/usr/bin/env python3
# Program:   weather-archive-daily
# File:      test_archive.py
# Created:   2026-11-17
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-archive-daily (скрипт, юниты systemd).

Запуск:  python3 tests/test_archive.py ./weather-archive-daily [путь_к_weather-reporter путь_к_weather-plot]

Основные проверки идут с поддельными программами, которые записывают свои аргументы;
если указаны настоящие weather-reporter и weather-plot, дополнительно проверяется
полный прогон на настоящих программах.
"""

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

args = [a for a in sys.argv[1:] if not a.startswith("-")]
if not args:
    sys.exit(__doc__)
SCRIPT = os.path.abspath(args[0])
REAL = [os.path.abspath(a) for a in args[1:3]] if len(args) >= 3 else None
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]

os.environ["TZ"] = "Europe/Moscow"
time.tzset()


def epoch(y, m, d, hh=0, mm=0, ss=0):
    return int(time.mktime((y, m, d, hh, mm, ss, 0, 0, -1)))


FAKE = '''#!/bin/bash
# поддельная программа: записывает аргументы, при необходимости создаёт файл/каталог результата
echo "{name} $*" >> "$FAKE_LOG"
rc_var="FAKE_{NAME}_RC"
{extra}
exit "${{!rc_var:-0}}"
'''
FAKE_REPORTER_EXTRA = '''for last; do :; done
echo report > "$last"'''
FAKE_PLOTTER_EXTRA = '''while [[ $# -gt 0 ]]; do [[ $1 == -O ]] && { touch "$2/temperature_ds18b20.png"; break; }; shift; done'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wa-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.log = self.tmp + "/calls.log"
        self.db = self.tmp + "/w.db"
        open(self.db, "w").close()
        self.rep_dir = self.tmp + "/report"
        self.plot_dir = self.tmp + "/plots"
        self.reporter = self.fake("reporter", FAKE_REPORTER_EXTRA)
        self.plotter = self.fake("plotter", FAKE_PLOTTER_EXTRA)

    def fake(self, name, extra):
        path = "%s/fake-%s" % (self.tmp, name)
        with open(path, "w") as f:
            f.write(FAKE.format(name=name, NAME=name.upper(), extra=extra))
        os.chmod(path, 0o755)
        return path

    def run_script(self, *a, now=None, env=None):
        e = dict(os.environ, FAKE_LOG=self.log, REPORTER=self.reporter, PLOTTER=self.plotter,
                 DB_PATH=self.db, REPORT_DIR=self.rep_dir, PLOT_DIR=self.plot_dir)
        if now is not None:
            e["ARCHIVE_NOW"] = str(now)
        e.update(env or {})
        return subprocess.run([SCRIPT] + list(a), capture_output=True, text=True, env=e, timeout=60)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()


class TestScript(Base):
    def test_regular_run_at_235955(self):
        p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            "reporter today %s %s/2026-11-17.txt" % (self.db, self.rep_dir),
            "plotter all day 2026-11-17 %s -O %s/2026-11-17" % (self.db, self.plot_dir),
        ])
        self.assertTrue(os.path.isfile(self.rep_dir + "/2026-11-17.txt"))
        self.assertTrue(os.path.isfile(self.plot_dir + "/2026-11-17/temperature_ds18b20.png"))
        self.assertIn("готов", p.stdout)

    def test_report_is_built_before_plots(self):
        self.run_script(now=epoch(2026, 11, 17, 23, 59, 55))
        self.assertEqual([c.split()[0] for c in self.calls()], ["reporter", "plotter"])

    def test_late_start_after_midnight_archives_previous_day(self):
        for hh, mm, ss in ((0, 0, 3), (0, 0, 0), (0, 4, 59)):
            with self.subTest(t="%02d:%02d:%02d" % (hh, mm, ss)):
                if os.path.exists(self.log):
                    os.remove(self.log)
                p = self.run_script(now=epoch(2026, 11, 18, hh, mm, ss))
                self.assertEqual(p.returncode, 0, p.stderr)
                start, end = epoch(2026, 11, 17), epoch(2026, 11, 18)
                self.assertEqual(self.calls(), [
                    "reporter range %d %d %s %s/2026-11-17.txt" % (start, end, self.db, self.rep_dir),
                    "plotter all day 2026-11-17 %s -O %s/2026-11-17" % (self.db, self.plot_dir),
                ])
                self.assertIn("после полуночи", p.stdout)

    def test_five_minutes_after_midnight_is_a_new_day(self):
        for now in (epoch(2026, 11, 18, 0, 5, 0), epoch(2026, 11, 18, 12, 0, 0), epoch(2026, 11, 18, 23, 59, 55)):
            if os.path.exists(self.log):
                os.remove(self.log)
            p = self.run_script(now=now)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(self.calls()[0], "reporter today %s %s/2026-11-18.txt" % (self.db, self.rep_dir))

    def test_month_and_year_boundaries(self):
        p = self.run_script(now=epoch(2027, 1, 1, 0, 0, 2))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("plotter all day 2026-12-31 ", self.calls()[1])
        p = self.run_script("2024-02-29")                                  # високосный день
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("reporter range %d %d " % (epoch(2024, 2, 29), epoch(2024, 3, 1)), self.calls()[-2])

    def test_explicit_date(self):
        p = self.run_script("2026-11-15", now=epoch(2026, 11, 17, 12))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            "reporter range %d %d %s %s/2026-11-15.txt" % (epoch(2026, 11, 15), epoch(2026, 11, 16), self.db, self.rep_dir),
            "plotter all day 2026-11-15 %s -O %s/2026-11-15" % (self.db, self.plot_dir),
        ])

    def test_bad_arguments(self):
        for a in (["вчера"], ["2026-02-30"], ["2026-13-01"], ["2026-1-1"], ["15.11.2026"], ["2026-11-15", "x"],
                  ["2026-11-15;touch x"], ["-x"]):
            with self.subTest(args=a):
                p = self.run_script(*a)
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertEqual(self.calls(), [])
        p = self.run_script("--help")
        self.assertEqual(p.returncode, 0)
        self.assertIn("weather-archive-daily", p.stdout)
        self.assertIn("ГГГГ-ММ-ДД", p.stdout)

    def test_reporter_failure_does_not_block_plots(self):
        p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55), env={"FAKE_REPORTER_RC": "1"})
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("weather-reporter завершился с кодом 1", p.stderr)
        self.assertNotIn("готов", p.stdout)

    def test_plot_failure_is_reported(self):
        p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55), env={"FAKE_PLOTTER_RC": "1"})
        self.assertEqual(p.returncode, 1)
        self.assertTrue(os.path.isfile(self.rep_dir + "/2026-11-17.txt"))
        self.assertIn("weather-plot завершился с кодом 1", p.stderr)

    def test_both_fail(self):
        p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55), env={"FAKE_REPORTER_RC": "1", "FAKE_PLOTTER_RC": "1"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("не полностью", p.stderr)

    def test_missing_programs_or_database(self):
        for env, text in (({"REPORTER": self.tmp + "/nope"}, "/nope"),
                          ({"PLOTTER": self.tmp + "/nope"}, "/nope"),
                          ({"DB_PATH": self.tmp + "/nope.db"}, "база данных")):
            with self.subTest(env=env):
                p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55), env=env)
                self.assertEqual(p.returncode, 1)
                self.assertIn(text, p.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(os.path.exists(self.rep_dir))

    def test_cannot_create_directories(self):
        with open(self.tmp + "/file", "w") as f:
            f.write("x")
        p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55), env={"REPORT_DIR": self.tmp + "/file/sub"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("каталоги", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_rerun_overwrites_and_keeps_going(self):
        for _ in range(2):
            p = self.run_script(now=epoch(2026, 11, 17, 23, 59, 55))
            self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.calls()), 4)


class TestSystemd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wa-units-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def read(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return f.read()

    def test_timer_settings(self):
        t = self.read("weather-archive-daily.timer")
        self.assertRegex(t, r"(?m)^OnCalendar=\*-\*-\* 23:59:55$")
        self.assertRegex(t, r"(?m)^AccuracySec=1s$")           # без этого запуск может сдвинуться до минуты
        self.assertRegex(t, r"(?m)^Persistent=false$")
        self.assertRegex(t, r"(?m)^WantedBy=timers.target$")
        self.assertRegex(t, r"(?m)^Unit=weather-archive-daily.service$")

    def test_service_settings(self):
        s = self.read("weather-archive-daily.service")
        self.assertRegex(s, r"(?m)^Type=oneshot$")
        self.assertRegex(s, r"(?m)^ExecStart=@BINDIR@/weather-archive-daily$")
        self.assertNotIn("[Install]", s)                         # запускает таймер, самой службе включение не нужно

    @unittest.skipUnless(shutil.which("systemd-analyze"), "нет systemd-analyze")
    def test_calendar_expression_fires_at_235955(self):
        p = subprocess.run(["systemd-analyze", "calendar", "--iterations=3", "*-*-* 23:59:55"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(re.findall(r"23:59:55", p.stdout)), 4)    # нормализованная форма + 3 срабатывания

    @unittest.skipUnless(shutil.which("systemd-analyze"), "нет systemd-analyze")
    def test_units_pass_systemd_analyze_verify(self):
        bindir = self.tmp + "/bin"
        os.mkdir(bindir)
        shutil.copy(SCRIPT, bindir + "/weather-archive-daily")
        for name in ("weather-archive-daily.service", "weather-archive-daily.timer"):
            with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as f:
                f.write(self.read(name).replace("@BINDIR@", bindir))
        p = subprocess.run(["systemd-analyze", "verify", self.tmp + "/weather-archive-daily.service",
                            self.tmp + "/weather-archive-daily.timer"], capture_output=True, text=True,
                           env=dict(os.environ, SYSTEMD_LOG_LEVEL="warning"))
        problems = [l for l in (p.stdout + p.stderr).splitlines()
                    if l.strip() and "weather-archive-daily" in l and "RequiresMountsFor" not in l]
        self.assertEqual(problems, [], p.stdout + p.stderr)


@unittest.skipUnless(REAL, "настоящие программы не указаны")
class TestRealPrograms(Base):
    """Полный прогон с настоящими weather-reporter и weather-plot."""

    def test_full_run(self):
        day0 = epoch(2026, 11, 14)
        c = sqlite3.connect(self.db)
        c.execute('CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,"DS18B20_temp" REAL,"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,"HTU21D_temp" REAL,"BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))')
        rows = [(t, 5 + (t % 600) / 100, 745.0 + (t % 300) / 100, 60.0, 21.0, 21.0, 21.0)
                for t in range(day0 + 60, day0 + 86400, 120) if not (day0 + 40000 < t < day0 + 50000)]
        c.executemany('INSERT INTO "Sensors data"("Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum","BMP280_temp","HTU21D_temp","BMP280_HTU21D_avg_temp") VALUES (?,?,?,?,?,?,?)', rows)
        c.commit()
        c.close()
        self.reporter, self.plotter = REAL
        p = self.run_script("2026-11-14")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = self.rep_dir + "/2026-11-14.txt"
        with open(report, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("Указанный диапазон времени", text)
        self.assertIn("Покрытие данными", text)                  # простой 10000 с - покрытие ниже 90 %
        names = sorted(os.listdir(self.plot_dir + "/2026-11-14"))
        self.assertEqual(names, ["humidity_htu21d.png", "pressure_bmp280.png",
                                 "temperature_bmp280_htu21d.png", "temperature_ds18b20.png"])
        for n in names:
            with open(self.plot_dir + "/2026-11-14/" + n, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        # без аргументов: текущие сутки (по настоящим часам)
        for d in (self.rep_dir, self.plot_dir):
            shutil.rmtree(d)
        p = self.run_script()
        self.assertEqual(p.returncode, 1)                       # данных за сегодня нет: отчёт пустой, графики не построены
        self.assertIn("weather-plot завершился с кодом 1", p.stderr)
        reports = os.listdir(self.rep_dir)                       # дата - сегодняшняя (или вчерашняя, если тест идёт сразу после полуночи)
        self.assertEqual(len(reports), 1)
        self.assertRegex(reports[0], r"^\d{4}-\d\d-\d\d\.txt$")


if __name__ == "__main__":
    unittest.main(verbosity=1)
