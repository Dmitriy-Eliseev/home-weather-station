# -*- coding: utf-8 -*-
# Program:   weather-bot
# File:      test_weather_bot.py
# Created:   2026-11-19
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-bot. Нужен только Python 3 (aiohttp не требуется: сеть подменена стабами)."""
import asyncio
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import types
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import weather_bot as wb  # noqa: E402

TOKEN = "123456789:AAEabcdefghijklmnopqrstuvwxyz012345"

FAKE_REPORTER = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
if os.environ.get("FAKE_SLEEP"):
    import time; time.sleep(float(os.environ["FAKE_SLEEP"]))
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write("reporter " + " ".join(a) + "\n")
if os.environ.get("FAKE_RC"):
    sys.stderr.write("Ошибка: тест\n"); sys.exit(int(os.environ["FAKE_RC"]))
paths = [x for x in a if x.startswith("/")]
out = paths[-1]
n = int(os.environ.get("FAKE_N", "5"))
text = "Расчет для периода: тест\nСреднее: 1.00\n" if n else "Данные отсутствуют в запрошенном диапазоне.\n"
open(out, "w", encoding="utf-8").write(text)
print(f"Отчёт сохранён: {out} (записей: {n})")
if n == 0:
    sys.stderr.write("Предупреждение: в заданном диапазоне нет данных\n")
'''

FAKE_PLOT = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write("plot " + " ".join(a) + "\n")
outdir = a[a.index("-O") + 1]
if os.environ.get("FAKE_PLOT_EMPTY"):
    sys.stderr.write("Предупреждение: нет данных для датчика DS18B20_temp\n"); sys.exit(1)
for n in os.environ.get("FAKE_PLOT_FILES", "temperature_ds18b20.png,pressure_bmp280.png,humidity_htu21d.png,temperature_bmp280_htu21d.png").split(","):
    open(os.path.join(outdir, n), "wb").write(b"\x89PNG fake")
'''


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="wbtest-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, src in (("weather-reporter", FAKE_REPORTER), ("weather-plot", FAKE_PLOT)):
            p = self.bin / name
            p.write_text(src)
            p.chmod(0o755)
        self.log = self.root / "calls.log"
        self.log.write_text("")
        self.env_backup = dict(os.environ)
        os.environ["FAKE_LOG"] = str(self.log)
        for k in ("FAKE_RC", "FAKE_N", "FAKE_SLEEP", "FAKE_PLOT_EMPTY", "FAKE_PLOT_FILES"):
            os.environ.pop(k, None)
        self.addCleanup(self._restore_env)
        self.tmp = self.root / "tmp" / "weather-bot"
        self.cfg = wb.Config(
            token=TOKEN, db=str(self.root / "w.db"),
            reporter=str(self.bin / "weather-reporter"), plotter=str(self.bin / "weather-plot"),
            text_archive=str(self.root / "arch"), plot_archive=str(self.root / "plots"),
            whitelist=str(self.root / "wl.conf"), tmp_dir=str(self.tmp), tool_timeout=5,
        )
        (self.root / "wl.conf").write_text("111  # тест\n")

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self.env_backup)

    def calls(self):
        return self.log.read_text().splitlines()


class TestPureFunctions(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(wb.parse_date("2026-11-05"), date(2026, 11, 5))
        self.assertEqual(wb.parse_date(" 05.11.2026 "), date(2026, 11, 5))
        self.assertEqual(wb.parse_date("5/1/2026"), date(2026, 1, 5))
        self.assertEqual(wb.parse_date("05.11.26"), date(2026, 11, 5))
        for bad in ("", "вчера", "30.02.2026", "2026-13-01", "../../etc/passwd", "05.11", "1.1.20266"):
            self.assertIsNone(wb.parse_date(bad), bad)

    def test_custom_period_past_range(self):
        p = wb.custom_period(date(2026, 11, 1), date(2026, 11, 3), today=date(2026, 11, 18))
        self.assertEqual(p.args[0], "range")
        start, end = int(p.args[1]), int(p.args[2])
        self.assertEqual(datetime.fromtimestamp(start), datetime(2026, 11, 1, 0, 0, 0))
        self.assertEqual(datetime.fromtimestamp(end), datetime(2026, 11, 3, 23, 59, 59))
        self.assertEqual(p.label, "01.11.2026 — 03.11.2026")

    def test_custom_period_until_today_uses_from(self):
        p = wb.custom_period(date(2026, 11, 17), date(2026, 11, 18), today=date(2026, 11, 18))
        self.assertEqual(p.args[0], "from")
        self.assertEqual(datetime.fromtimestamp(int(p.args[1])), datetime(2026, 11, 17, 0, 0, 0))

    def test_split_text(self):
        self.assertEqual(wb.split_text("abc"), ["abc"])
        text = "\n".join(["x" * 100] * 100)
        parts = wb.split_text(text, 1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual("\n".join(parts).replace("\n", ""), text.replace("\n", ""))
        self.assertEqual(wb.split_text("   "), ["—"])

    def test_format_weather(self):
        now = time.time()
        ts = int(now) - 30
        latest = {"DS18B20_temp": (ts, -3.04), "BMP280_press": (ts, 745.26),
                  "HTU21D_hum": (ts - 600, 82.0), "BMP280_HTU21D_avg_temp": None}
        text = wb.format_weather(latest, now, 10)
        self.assertIn("-3.04 °C", text)
        self.assertIn("745.26 мм рт. ст.", text)
        self.assertIn("82.00 %", text)
        self.assertEqual(wb.fmt_num(9.639), "9.64")
        self.assertEqual(wb.fmt_num(9.6), "9.60")
        self.assertEqual(wb.fmt_num(-0.001), "0.00")  # без «-0.00»
        self.assertIn("Температура в помещении: нет данных", text)
        self.assertNotIn("⚠️", text)
        self.assertIn("(на ", text)  # у влажности время отличается
        stale = wb.format_weather({"DS18B20_temp": (int(now) - 3 * 3600, 1.0)}, now, 10)
        self.assertIn("⚠️", stale)
        self.assertIn("3 ч", stale)
        self.assertEqual(wb.format_weather({k: None for k, *_ in wb.SENSORS}, now, 10), "В базе пока нет данных.")

    def test_human_age(self):
        self.assertEqual(wb.human_age(20), "менее минуты")
        self.assertEqual(wb.human_age(15 * 60), "15 мин")
        self.assertEqual(wb.human_age(3700), "1 ч 1 мин")
        self.assertEqual(wb.human_age(3 * 86400 + 5 * 3600), "3 сут 5 ч")


class TestConfig(Base):
    def write(self, body):
        p = self.root / "bot.conf"
        p.write_text(body)
        p.chmod(0o600)
        return str(p)

    def test_minimal_and_defaults(self):
        cfg = wb.load_config(self.write(f"[telegram]\ntoken = {TOKEN}\n"))
        self.assertEqual(cfg.token, TOKEN)
        self.assertEqual(cfg.db, "/weather_fs/weather_data.db")
        self.assertEqual(cfg.tmp_dir, "/tmp/weather-bot")
        self.assertTrue(cfg.free_proxies)

    def test_errors(self):
        for body in ("[telegram]\ntoken =\n", "[telegram]\ntoken = abc\n", "[general]\n",
                     f"[telegram]\ntoken = {TOKEN}\n[general]\ntool_timeout = x\n",
                     f"[telegram]\ntoken = {TOKEN}\n[paths]\ntmp_dir = /tmp\n",
                     f"[telegram]\ntoken = {TOKEN}\n[proxy]\nstatic_proxies = ftp://x:1\n",
                     f"[telegram]\ntoken = {TOKEN}\n[proxy]\nextra_sources = socks5 http://x\n"):
            with self.assertRaises(wb.ConfigError, msg=body):
                wb.load_config(self.write(body))
        with self.assertRaises(wb.ConfigError):
            wb.load_config(str(self.root / "missing.conf"))

    def test_proxy_options(self):
        cfg = wb.load_config(self.write(
            f"[telegram]\ntoken = {TOKEN}\n[proxy]\nfree_proxies = no\n"
            "static_proxies = socks5://1.2.3.4:1080, http://u:p@5.6.7.8:3128\n"
            "extra_sources =\n    socks5 https://example.org/a.txt\n"))
        self.assertFalse(cfg.free_proxies)
        self.assertEqual(cfg.static_proxies, ["socks5://1.2.3.4:1080", "http://u:p@5.6.7.8:3128"])
        self.assertEqual(cfg.extra_sources, [("socks5", "https://example.org/a.txt")])


class TestWhitelist(Base):
    def test_parse_and_reload(self):
        p = self.root / "wl2.conf"
        p.write_text("# комментарий\n\n111\n222   # Вася\nabc\n333 444\n")
        wl = wb.Whitelist(str(p))
        self.assertTrue(wl.allows(111) and wl.allows(222) and wl.allows(333))
        self.assertFalse(wl.allows(444))
        self.assertFalse(wl.allows(None))
        self.assertFalse(wl.allows("111"))
        p.write_text("555\n")
        os.utime(p, (time.time() + 5, time.time() + 5))
        self.assertTrue(wl.allows(555))
        self.assertFalse(wl.allows(111))

    def test_missing_file_denies_everyone(self):
        wl = wb.Whitelist(str(self.root / "nope"))
        self.assertFalse(wl.allows(111))


class TestDatabaseAndArchive(Base):
    def make_db(self, rows):
        con = sqlite3.connect(self.cfg.db)
        con.execute('CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE, "Timestamp" INTEGER UNIQUE, '
                    '"DS18B20_temp" REAL, "BMP280_press" REAL, "HTU21D_hum" REAL, "BMP280_temp" REAL, '
                    '"HTU21D_temp" REAL, "BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))')
        con.executemany('INSERT INTO "Sensors data" ("Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum",'
                        '"BMP280_HTU21D_avg_temp") VALUES (?,?,?,?,?)', rows)
        con.commit()
        con.close()

    def test_read_latest_skips_nulls(self):
        self.make_db([(100, 1.0, 740.0, 50.0, 20.0), (200, None, 741.0, 51.0, 21.0), (300, None, None, None, 22.0)])
        got = wb.read_latest(self.cfg.db)
        self.assertEqual(got["DS18B20_temp"], (100, 1.0))
        self.assertEqual(got["BMP280_press"], (200, 741.0))
        self.assertEqual(got["BMP280_HTU21D_avg_temp"], (300, 22.0))

    def test_read_latest_is_readonly_and_missing_db_raises(self):
        with self.assertRaises(sqlite3.Error):
            wb.read_latest(str(self.root / "absent.db"))
        self.assertFalse((self.root / "absent.db").exists())

    def test_archive_variants(self):
        d = date(2026, 11, 17)
        self.assertTrue(wb.load_archive(self.cfg, d).empty)
        (self.root / "arch").mkdir()
        (self.root / "arch" / "2026-11-17.txt").write_text("Отчёт\n", encoding="utf-8")
        day = wb.load_archive(self.cfg, d)
        self.assertEqual(day.text, "Отчёт")
        self.assertEqual(day.plots, [])
        (self.root / "plots" / "2026-11-17").mkdir(parents=True)
        (self.root / "plots" / "2026-11-17" / "pressure_bmp280.png").write_bytes(b"png")
        (self.root / "plots" / "2026-11-17" / "humidity_htu21d.png").write_bytes(b"")  # пустой — пропуск
        day = wb.load_archive(self.cfg, d)
        self.assertEqual([p.name for p, _ in day.plots], ["pressure_bmp280.png"])

    def test_archive_day_without_data_is_empty(self):
        (self.root / "arch").mkdir()
        (self.root / "arch" / "2026-11-10.txt").write_text(
            "Расчет...\nДанные отсутствуют в запрошенном диапазоне.\n", encoding="utf-8")
        self.assertTrue(wb.load_archive(self.cfg, date(2026, 11, 10)).empty)


class TestTools(Base):
    def test_report_ok_and_args(self):
        tools = wb.Tools(self.cfg)
        self.tmp.mkdir(parents=True)
        res = run(tools.report(wb.PRESET_PERIODS["Последние 24 часа"], self.tmp))
        self.assertEqual(res.records, 5)
        self.assertIn("Среднее", res.text)
        line = self.calls()[0]
        self.assertTrue(line.startswith("reporter 24h " + self.cfg.db + " " + str(self.tmp)), line)

    def test_report_detailed_and_range_args(self):
        self.cfg.detailed_report = True
        self.tmp.mkdir(parents=True)
        p = wb.custom_period(date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 18))
        run(wb.Tools(self.cfg).report(p, self.tmp))
        parts = self.calls()[0].split()
        self.assertEqual(parts[1:3], ["-D", "range"])

    def test_report_no_data(self):
        os.environ["FAKE_N"] = "0"
        self.tmp.mkdir(parents=True)
        res = run(wb.Tools(self.cfg).report(wb.PRESET_PERIODS["Последний 1 час"], self.tmp))
        self.assertEqual(res.records, 0)

    def test_report_failure_and_timeout(self):
        self.tmp.mkdir(parents=True)
        os.environ["FAKE_RC"] = "1"
        with self.assertRaises(wb.ToolError):
            run(wb.Tools(self.cfg).report(wb.PRESET_PERIODS["Последний 1 час"], self.tmp))
        os.environ.pop("FAKE_RC")
        os.environ["FAKE_SLEEP"] = "3"
        self.cfg.tool_timeout = 1
        t0 = time.time()
        with self.assertRaises(wb.ToolError):
            run(wb.Tools(self.cfg).report(wb.PRESET_PERIODS["Последний 1 час"], self.tmp))
        self.assertLess(time.time() - t0, 2.5)

    def test_missing_binary(self):
        self.cfg.reporter = str(self.root / "no-such-tool")
        self.tmp.mkdir(parents=True)
        with self.assertRaises(wb.ToolError):
            run(wb.Tools(self.cfg).report(wb.PRESET_PERIODS["Последний 1 час"], self.tmp))

    def test_plots(self):
        self.tmp.mkdir(parents=True)
        tools = wb.Tools(self.cfg)
        res = run(tools.plots(wb.PRESET_PERIODS["Последняя неделя"], self.tmp))
        self.assertEqual(len(res.files), 4)
        self.assertEqual(res.files[0][0].name, "temperature_ds18b20.png")
        self.assertIn("plot all 7d -O ", self.calls()[0])
        os.environ["FAKE_PLOT_FILES"] = "pressure_bmp280.png"
        shutil.rmtree(self.tmp / "plots")
        res = run(tools.plots(wb.PRESET_PERIODS["Последняя неделя"], self.tmp))
        self.assertEqual([p.name for p, _ in res.files], ["pressure_bmp280.png"])

    def test_plots_no_data(self):
        self.tmp.mkdir(parents=True)
        os.environ["FAKE_PLOT_EMPTY"] = "1"
        res = run(wb.Tools(self.cfg).plots(wb.PRESET_PERIODS["Последний 1 час"], self.tmp))
        self.assertTrue(res.no_data)
        self.assertEqual(res.files, [])


class FakeTG:
    def __init__(self):
        self.sent = []   # (chat_id, text, keyboard)
        self.reports = []  # тексты, ушедшие как моноширинный отчёт
        self.docs = []   # (chat_id, [Doc], существовали ли файлы на момент отправки)
        self.actions = 0

    async def send_message(self, chat_id, text, keyboard=None):
        self.sent.append((chat_id, text, keyboard))

    async def send_report(self, chat_id, text, keyboard=None, header=None):
        self.reports.append(text)
        self.sent.append((chat_id, (header + "\n\n" if header else "") + text, keyboard))

    async def send_documents(self, chat_id, docs):
        self.docs.append((chat_id, list(docs), all(d.path.exists() for d in docs)))

    async def send_action(self, chat_id, action="upload_document"):
        self.actions += 1


def msg(uid, text, chat_type="private", age=0, chat_id=None):
    return {"update_id": 1, "message": {"from": {"id": uid, "first_name": "Дима", "username": "d"},
                                         "chat": {"id": chat_id or uid, "type": chat_type},
                                         "date": int(time.time()) - age, "text": text}}


def kb_texts(kb):
    return [b["text"] for row in kb["keyboard"] for b in row]


class TestBot(TestBase := Base):
    def setUp(self):
        super().setUp()
        self.tg = FakeTG()
        self.bot = wb.Bot(self.cfg, self.tg, wb.Tools(self.cfg), wb.Whitelist(self.cfg.whitelist))
        (self.root / "arch").mkdir()
        db = TestDatabaseAndArchive("make_db")
        db.cfg = self.cfg
        db.make_db([(int(time.time()) - 60, -2.5, 745.2, 80.0, 22.0)])

    def say(self, text, uid=111, **kw):
        async def go():
            self.bot.dispatch(msg(uid, text, **kw))
            while self.bot._tasks:
                await asyncio.gather(*list(self.bot._tasks))
        run(go())

    def last(self):
        return self.tg.sent[-1]

    # ---- доступ ----
    def test_non_whitelisted_is_ignored(self):
        self.say("/start", uid=999)
        self.say("Погода сейчас", uid=999)
        self.assertEqual(self.tg.sent, [])
        self.assertEqual(self.calls(), [])

    def test_groups_are_ignored_even_for_whitelisted(self):
        self.say("/start", chat_type="group")
        self.assertEqual(self.tg.sent, [])

    def test_stale_updates_dropped(self):
        self.say("/start", age=3600)
        self.assertEqual(self.tg.sent, [])

    # ---- меню ----
    def test_start_shows_welcome_and_main_menu(self):
        self.say("/start")
        chat, text, kb = self.last()
        self.assertIn("Дима", text)
        self.assertEqual(kb_texts(kb), ["Погода сейчас", "Статистика", "Архив"])
        self.say("/start@my_weather_bot")
        self.assertEqual(kb_texts(self.last()[2]), ["Погода сейчас", "Статистика", "Архив"])

    def test_archive_menu_buttons(self):
        self.say("Архив")
        self.assertEqual(kb_texts(self.last()[2]), ["Вчера", "Позавчера", "Ввести дату", "Главное меню"])

    def test_stats_menu_buttons(self):
        self.say("Статистика")
        self.assertEqual(kb_texts(self.last()[2]), [
            "Последний 1 час", "Последние 24 часа", "С начала текущих суток", "С начала рабочего дня",
            "Последняя неделя", "Последний месяц", "Ввести период", "Главное меню"])

    def test_unknown_text_hint(self):
        self.say("привет")
        self.assertIn("кнопками", self.last()[1])

    # ---- погода сейчас ----
    def test_weather_now(self):
        self.say("Погода сейчас")
        text = self.last()[1]
        self.assertIn("-2.50 °C", text)
        self.assertIn("745.20", text)
        self.assertRegex(text, r"\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d")

    def test_weather_now_db_unavailable(self):
        os.unlink(self.cfg.db)
        self.say("Погода сейчас")
        self.assertIn("недоступна", self.last()[1])

    # ---- статистика ----
    def test_stats_preset_then_plots_then_main(self):
        self.say("Последние 24 часа")
        _, text, kb = self.last()
        self.assertIn("Среднее", text)
        self.assertEqual(kb_texts(kb), ["Графики", "Главное меню"])
        self.say("Графики")
        self.assertEqual(len(self.tg.docs), 1)
        _, docs, existed = self.tg.docs[0]
        self.assertEqual(len(docs), 4)
        self.assertTrue(existed)  # файлы были на месте во время отправки
        self.assertTrue(docs[0].filename.endswith("_temperature_ds18b20.png"))
        self.assertTrue(any(c.startswith("plot all 24h") for c in self.calls()))
        # после графиков меню возвращается в главное само, без нажатия «Главное меню»
        self.assertEqual(kb_texts(self.last()[2]), ["Погода сейчас", "Статистика", "Архив"])
        self.assertEqual(self.bot.session(111).menu, "main")
        self.say("Главное меню")
        self.assertEqual(kb_texts(self.last()[2]), ["Погода сейчас", "Статистика", "Архив"])
        self.assertEqual(os.listdir(self.tmp), [])  # временные файлы убраны

    def test_reports_are_monospaced_but_service_messages_are_not(self):
        self.say("Последние 24 часа")
        self.assertEqual(len(self.tg.reports), 1)
        self.assertIn("Среднее", self.tg.reports[0])
        n = len(self.tg.reports)
        self.say("Погода сейчас")
        self.say("Статистика")
        self.assertEqual(len(self.tg.reports), n)
        y = date.today() - timedelta(days=1)
        (self.root / "arch" / f"{y.isoformat()}.txt").write_text("Отчёт архива", encoding="utf-8")
        self.say("Вчера")
        self.assertEqual(self.tg.reports[-1], "Отчёт архива")

    def test_plots_without_period(self):
        self.say("Графики")
        self.assertIn("Сначала выберите период", self.last()[1])
        self.assertEqual(self.tg.docs, [])

    def test_stats_no_data_returns_to_stats_menu(self):
        os.environ["FAKE_N"] = "0"
        self.say("Последний 1 час")
        self.assertIn("Данные отсутствуют", self.last()[1])
        self.assertNotIn("Графики", kb_texts(self.last()[2]))

    def test_stats_tool_failure(self):
        os.environ["FAKE_RC"] = "1"
        self.say("Последний месяц")
        self.assertIn("Не удалось получить статистику", self.last()[1])
        self.assertTrue(any(c.startswith("reporter 31d") for c in self.calls()))

    def test_plots_no_data_message(self):
        self.say("С начала рабочего дня")
        os.environ["FAKE_PLOT_EMPTY"] = "1"
        self.say("Графики")
        self.assertIn("Нет данных для построения графиков", self.last()[1])

    def test_custom_period_flow(self):
        self.say("Статистика")
        self.say("Ввести период")
        self.assertIn("начала", self.last()[1])
        self.assertEqual(kb_texts(self.last()[2]), ["Отмена"])
        self.say("мусор")
        self.assertIn("Не удалось разобрать дату", self.last()[1])
        self.say("01.11.2026")
        self.assertIn("окончания", self.last()[1])
        self.say("03.11.2026")
        self.assertIn("Среднее", self.last()[1])
        self.assertEqual(kb_texts(self.last()[2]), ["Графики", "Главное меню"])
        line = [c for c in self.calls() if c.startswith("reporter")][-1].split()
        self.assertEqual(line[1], "range")
        self.assertEqual(datetime.fromtimestamp(int(line[2])), datetime(2026, 11, 1, 0, 0, 0))
        self.assertEqual(datetime.fromtimestamp(int(line[3])), datetime(2026, 11, 3, 23, 59, 59))
        self.say("Графики")
        self.assertTrue(any(c.startswith("plot all range") for c in self.calls()))
        self.assertIn("2026-11-01_2026-11-03_", self.tg.docs[0][1][0].filename)

    def test_custom_period_validation(self):
        self.bot.today = staticmethod(lambda: date(2026, 11, 18))
        self.say("Ввести период")
        self.say("25.12.2026")
        self.assertIn("в будущем", self.last()[1])
        self.say("10.11.2026")
        self.say("01.11.2026")
        self.assertIn("раньше", self.last()[1])
        self.assertEqual(self.calls(), [])
        self.say("18.11.2026")  # конец — сегодня: режим from
        self.assertTrue(any(c.startswith("reporter from ") for c in self.calls()))

    def test_cancel_and_buttons_interrupt_input(self):
        self.say("Статистика")
        self.say("Ввести период")
        self.say("Отмена")
        self.assertEqual(kb_texts(self.last()[2])[0], "Последний 1 час")
        self.say("Ввести период")
        self.say("Главное меню")
        self.say("01.11.2026")  # ввод больше не ожидается
        self.assertIn("кнопками", self.last()[1])
        self.assertEqual(self.calls(), [])

    # ---- архив ----
    def test_archive_yesterday_text_and_plots(self):
        y = date.today() - timedelta(days=1)
        (self.root / "arch" / f"{y.isoformat()}.txt").write_text("Отчёт за вчера", encoding="utf-8")
        pd = self.root / "plots" / y.isoformat()
        pd.mkdir(parents=True)
        for n in ("temperature_ds18b20.png", "pressure_bmp280.png"):
            (pd / n).write_bytes(b"png")
        self.say("Архив")
        self.say("Вчера")
        self.assertIn("Отчёт за вчера", self.last()[1])
        self.assertIn(f"{y:%d.%m.%Y}", self.last()[1])
        self.assertEqual(len(self.tg.docs[0][1]), 2)
        self.assertEqual(self.tg.docs[0][1][0].filename, f"{y.isoformat()}_temperature_ds18b20.png")
        self.assertEqual(self.calls(), [])  # архив читается без вызова программ

    def test_archive_only_plots(self):
        d = date.today() - timedelta(days=2)
        pd = self.root / "plots" / d.isoformat()
        pd.mkdir(parents=True)
        (pd / "humidity_htu21d.png").write_bytes(b"png")
        self.say("Позавчера")
        self.assertEqual(len(self.tg.docs), 1)
        self.assertIn("Архив за", self.last()[1])

    def test_archive_nothing(self):
        self.say("Вчера")
        self.assertEqual(self.last()[1], "В архиве нет данных за указанный день")
        self.assertEqual(self.tg.docs, [])

    def test_archive_enter_date(self):
        self.say("Ввести дату")
        self.assertEqual(kb_texts(self.last()[2]), ["Отмена"])
        self.say("32.13.2026")
        self.assertIn("Не удалось разобрать дату", self.last()[1])
        (self.root / "arch" / "2025-11-21.txt").write_text("Старый отчёт", encoding="utf-8")
        self.say("21.11.2025")
        self.assertIn("Старый отчёт", self.last()[1])
        self.assertEqual(kb_texts(self.last()[2]), ["Погода сейчас", "Статистика", "Архив"])  # авто-возврат

    def test_archive_result_returns_to_main_menu(self):
        y = date.today() - timedelta(days=1)
        (self.root / "arch" / f"{y.isoformat()}.txt").write_text("Отчёт", encoding="utf-8")
        self.say("Архив")
        self.say("Вчера")
        self.assertEqual(kb_texts(self.last()[2]), ["Погода сейчас", "Статистика", "Архив"])
        self.assertEqual(self.bot.session(111).menu, "main")

    def test_archive_nothing_stays_in_archive_menu(self):
        self.say("Архив")
        self.say("Вчера")
        self.assertEqual(kb_texts(self.last()[2]), ["Вчера", "Позавчера", "Ввести дату", "Главное меню"])

    def test_report_keeps_graphs_menu_but_plots_failure_keeps_it_too(self):
        self.say("Последний 1 час")
        self.assertEqual(kb_texts(self.last()[2]), ["Графики", "Главное меню"])
        os.environ["FAKE_PLOT_EMPTY"] = "1"
        self.say("Графики")  # данных нет: остаёмся в меню результата
        self.assertEqual(kb_texts(self.last()[2]), ["Графики", "Главное меню"])

    def test_archive_today_hint(self):
        self.say("Ввести дату")
        self.say(date.today().strftime("%d.%m.%Y"))
        self.assertTrue(self.last()[1].startswith("В архиве нет данных за указанный день"))
        self.assertIn("Статистика", self.last()[1])


class TestSession(Base):
    def test_prepare_tmp_dir_cleans_but_keeps_cache(self):
        self.tmp.mkdir(parents=True)
        (self.tmp / "old").mkdir()
        (self.tmp / "old" / "x").write_text("1")
        (self.tmp / "junk.txt").write_text("1")
        (self.tmp / "proxy_cache.json").write_text("[]")
        wb.prepare_tmp_dir(str(self.tmp))
        self.assertEqual(sorted(os.listdir(self.tmp)), ["proxy_cache.json"])
        self.assertEqual(stat.S_IMODE(os.stat(self.tmp).st_mode), 0o700)

    def test_prepare_tmp_dir_rejects_symlink(self):
        target = self.root / "target"
        target.mkdir()
        self.tmp.parent.mkdir(parents=True)
        os.symlink(target, self.tmp)
        with self.assertRaises(wb.FatalError):
            wb.prepare_tmp_dir(str(self.tmp))


class TestWatchdog(Base):
    def listen(self):
        import socket
        path = str(self.root / "notify.sock")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.bind(path)
        sock.settimeout(0.2)
        self.addCleanup(sock.close)
        os.environ["NOTIFY_SOCKET"] = path
        return sock

    @staticmethod
    def drain(sock):
        got = []
        try:
            while True:
                got.append(sock.recv(256).decode())
        except OSError:
            return got

    def test_sd_notify_without_socket_is_noop(self):
        os.environ.pop("NOTIFY_SOCKET", None)
        self.assertFalse(wb.sd_notify("READY=1"))

    def test_sd_notify_sends_datagram(self):
        sock = self.listen()
        self.assertTrue(wb.sd_notify("READY=1"))
        self.assertEqual(sock.recv(256), b"READY=1")

    def test_sd_notify_bad_socket_does_not_raise(self):
        os.environ["NOTIFY_SOCKET"] = str(self.root / "nobody-listens")
        self.assertFalse(wb.sd_notify("READY=1"))

    def test_no_pings_when_not_under_watchdog(self):
        sock = self.listen()
        os.environ.pop("WATCHDOG_USEC", None)
        run(asyncio.wait_for(wb.watchdog_task(), 1))  # сразу завершается
        self.assertEqual(self.drain(sock), [])

    def test_pings_while_alive_and_stops_when_stalled(self):
        sock = self.listen()
        os.environ["WATCHDOG_USEC"] = "200000"  # пинг каждые 0.1 с
        old_max = wb.HEALTH_MAX_STALL
        wb.HEALTH_MAX_STALL = 0.5
        self.addCleanup(setattr, wb, "HEALTH_MAX_STALL", old_max)

        async def go():
            task = asyncio.create_task(wb.watchdog_task())
            for _ in range(6):  # живём: отметки свежие
                wb.HEALTH.touch()
                await asyncio.sleep(0.1)
            alive = self.drain(sock)
            await asyncio.sleep(1.0)  # «зависли»: отметок нет
            self.drain(sock)  # пинги, ушедшие до истечения 0.5 с
            await asyncio.sleep(0.5)
            stalled = self.drain(sock)
            task.cancel()
            return alive, stalled
        alive, stalled = run(go())
        self.assertGreaterEqual(len(alive), 3)
        self.assertTrue(all(m == "WATCHDOG=1" for m in alive))
        self.assertEqual(stalled, [])

    def test_pool_get_and_polling_touch_health(self):
        self.tmp.mkdir(parents=True)
        wb.HEALTH.last -= 1000
        run(wb.ProxyPool(self.cfg).get())
        self.assertLess(wb.HEALTH.age(), 5)


class TestConnectionState(Base):
    def test_logs_only_state_changes(self):
        self.tmp.mkdir(parents=True)
        st = wb.ConnectionState(wb.ProxyPool(self.cfg))
        with self.assertLogs("weather-bot", level="INFO") as cm:
            st.lost()                       # ещё ни разу не подключались
            st.lost()                       # повтор — тишина
            self.assertTrue(st.ok())        # первое подключение
            self.assertFalse(st.ok())       # повторные успехи — тишина
            self.assertFalse(st.ok())
            st.lost()                       # потеряли связь
            st.lost()
            self.assertFalse(st.ok())       # восстановили (имя бота уже известно)
        msgs = [r.getMessage() for r in cm.records]
        self.assertEqual(len(msgs), 4, msgs)
        self.assertIn("пока не удалось подключиться", msgs[0])
        self.assertIn("подключение к Telegram установлено: напрямую", msgs[1])
        self.assertIn("потеряна", msgs[2])
        self.assertIn("восстановлена", msgs[3])

    def test_first_success_reports_proxy_mode(self):
        self.tmp.mkdir(parents=True)
        pool = wb.ProxyPool(self.cfg)
        pool.use_direct, pool.good = False, {"http://a:1": 0.1}
        with self.assertLogs("weather-bot", level="INFO") as cm:
            wb.ConnectionState(pool).ok()
        self.assertIn("через прокси (в пуле: 1)", cm.records[0].getMessage())


class TestProxyPool(Base):
    def setUp(self):
        super().setUp()
        self.tmp.mkdir(parents=True)
        self.cfg.pool_target = 3
        self.cfg.pool_min = 2

    def pool(self, alive, candidates, **kw):
        for k, v in kw.items():
            setattr(self.cfg, k, v)
        p = wb.ProxyPool(self.cfg)

        async def check(proxy):
            return 0.1 + (hash(proxy) % 100) / 1000 if proxy in alive else None

        async def fetch():
            return list(candidates)

        p.check, p.fetch_candidates = check, fetch
        return p

    def test_direct_until_two_failures_then_proxies(self):
        p = self.pool({"http://a:1"}, ["http://a:1", "http://b:2"])

        async def go():
            self.assertIsNone(await p.get())
            p.report_fail(None)
            self.assertIsNone(await p.get())
            p.report_fail(None)
            self.assertEqual(await p.get(), "http://a:1")
        run(go())

    def test_direct_success_resets_counter(self):
        p = self.pool(set(), [])
        p.report_fail(None)
        p.report_ok(None)
        p.report_fail(None)
        self.assertTrue(p.use_direct)

    def test_failed_proxy_is_banned_and_next_used(self):
        alive = {f"socks5://10.0.0.{i}:1080" for i in range(1, 6)}
        p = self.pool(alive, sorted(alive))

        async def go():
            p.use_direct = False
            first = await p.get()
            p.report_fail(first)
            second = await p.get()
            self.assertNotEqual(first, second)
            self.assertIn(first, p.banned)
            await p.refill(10)  # забаненный не возвращается в пул
            self.assertNotIn(first, p.good)
        run(go())
        self.assertLessEqual(len(p.good), 3)  # потолок pool_target

    def test_pool_refills_when_empty_and_caches(self):
        p = self.pool({"http://a:1"}, ["http://a:1", "http://dead:1"])

        async def go():
            p.use_direct = False
            self.assertEqual(await p.get(), "http://a:1")
        run(go())
        self.assertEqual(json.loads((self.tmp / "proxy_cache.json").read_text()), ["http://a:1"])

    def test_static_proxy_preferred_over_free(self):
        p = self.pool({"socks5://own:1", "http://free:1"}, ["http://free:1"],
                      static_proxies=["socks5://own:1"])

        async def go():
            p.use_direct = False
            p.good["http://free:1"] = 0.001  # бесплатный даже быстрее
            await p.refill(5)
            p.current = None
            self.assertEqual(await p.get(), "socks5://own:1")
        run(go())

    def test_proxies_disabled_stays_direct(self):
        p = self.pool(set(), [], free_proxies=False, static_proxies=[])
        for _ in range(5):
            p.report_fail(None)
        self.assertTrue(p.use_direct)

    def test_get_returns_to_direct_when_it_recovers(self):
        p = self.pool(set(), [])

        async def go():
            p.use_direct = False
            task = asyncio.create_task(p.get())
            await asyncio.sleep(0.05)
            p.use_direct = True  # фон обнаружил, что прямой доступ вернулся
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), 0.05)  # ждёт в sleep(30)
            task.cancel()
        run(go())


# ---- стаб aiohttp: проверяем повторы и смену маршрута в Telegram.call ----
class StubResponse:
    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, content_type=None):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class StubSession:
    behaviours = {}
    seen = []

    def __init__(self, connector=None, timeout=None):
        self.proxy = connector

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def post(self, url, **kw):
        StubSession.seen.append((self.proxy, url, kw))
        action = StubSession.behaviours.get(self.proxy)
        if isinstance(action, list):
            action = action.pop(0)
        if action == "fail":
            raise ConnectionError(f"boom {url}")
        return StubResponse(action)


class StubFormData:
    def __init__(self):
        self.fields = []

    def add_field(self, name, value, **kw):
        self.fields.append((name, value, kw))


class TestTelegramClient(Base):
    def setUp(self):
        super().setUp()
        self.tmp.mkdir(parents=True)
        self.saved = (wb.aiohttp, wb.ProxyConnector)
        stub = types.SimpleNamespace(
            ClientSession=StubSession, ClientTimeout=lambda total=None: total,
            TCPConnector=lambda: None, FormData=StubFormData)
        wb.aiohttp = stub
        wb.ProxyConnector = types.SimpleNamespace(from_url=lambda url, **kw: url)
        StubSession.behaviours, StubSession.seen = {}, []
        self.addCleanup(lambda: setattr(wb, "aiohttp", self.saved[0]))
        self.addCleanup(lambda: setattr(wb, "ProxyConnector", self.saved[1]))
        self.pool = wb.ProxyPool(self.cfg)
        self.tg = wb.Telegram(TOKEN, self.pool)

    def test_ok(self):
        StubSession.behaviours[None] = {"ok": True, "result": {"x": 1}}
        self.assertEqual(run(self.tg.call("getMe")), {"x": 1})

    def test_direct_fails_then_switches_to_proxy(self):
        StubSession.behaviours[None] = "fail"
        StubSession.behaviours["http://p:1"] = {"ok": True, "result": "done"}
        self.pool.check = lambda proxy: asyncio.sleep(0, result=0.1)

        async def fetch():
            return ["http://p:1"]
        self.pool.fetch_candidates = fetch
        self.assertEqual(run(self.tg.call("sendMessage", {"chat_id": 1, "text": "x"})), "done")
        self.assertFalse(self.pool.use_direct)
        self.assertEqual([s[0] for s in StubSession.seen], [None, None, "http://p:1"])

    def test_dead_proxy_replaced_during_call(self):
        self.pool.use_direct = False
        self.pool.good = {"http://bad:1": 0.1, "http://ok:1": 0.2}
        StubSession.behaviours["http://bad:1"] = "fail"
        StubSession.behaviours["http://ok:1"] = {"ok": True, "result": 7}
        self.assertEqual(run(self.tg.call("getMe")), 7)
        self.assertIn("http://bad:1", self.pool.banned)

    def test_non_telegram_response_counts_as_proxy_failure(self):
        self.pool.use_direct = False
        self.pool.good = {"http://html:1": 0.1, "http://ok:1": 0.2}
        StubSession.behaviours["http://html:1"] = {"hello": "captive portal"}
        StubSession.behaviours["http://ok:1"] = {"ok": True, "result": 1}
        self.assertEqual(run(self.tg.call("getMe")), 1)
        self.assertNotIn("http://html:1", self.pool.good)

    def test_telegram_error_raised_without_penalising_route(self):
        StubSession.behaviours[None] = {"ok": False, "error_code": 400, "description": "Bad Request"}
        with self.assertRaises(wb.TelegramError) as cm:
            run(self.tg.call("sendMessage", {}))
        self.assertEqual(cm.exception.code, 400)
        self.assertTrue(self.pool.use_direct)
        self.assertEqual(self.pool.direct_fails, 0)

    def test_gives_up_with_network_error(self):
        StubSession.behaviours[None] = "fail"
        self.pool.enabled = False  # только прямое подключение
        with self.assertRaises(wb.NetworkError):
            run(self.tg.call("getMe", attempts=3))
        self.assertEqual(len(StubSession.seen), 3)

    def test_send_message_attaches_keyboard_to_last_chunk(self):
        StubSession.behaviours[None] = {"ok": True, "result": True}
        kb = wb.KEYBOARDS["main"]
        run(self.tg.send_message(5, "a" * 5000, kb))
        bodies = [s[2]["json"] for s in StubSession.seen]
        self.assertEqual(len(bodies), 2)
        self.assertNotIn("reply_markup", bodies[0])
        self.assertEqual(bodies[1]["reply_markup"], kb)

    def test_send_documents_single_and_album(self):
        StubSession.behaviours[None] = {"ok": True, "result": True}
        f1, f2 = self.root / "a.png", self.root / "b.png"
        f1.write_bytes(b"A")
        f2.write_bytes(b"B")
        run(self.tg.send_documents(5, [wb.Doc(f1, "a.png", "cap")]))
        self.assertTrue(StubSession.seen[-1][1].endswith("/sendDocument"))
        run(self.tg.send_documents(5, [wb.Doc(f1, "a.png", "c1"), wb.Doc(f2, "b.png", "c2")]))
        url, kw = StubSession.seen[-1][1], StubSession.seen[-1][2]
        self.assertTrue(url.endswith("/sendMediaGroup"))
        names = [f[0] for f in kw["data"].fields]
        self.assertIn("media", names)
        self.assertEqual(names.count("f0") + names.count("f1"), 2)
        media = json.loads(dict((n, v) for n, v, _ in kw["data"].fields)["media"])
        self.assertEqual([m["type"] for m in media], ["document", "document"])

    def test_send_report_is_preformatted_and_escaped(self):
        StubSession.behaviours[None] = {"ok": True, "result": True}
        kb = wb.KEYBOARDS["result"]
        run(self.tg.send_report(5, "Темп. <5 & >3\nСреднее:   1.00", kb, header="Архив <за> день"))
        body = StubSession.seen[-1][2]["json"]
        self.assertEqual(body["parse_mode"], "HTML")
        self.assertEqual(body["text"],
                         "Архив &lt;за&gt; день\n\n<pre>Темп. &lt;5 &amp; &gt;3\nСреднее:   1.00</pre>")
        self.assertEqual(body["reply_markup"], kb)

    def test_send_report_splits_long_text_keyboard_on_last(self):
        StubSession.behaviours[None] = {"ok": True, "result": True}
        text = "\n".join(f"строка {i:03d} " + "x" * 80 for i in range(120))
        run(self.tg.send_report(5, text, wb.KEYBOARDS["main"], header="H"))
        bodies = [s[2]["json"] for s in StubSession.seen]
        self.assertGreaterEqual(len(bodies), 2)
        self.assertTrue(all(b["text"].count("<pre>") == 1 == b["text"].count("</pre>") for b in bodies))
        self.assertTrue(bodies[0]["text"].startswith("H\n\n<pre>"))
        self.assertTrue(all(len(b["text"]) <= 4096 for b in bodies))
        self.assertNotIn("reply_markup", bodies[0])
        self.assertIn("reply_markup", bodies[-1])

    def test_poll_timeout_is_short_through_proxy(self):
        StubSession.behaviours[None] = {"ok": True, "result": []}
        run(self.tg.get_updates(None))
        self.assertEqual(StubSession.seen[-1][2]["json"]["timeout"], 15)
        self.pool.use_direct = False
        self.pool.good = {"http://p:1": 0.1}
        StubSession.behaviours["http://p:1"] = {"ok": True, "result": []}
        run(self.tg.get_updates(5))
        self.assertEqual(StubSession.seen[-1][2]["json"]["timeout"], 4)
        self.assertEqual(StubSession.seen[-1][2]["json"]["offset"], 5)

    def test_failures_are_logged_with_reason_at_info(self):
        self.pool.use_direct = False
        self.pool.good = {"http://bad:1": 0.1, "http://ok:1": 0.2}
        StubSession.behaviours["http://bad:1"] = "fail"
        StubSession.behaviours["http://ok:1"] = {"ok": True, "result": 1}
        with self.assertLogs("weather-bot", level="INFO") as cm:
            run(self.tg.call("getUpdates"))
        text = " ".join(r.getMessage() for r in cm.records)
        self.assertIn("прокси исключён (getUpdates: ConnectionError)", text)
        self.assertIn("в пуле осталось 1", text)
        self.assertNotIn(TOKEN, text)

    def test_token_is_redacted_in_logs(self):
        fmt = wb.RedactingFormatter("%(message)s", TOKEN)
        import logging
        rec = logging.LogRecord("x", logging.ERROR, "f", 1, f"url https://api.telegram.org/bot{TOKEN}/x", None, None)
        self.assertNotIn(TOKEN, fmt.format(rec))


if __name__ == "__main__":
    unittest.main()
