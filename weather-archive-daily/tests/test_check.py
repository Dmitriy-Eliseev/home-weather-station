#!/usr/bin/env python3
# Program:   weather-archive-daily
# File:      test_check.py
# Created:   2026-11-17
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-archive-check.  Запуск:  python3 tests/test_check.py ./weather-archive-check"""

import os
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
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.argv = [sys.argv[0]]

os.environ["TZ"] = "Europe/Moscow"
time.tzset()

PLOTS = ["temperature_ds18b20.png", "pressure_bmp280.png", "humidity_htu21d.png", "temperature_bmp280_htu21d.png"]
FAKE = '''#!/bin/bash
echo "archiver $*" >> "$FAKE_LOG"
[[ -n "$FAKE_RC" ]] && exit "$FAKE_RC"
echo report > "$REPORT_DIR/$1.txt"
mkdir -p "$PLOT_DIR/$1"
for f in %s; do echo png > "$PLOT_DIR/$1/$f"; done
''' % " ".join(PLOTS)
SCHEMA = ('CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,"DS18B20_temp" REAL,'
          '"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,"HTU21D_temp" REAL,'
          '"BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))')


def epoch(y, m, d, hh=0, mm=0, ss=0):
    return int(time.mktime((y, m, d, hh, mm, ss, 0, 0, -1)))


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wc-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.log = self.tmp + "/calls.log"
        self.db = self.tmp + "/w.db"
        self.rep = self.tmp + "/report"
        self.plot = self.tmp + "/plots"
        os.makedirs(self.rep)
        os.makedirs(self.plot)
        self.archiver = self.tmp + "/fake-archiver"
        with open(self.archiver, "w") as f:
            f.write(FAKE)
        os.chmod(self.archiver, 0o755)
        self.mkdb([])

    def mkdb(self, stamps):
        if os.path.exists(self.db):
            os.remove(self.db)
        c = sqlite3.connect(self.db)
        c.execute(SCHEMA)
        c.executemany('INSERT INTO "Sensors data"("Timestamp","DS18B20_temp") VALUES (?,5.0)', [(s,) for s in stamps])
        c.commit()
        c.close()

    def make_archive(self, day, skip=()):
        with open(f"{self.rep}/{day}.txt", "w") as f:
            f.write("report")
        os.makedirs(f"{self.plot}/{day}", exist_ok=True)
        for p in PLOTS:
            if p not in skip:
                with open(f"{self.plot}/{day}/{p}", "w") as f:
                    f.write("png")

    def run_script(self, *a, now=epoch(2026, 11, 25, 1, 0, 0), env=None):
        e = dict(os.environ, FAKE_LOG=self.log, ARCHIVER=self.archiver, DB_PATH=self.db,
                 REPORT_DIR=self.rep, PLOT_DIR=self.plot, ARCHIVE_NOW=str(now))
        e.update(env or {})
        return subprocess.run([SCRIPT] + list(a), capture_output=True, text=True, env=e, timeout=60)

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return f.read().splitlines()

    # --- основные сценарии ---
    def test_complete_archive_nothing_to_do(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        self.make_archive("2026-11-24")
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn("уже есть", p.stdout)

    def test_missing_archive_with_data_creates_it(self):
        self.mkdb([epoch(2026, 11, 24, 10), epoch(2026, 11, 24, 10, 2)])
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])
        self.assertIn("2 записей", p.stdout)
        self.assertTrue(os.path.isfile(self.rep + "/2026-11-24.txt"))
        self.assertTrue(os.path.isfile(self.plot + "/2026-11-24/" + PLOTS[0]))

    def test_no_data_at_all_does_nothing(self):
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertIn("нет записей", p.stdout)

    def test_data_only_for_other_days_does_nothing(self):
        # сутки до и после вчерашних, а также ровно границы
        self.mkdb([epoch(2026, 11, 23, 23, 59, 59), epoch(2026, 11, 25, 0, 0, 0), epoch(2026, 11, 25, 0, 30)])
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [])

    def test_day_boundaries_are_inclusive_start_exclusive_end(self):
        self.mkdb([epoch(2026, 11, 24, 0, 0, 0)])
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])
        os.remove(self.log)
        os.remove(self.rep + "/2026-11-24.txt")                      # архив первой проверки не мешает второй
        self.mkdb([epoch(2026, 11, 24, 23, 59, 59)])
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])

    def test_partial_archive_is_completed(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        for skip in ([PLOTS[2]], PLOTS):
            with self.subTest(skip=skip):
                shutil.rmtree(self.plot + "/2026-11-24", ignore_errors=True)
                self.make_archive("2026-11-24", skip=skip)
                if os.path.exists(self.log):
                    os.remove(self.log)
                p = self.run_script()
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.calls(), ["archiver 2026-11-24"])
                self.assertIn("неполный", p.stdout)

    def test_missing_report_only_or_empty_files(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        self.make_archive("2026-11-24")
        os.remove(self.rep + "/2026-11-24.txt")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])
        os.remove(self.log)
        self.make_archive("2026-11-24")
        open(self.plot + "/2026-11-24/" + PLOTS[1], "w").close()     # пустой файл = неполный архив
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])

    def test_empty_report_counts_as_missing(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        self.make_archive("2026-11-24")
        open(self.rep + "/2026-11-24.txt", "w").close()
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])

    def test_second_run_is_idempotent(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        self.run_script()
        self.run_script()
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])

    def test_other_days_archive_does_not_count(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        self.make_archive("2026-11-23")
        self.run_script()
        self.assertEqual(self.calls(), ["archiver 2026-11-24"])

    # --- даты ---
    def test_yesterday_across_month_year_and_leap_boundaries(self):
        for now, day in ((epoch(2027, 1, 1, 0, 1), "2026-12-31"), (epoch(2026, 12, 1, 3), "2026-11-30"),
                         (epoch(2024, 3, 1, 3), "2024-02-29"), (epoch(2027, 3, 1, 23, 59), "2027-02-28")):
            with self.subTest(day=day):
                y, m, d = map(int, day.split("-"))
                self.mkdb([epoch(y, m, d, 12)])
                if os.path.exists(self.log):
                    os.remove(self.log)
                p = self.run_script(now=now, env={"MIN_DATE": "2020-01-01"})
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.calls(), ["archiver " + day])

    def test_explicit_date(self):
        self.mkdb([epoch(2026, 11, 20, 12)])
        p = self.run_script("2026-11-20")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), ["archiver 2026-11-20"])

    def test_today_or_future_date_refused(self):
        for d in ("2026-11-25", "2026-11-26"):
            p = self.run_script(d)
            self.assertEqual(p.returncode, 1)
            self.assertIn("ещё не закончились", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_bad_arguments(self):
        for a in (["вчера"], ["2026-02-30"], ["2026-1-1"], ["2026-11-15", "x"], ["2026-11-15;touch x"], ["-x"]):
            with self.subTest(args=a):
                p = self.run_script(*a)
                self.assertEqual(p.returncode, 2, p.stderr)
        p = self.run_script("--help")
        self.assertEqual(p.returncode, 0)
        self.assertIn("weather-archive-check", p.stdout)
        self.assertEqual(self.calls(), [])

    def test_unsynchronized_clock_is_refused(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        p = self.run_script(now=epoch(2025, 3, 1, 0, 0, 10))       # часы после включения без синхронизации
        self.assertEqual(p.returncode, 1)
        self.assertIn("несинхронизированное", p.stderr)
        self.assertEqual(self.calls(), [])

    # --- ошибки ---
    def test_archiver_failure(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        p = self.run_script(env={"FAKE_RC": "1"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("не полностью", p.stderr)

    def test_missing_archiver_or_db(self):
        for env, text in (({"ARCHIVER": self.tmp + "/nope"}, "/nope"), ({"DB_PATH": self.tmp + "/nope.db"}, "база данных")):
            with self.subTest(env=env):
                p = self.run_script(env=env)
                self.assertEqual(p.returncode, 1)
                self.assertIn(text, p.stderr)
        self.assertEqual(self.calls(), [])

    def test_not_a_database(self):
        with open(self.db, "w") as f:
            f.write("garbage" * 100)
        p = self.run_script()
        self.assertEqual(p.returncode, 1)
        self.assertIn("не удалось прочитать базу", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_database_is_not_modified(self):
        self.mkdb([epoch(2026, 11, 24, 12)])
        os.chmod(self.db, 0o444)
        with open(self.db, "rb") as f:
            before = f.read()
        mt = os.stat(self.db).st_mtime_ns
        p = self.run_script()
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(self.db, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.stat(self.db).st_mtime_ns, mt)
        self.assertEqual([n for n in os.listdir(self.tmp) if "journal" in n or n.endswith("-wal")], [])


class TestSystemd(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(HERE, name), encoding="utf-8") as f:
            return f.read()

    def test_service_settings(self):
        import re
        s = self.read("weather-archive-check.service")
        self.assertRegex(s, r"(?m)^Type=oneshot$")
        self.assertRegex(s, r"(?m)^ExecStart=@BINDIR@/weather-archive-check$")
        self.assertRegex(s, r"(?m)^After=time-sync.target$")
        self.assertRegex(s, r"(?m)^Wants=time-sync.target$")
        self.assertRegex(s, r"(?m)^WantedBy=multi-user.target$")

    @unittest.skipUnless(shutil.which("systemd-analyze"), "нет systemd-analyze")
    def test_verify(self):
        tmp = tempfile.mkdtemp(prefix="wc-units-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copy(SCRIPT, tmp + "/weather-archive-check")
        with open(tmp + "/weather-archive-check.service", "w", encoding="utf-8") as f:
            f.write(self.read("weather-archive-check.service").replace("@BINDIR@", tmp))
        p = subprocess.run(["systemd-analyze", "verify", tmp + "/weather-archive-check.service"],
                           capture_output=True, text=True, env=dict(os.environ, SYSTEMD_LOG_LEVEL="warning"))
        problems = [l for l in (p.stdout + p.stderr).splitlines()
                    if l.strip() and "weather-archive-check" in l and "RequiresMountsFor" not in l]
        self.assertEqual(problems, [], p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=1)
