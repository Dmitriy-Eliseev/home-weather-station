#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Program:   weather-mail
# File:      test_get_weather_db.py
# Created:   2026-11-08
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты технической команды get-weather-db программы weather-mail.

Запуск:  python3 tests/test_get_weather_db.py [путь/к/weather-mail.py]
"""
import email
import email.policy
import hashlib
import importlib.util
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from email.message import EmailMessage

_args = [a for a in sys.argv[1:] if not a.startswith("-")]
SRC = os.path.abspath(_args[0] if _args else os.path.join(os.path.dirname(__file__), "..", "weather-mail.py"))
sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a.startswith("-")]

spec = importlib.util.spec_from_file_location("weather_mail", SRC)
wm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wm)

SCHEMA = ('CREATE TABLE "Sensors data" ("ID" INTEGER UNIQUE,"Timestamp" INTEGER UNIQUE,"DS18B20_temp" REAL,'
          '"BMP280_press" REAL,"HTU21D_hum" REAL,"BMP280_temp" REAL,"HTU21D_temp" REAL,'
          '"BMP280_HTU21D_avg_temp" REAL, PRIMARY KEY("ID" AUTOINCREMENT))')
INS = ('INSERT INTO "Sensors data"("Timestamp","DS18B20_temp","BMP280_press","HTU21D_hum","BMP280_temp",'
       '"HTU21D_temp","BMP280_HTU21D_avg_temp") VALUES (?,?,?,?,?,?,?)')
STAMP = re.compile(r"^(?P<id>[A-Za-z0-9]{6}) (?P<d>\d\d)\.(?P<m>\d\d)\.(?P<y>\d{4}) (?P<t>\d\d:\d\d:\d\d)$")


def mkdb(path, rows=50, journal=None):
    c = sqlite3.connect(path)
    if journal:
        c.execute(f"PRAGMA journal_mode={journal}")
    c.execute(SCHEMA)
    now = int(time.time())
    c.executemany(INS, ((now - 120 * (rows - i), 5.0 + i / 10, 745.0 + i / 7, 60.0 + i % 9, 21.5, 21.7, 21.6)
                        for i in range(rows)))
    c.commit()
    c.close()


def table_rows(path):
    c = sqlite3.connect(path)
    try:
        return c.execute('SELECT * FROM "Sensors data" ORDER BY "ID"').fetchall()
    finally:
        c.close()


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wmdb-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.work = os.path.join(self.tmp, "work")          # tmp_dir программы
        os.mkdir(self.work)
        self.db = os.path.join(self.tmp, "weather_data.db")
        mkdb(self.db)
        self.cfg = self.make_cfg()

    def make_cfg(self, **general):
        wl = os.path.join(self.tmp, "wl.conf")
        with open(wl, "w") as fh:
            fh.write("user@example.com\n")
        conf = os.path.join(self.tmp, "weather-mail.conf")
        values = {"whitelist_file": wl, "db_path": self.db, "tmp_dir": self.work,
                  "reporter_path": "/nonexistent/weather-reporter",
                  "archive_dir": self.tmp + "/a", "plot_archive_dir": self.tmp + "/p"}
        values.update(general)
        with open(conf, "w", encoding="utf-8") as fh:
            fh.write("[mail]\nprovider = custom\nimap_host = imap.example.com\nsmtp_host = smtp.example.com\n"
                     "username = weather@example.com\npassword = secret\n[general]\n")
            for k, v in values.items():
                fh.write(f"{k} = {v}\n")
        return wm.Config(conf)

    def reply(self, subject="", body="", cfg=None):
        return wm.compose_reply(cfg or self.cfg, "user@example.com", "<orig@example.com>", subject, body)

    @staticmethod
    def text_of(msg):
        return msg.get_body(preferencelist=("plain",)).get_content()

    @staticmethod
    def attachments(msg):
        return list(msg.iter_attachments())

    def leftovers(self):
        return [n for n in os.listdir(self.work) if n.startswith(wm.TMP_PREFIX)]

    def assert_db_reply(self, msg, db_id):
        text = self.text_of(msg).strip()
        m = STAMP.match(text)
        self.assertIsNotNone(m, repr(text))
        self.assertEqual(m.group("id"), db_id)
        self.assertEqual(msg["Subject"], f"Weather-DB {db_id}")
        atts = self.attachments(msg)
        self.assertEqual(len(atts), 1)
        self.assertEqual(atts[0].get_filename(), f"weather_data_{db_id}.db")
        return m, atts[0]


class TestParse(unittest.TestCase):
    def test_valid(self):
        p = wm.parse_db_request
        self.assertEqual(p("get-weather-db a12zF9", ""), "a12zF9")
        self.assertEqual(p("", "get-weather-db a12zF9"), "a12zF9")
        self.assertEqual(p("", "\n \ufeff  GET-Weather-DB   Q1w2E3  \nподпись"), "Q1w2E3")
        self.assertEqual(p("get-weather-db 123456 пожалуйста", ""), "123456")
        self.assertEqual(p("get-weather-db a12zF9", "3"), "a12zF9")          # тема главнее текста

    def test_malformed_id_gives_empty_string(self):
        p = wm.parse_db_request
        for bad in ("", " ", "abc12", "abc1234", "ab-123", "абвгде", "a12zF9."):
            with self.subTest(bad=bad):
                self.assertEqual(p("get-weather-db " + bad, ""), "")
        self.assertEqual(p("get-weather-db", ""), "")

    def test_not_a_db_request(self):
        p = wm.parse_db_request
        for subj, body in (("", ""), ("1", "get-weather-db a12zF9"), ("5", ""), ("привет", "привет"),
                           ("get-weather-dbx a12zF9", ""), ("get-weather-db-old a12zF9", ""),
                           ("пожалуйста get-weather-db a12zF9", ""), ("", "Здравствуйте\nget-weather-db a12zF9")):
            with self.subTest(subj=subj, body=body):
                self.assertIsNone(p(subj, body))


class TestReply(Base):
    def test_subject_command_full_reply(self):
        t0 = time.time()
        msg = self.reply("get-weather-db a12zF9", "")
        m, att = self.assert_db_reply(msg, "a12zF9")
        # время создания - местное, формат ДД.ММ.ГГГГ ЧЧ:ММ:СС, момент создания копии
        got = time.mktime(time.strptime(f"{m['d']}.{m['m']}.{m['y']} {m['t']}", "%d.%m.%Y %H:%M:%S"))
        self.assertLessEqual(abs(got - t0), 10)
        self.assertEqual((att.get_content_maintype(), att.get_content_subtype()), ("application", "x-sqlite3"))
        # в ответе нет ничего лишнего: ни руководства, ни погоды
        text = self.text_of(msg)
        for junk in ("Краткое руководство", "Запрошено", "Письмо обработано", "Температура", "команд"):
            self.assertNotIn(junk, text)
        self.assertEqual(text.strip().count("\n"), 0)
        html = msg.get_body(preferencelist=("html",)).get_content()
        self.assertNotIn("руководство", html)
        # технические заголовки как у остальных ответов
        self.assertEqual(msg["In-Reply-To"], "<orig@example.com>")
        self.assertEqual(msg["To"], "user@example.com")
        self.assertEqual(msg["Auto-Submitted"], "auto-replied")
        self.assertEqual(self.leftovers(), [])

    def test_attachment_is_working_copy_of_database(self):
        msg = self.reply("get-weather-db a12zF9")
        _, att = self.assert_db_reply(msg, "a12zF9")
        out = os.path.join(self.tmp, "got.db")
        with open(out, "wb") as fh:
            fh.write(att.get_content())
        c = sqlite3.connect(out)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()
        self.assertEqual(table_rows(out), table_rows(self.db))
        self.assertEqual(len(table_rows(out)), 50)

    def test_command_in_body_and_variants(self):
        for subject, body in (("", "get-weather-db a12zF9"),
                              ("Re: ", "\n\n  get-weather-db a12zF9\n\n-- \nподпись"),
                              ("Fwd: GET-WEATHER-DB a12zF9", ""),
                              ("", "get-weather-db a12zF9\n> цитата 2026-11-15")):
            with self.subTest(subject=subject, body=body):
                self.assert_db_reply(self.reply(subject, body), "a12zF9")

    def test_id_is_returned_as_received(self):
        for db_id in ("a12zF9", "ZZZZZZ", "000000", "aBcDeF"):
            with self.subTest(db_id=db_id):
                self.assert_db_reply(self.reply("get-weather-db " + db_id), db_id)

    def test_command_wins_over_dates_and_other_commands(self):
        for subject, body in (("get-weather-db a12zF9", "2026-11-15"),
                              ("get-weather-db a12zF9", "15.11.2026\n3"),
                              ("", "get-weather-db a12zF9\n2026-11-15")):
            with self.subTest(subject=subject, body=body):
                self.assert_db_reply(self.reply(subject, body), "a12zF9")

    def test_ordinary_commands_are_not_affected(self):
        msg = self.reply("1", "get-weather-db a12zF9")
        self.assertEqual(msg["Subject"], "Weather-Mail")
        self.assertIn("Краткое руководство", self.text_of(msg))
        self.assertEqual(self.attachments(msg), [])
        msg = self.reply("2026-11-15")
        self.assertEqual(msg["Subject"], "Weather-Archive")
        msg = self.reply("привет", "get-weather-dbx a12zF9")
        self.assertEqual(msg["Subject"], "Weather-Mail")

    def test_command_is_not_in_user_guide(self):
        self.assertNotIn("get-weather-db", wm.guide_text(self.cfg))
        self.assertNotIn("get-weather-db", self.text_of(self.reply("1")))

    def test_bad_id_short_error_without_attachment(self):
        for bad in ("", "abc12", "abc1234", "ab-123", "абвгде"):
            with self.subTest(bad=bad):
                msg = self.reply(("get-weather-db " + bad).rstrip())
                self.assertEqual(msg["Subject"], "Weather-DB")
                self.assertEqual(self.attachments(msg), [])
                text = self.text_of(msg)
                self.assertIn("get-weather-db <код", text)
                self.assertNotIn("руководство", text)
        self.assertEqual(self.leftovers(), [])

    def test_missing_database_reports_error_and_is_not_created(self):
        os.remove(self.db)
        msg = self.reply("get-weather-db a12zF9")
        self.assertEqual(msg["Subject"], "Weather-DB a12zF9")
        self.assertRegex(self.text_of(msg).strip(), r"^a12zF9 ОШИБКА: ")
        self.assertEqual(self.attachments(msg), [])
        self.assertFalse(os.path.exists(self.db))
        self.assertEqual(self.leftovers(), [])

    def test_not_a_database_reports_error(self):
        with open(self.db, "wb") as fh:
            fh.write(b"this is not sqlite" * 100)
        msg = self.reply("get-weather-db a12zF9")
        self.assertRegex(self.text_of(msg).strip(), r"^a12zF9 ОШИБКА: ")
        self.assertEqual(self.attachments(msg), [])
        self.assertEqual(self.leftovers(), [])

    def test_too_large_copy_is_not_sent(self):
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE filler (b BLOB)")
        c.execute("INSERT INTO filler VALUES (randomblob(2000000))")
        c.commit()
        c.close()
        cfg = self.make_cfg(max_attachment_mb=1)
        msg = self.reply("get-weather-db a12zF9", cfg=cfg)
        text = self.text_of(msg).strip()
        self.assertRegex(text, r"^a12zF9 ОШИБКА: .*больше допустимого")
        self.assertEqual(self.attachments(msg), [])
        self.assertEqual(self.leftovers(), [])

    def test_source_database_is_not_modified(self):
        before = sha(self.db)
        mtime = os.stat(self.db).st_mtime_ns
        self.reply("get-weather-db a12zF9")
        self.assertEqual(sha(self.db), before)
        self.assertEqual(os.stat(self.db).st_mtime_ns, mtime)
        self.assertEqual([n for n in os.listdir(self.tmp) if "journal" in n or n.endswith("-wal")], [])

    def test_readonly_source_works(self):
        os.chmod(self.db, 0o444)
        os.chmod(self.tmp, 0o555)
        self.addCleanup(os.chmod, self.tmp, 0o755)
        if os.access(self.tmp, os.W_OK):
            self.skipTest("выполняется от root: проверка прав невозможна")
        self.assert_db_reply(self.reply("get-weather-db a12zF9"), "a12zF9")


class TestTrimming(Base):
    """Копия больше max_attachment_mb: в ней остаются только самые новые записи."""
    ROWS = 40000

    def setUp(self):
        super().setUp()
        os.remove(self.db)
        mkdb(self.db, rows=self.ROWS)
        c = sqlite3.connect(self.db)      # раздуваем строки, чтобы база была заметно больше 1 МБ
        c.execute('UPDATE "Sensors data" SET "DS18B20_temp" = "DS18B20_temp" + 0.123456789')
        c.commit()
        c.close()
        self.size = os.path.getsize(self.db)
        self.limit = 1024 * 1024
        self.assertGreater(self.size, self.limit)
        self.cfg = self.make_cfg(max_attachment_mb=1)

    def get(self):
        before = sha(self.db)
        msg = self.reply("get-weather-db a12zF9")
        self.assertEqual(sha(self.db), before)            # оригинал не изменён
        m, att = self.assert_db_reply(msg, "a12zF9")
        out = os.path.join(self.tmp, "got.db")
        with open(out, "wb") as fh:
            fh.write(att.get_content())
        return msg, out

    def test_trimmed_to_limit_with_newest_rows(self):
        msg, out = self.get()
        size = os.path.getsize(out)
        self.assertLessEqual(size, self.limit)
        self.assertGreaterEqual(size, 0.8 * self.limit)
        rows, orig = table_rows(out), table_rows(self.db)
        self.assertEqual(rows, orig[-len(rows):])          # ровно самые новые, подряд
        self.assertLess(len(rows), len(orig))
        c = sqlite3.connect(out)
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()
        self.assertEqual(self.leftovers(), [])

    def test_body_is_single_line(self):
        msg, out = self.get()
        self.assertEqual(len(self.text_of(msg).strip().splitlines()), 1)

    def test_not_trimmed_under_limit(self):
        cfg = self.make_cfg(max_attachment_mb=100)
        msg = self.reply("get-weather-db a12zF9", cfg=cfg)
        m, att = self.assert_db_reply(msg, "a12zF9")
        self.assertEqual(len(self.text_of(msg).strip().splitlines()), 1)
        out = os.path.join(self.tmp, "full.db")
        with open(out, "wb") as fh:
            fh.write(att.get_content())
        self.assertEqual(len(table_rows(out)), self.ROWS)


class TestStatsTmpFailure(Base):
    def test_make_stats_unusable_tmp_dir_returns_three_values(self):
        cfg = self.make_cfg(tmp_dir=self.tmp + "/no/such/dir")
        res = wm.make_stats(cfg, "3")
        self.assertEqual(len(res), 3)
        self.assertIsNone(res[0])
        reply = self.reply("3", cfg=cfg)                  # и ответ пользователю строится без исключения
        self.assertIn("Не удалось сформировать отчёт", self.text_of(reply))


class TestWhileStationWrites(Base):
    def writer(self, stop, errors):
        c = sqlite3.connect(self.db, timeout=10)
        i = 0
        try:
            while not stop.is_set():
                i += 1
                c.execute(INS, (int(time.time()) + 1_000_000 + i, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0))
                c.commit()
                time.sleep(0.002)
        except sqlite3.Error as e:          # станция - не предмет проверки; но ошибки покажем
            errors.append(e)
        finally:
            c.close()

    def run_with_writer(self, journal):
        os.remove(self.db)
        mkdb(self.db, journal=journal)
        stop, errors = threading.Event(), []
        t = threading.Thread(target=self.writer, args=(stop, errors))
        t.start()
        try:
            time.sleep(0.1)
            for n in range(5):
                msg = self.reply("get-weather-db a12zF9")
                _, att = self.assert_db_reply(msg, "a12zF9")
                out = os.path.join(self.tmp, f"got{n}.db")
                with open(out, "wb") as fh:
                    fh.write(att.get_content())
                c = sqlite3.connect(out)
                self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                ids = [r[0] for r in c.execute('SELECT "ID" FROM "Sensors data" ORDER BY "ID"')]
                c.close()
                self.assertGreaterEqual(len(ids), 50)
                self.assertEqual(ids, list(range(1, len(ids) + 1)))     # без пропусков: снимок целостный
        finally:
            stop.set()
            t.join()
        self.assertEqual(errors, [])

    def test_rollback_journal_mode(self):
        self.run_with_writer("DELETE")

    def test_wal_mode(self):
        self.run_with_writer("WAL")

    def test_waits_for_exclusive_lock(self):
        c = sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)
        c.execute("BEGIN EXCLUSIVE")
        threading.Timer(1.5, lambda: (c.execute("COMMIT"), c.close())).start()
        t = time.time()
        msg = self.reply("get-weather-db a12zF9")
        self.assertGreaterEqual(time.time() - t, 1.0)
        self.assert_db_reply(msg, "a12zF9")


class TestStuckDatabase(Base):
    def test_gives_up_when_database_stays_locked(self):
        saved = wm.DB_BUSY_TIMEOUT, wm.DB_COPY_TIMEOUT
        wm.DB_BUSY_TIMEOUT, wm.DB_COPY_TIMEOUT = 0.5, 1
        self.addCleanup(lambda: setattr(wm, "DB_BUSY_TIMEOUT", saved[0]) or setattr(wm, "DB_COPY_TIMEOUT", saved[1]))
        c = sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)
        c.execute("BEGIN EXCLUSIVE")
        self.addCleanup(c.close)
        t = time.time()
        msg = self.reply("get-weather-db a12zF9")
        self.assertLess(time.time() - t, 8)          # не зависает, а сдаётся
        self.assertRegex(self.text_of(msg).strip(), r"^a12zF9 ОШИБКА: база данных занята")
        self.assertEqual(self.attachments(msg), [])
        self.assertEqual(self.leftovers(), [])


class FakeConn:
    """IMAP-соединение из одного письма (достаточно для process_uid)."""

    def __init__(self, raw):
        self.raw = raw
        head, _, _ = raw.partition(b"\r\n\r\n")
        self.head = head + b"\r\n\r\n"

    def uid(self, cmd, uid, spec):
        stamp = wm.imaplib.Time2Internaldate(time.time())
        if "HEADER" in spec:
            meta = f"1 (INTERNALDATE {stamp} RFC822.SIZE {len(self.raw)} BODY[HEADER] {{{len(self.head)}}}".encode()
            return "OK", [(meta, self.head), b")"]
        meta = f"1 (BODY[] {{{len(self.raw)}}}".encode()
        return "OK", [(meta, self.raw), b")"]


class Wd:
    def ping(self):
        pass


class TestEndToEnd(Base):
    def send_through_process_uid(self, subject, sender="user@example.com", extra_headers=None, body="x\n"):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = sender, "weather@example.com", subject
        m["Message-ID"] = f"<{time.time_ns()}@example.com>"
        m["Date"] = email_date()
        for k, v in (extra_headers or {}).items():
            m[k] = v
        m.set_content(body)
        sent = []
        orig = wm.smtp_send
        wm.smtp_send = lambda cfg, msg: sent.append(msg)
        self.addCleanup(setattr, wm, "smtp_send", orig)
        counters = wm.defaultdict(int)
        state = wm.State(self.cfg)
        action = wm.process_uid(self.cfg, state, FakeConn(m.as_bytes(policy=email.policy.SMTP)), "1",
                                {"user@example.com"}, counters, Wd())
        return action, sent, counters

    def test_whitelisted_sender_gets_database(self):
        action, sent, _ = self.send_through_process_uid("get-weather-db a12zF9")
        self.assertEqual(action, "delete")
        self.assertEqual(len(sent), 1)
        self.assert_db_reply(sent[0], "a12zF9")
        self.assertEqual(sent[0]["To"], "user@example.com")

    def test_command_in_body_through_mime(self):
        _, sent, _ = self.send_through_process_uid("запрос", body="get-weather-db q9W8e7\n")
        self.assert_db_reply(sent[0], "q9W8e7")

    def test_stranger_gets_nothing(self):
        action, sent, counters = self.send_through_process_uid("get-weather-db a12zF9", sender="evil@example.org")
        self.assertEqual(action, "delete")
        self.assertEqual(sent, [])
        self.assertEqual(counters["не из белого списка"], 1)

    def test_automatic_message_gets_nothing(self):
        _, sent, counters = self.send_through_process_uid("get-weather-db a12zF9",
                                                          extra_headers={"Auto-Submitted": "auto-generated"})
        self.assertEqual(sent, [])
        self.assertEqual(counters["автоматические"], 1)

    def test_rate_limit_applies(self):
        cfg = self.make_cfg(rate_limit_per_minute=1)
        state = wm.State(cfg)
        sent = []
        orig = wm.smtp_send
        wm.smtp_send = lambda c, msg: sent.append(msg)
        self.addCleanup(setattr, wm, "smtp_send", orig)
        counters = wm.defaultdict(int)
        for n in range(3):
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = "user@example.com", "weather@example.com", f"get-weather-db a12zF{n}"
            m["Message-ID"] = f"<{n}-{time.time_ns()}@example.com>"
            m["Date"] = email_date()
            m.set_content("x")
            wm.process_uid(cfg, state, FakeConn(m.as_bytes(policy=email.policy.SMTP)), "1",
                           {"user@example.com"}, counters, Wd())
        self.assertEqual(len(sent), 1)
        self.assertEqual(counters["сверх лимита ответов"], 2)


class FakeImap(FakeConn):
    """Ящик из одного письма: SEARCH / FETCH / STORE / expunge - всё, что нужно run_cycle."""

    def __init__(self, raw):
        super().__init__(raw)
        self.stored, self.expunged, self.copied, self.closed = [], False, [], False

    def uid(self, cmd, uid=None, *spec):
        if cmd == "SEARCH":
            return "OK", [b"" if self.stored else b"1"]
        if cmd == "STORE":
            self.stored.append(uid)
            return "OK", [b""]
        if cmd == "COPY":
            self.copied.append(uid)
            return "OK", [b""]
        return super().uid(cmd, uid, spec[0])

    def expunge(self):
        self.expunged = True

    def logout(self):
        self.closed = True


class TestWholeCycle(Base):
    def test_run_cycle_replies_and_deletes_request(self):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = "user@example.com", "weather@example.com", "get-weather-db a12zF9"
        m["Message-ID"] = "<cycle@example.com>"
        m["Date"] = email_date()
        m.set_content("x")
        imap = FakeImap(m.as_bytes(policy=email.policy.SMTP))
        sent = []
        saved = wm.connect_with_retry, wm.smtp_send
        wm.connect_with_retry = lambda cfg, wd: imap
        wm.smtp_send = lambda cfg, msg: sent.append(msg)
        self.addCleanup(lambda: (setattr(wm, "connect_with_retry", saved[0]), setattr(wm, "smtp_send", saved[1])))
        wm.run_cycle(self.cfg, wm.State(self.cfg), Wd())
        self.assertEqual(len(sent), 1)
        self.assert_db_reply(sent[0], "a12zF9")
        self.assertEqual(imap.stored, ["1"])
        self.assertTrue(imap.expunged and imap.closed)


def email_date():
    return email.utils.formatdate(localtime=True)


if __name__ == "__main__":
    unittest.main(verbosity=1)
