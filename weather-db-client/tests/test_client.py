#!/usr/bin/env python3
# Program:   weather-db-client
# File:      test_client.py
# Created:   2026-11-21
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Проверка клиента get_weather_db.py против настоящего кода weather-mail (в памяти, без сети)."""
import configparser, email, email.policy, importlib.util, os, shutil, sqlite3, sys, tempfile, time, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
WM = os.path.join(HERE, "..", "..", "weather-mail", "weather-mail.py")
sys.path.insert(0, os.path.join(HERE, ".."))
import get_weather_db as gd

if not os.path.exists(os.path.join(HERE, "..", "..", "weather-mail", "weather-mail.py")):
    print("пропуск: рядом нет каталога weather-mail (тесты проверяют клиент против его кода)")
    sys.exit(0)

spec = importlib.util.spec_from_file_location("weather_mail", WM)
wm = importlib.util.module_from_spec(spec); spec.loader.exec_module(wm)
sys.path.insert(0, os.path.join(HERE, "..", "..", "weather-mail", "tests"))
import test_get_weather_db as T      # тестовые помощники weather-mail (mkdb, схема)

WEATHER, PROJECT = "weather@example.com", "project@example.com"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gd-test-"); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp + "/work"; os.mkdir(self.work)
        self.db = self.tmp + "/w.db"; T.mkdb(self.db, rows=30)
        wl = self.tmp + "/wl"; open(wl, "w").write(PROJECT + "\n")
        conf = self.tmp + "/wm.conf"
        open(conf, "w").write(f"[mail]\\nprovider=custom\\nimap_host=h\\nsmtp_host=h\\nusername={WEATHER}\\npassword=p\\n"
                              .replace("\\n", "\n") + f"[general]\nwhitelist_file={wl}\ndb_path={self.db}\ntmp_dir={self.work}\n")
        self.wcfg = wm.Config(conf)
        self.cp = configparser.ConfigParser(interpolation=None)
        self.cp.read_dict({"client": {"weather_address": WEATHER},
                           "smtp": {"host": "smtp.x", "username": PROJECT, "password": "p"},
                           "imap": {"host": "imap.x", "username": PROJECT, "password": "p"}})

    def reply_to(self, request):
        return wm.compose_reply(self.wcfg, PROJECT, request["Message-ID"], str(request["Subject"]),
                                request.get_body().get_content())


class TestPieces(Base):
    def test_ids(self):
        ids = {gd.new_request_id() for _ in range(500)}
        self.assertGreater(len(ids), 495)
        self.assertTrue(all(gd.ID_RE.fullmatch(i) for i in ids))

    def test_request_is_understood_by_weather_mail(self):
        req = gd.build_request(PROJECT, WEATHER, "a12zF9")
        self.assertEqual(req["Subject"], "get-weather-db a12zF9")
        for h in ("Auto-Submitted", "Precedence"):
            self.assertIsNone(req[h])
        self.assertEqual(wm.parse_db_request(str(req["Subject"]), req.get_body().get_content()), "a12zF9")
        self.assertFalse(wm.is_automatic(req))
        with self.assertRaises(ValueError):
            gd.build_request(PROJECT, WEATHER, "short")

    def test_parse_ok_error_foreign(self):
        req = gd.build_request(PROJECT, WEATHER, "a12zF9")
        rep = email.message_from_bytes(self.reply_to(req).as_bytes(), policy=email.policy.default)
        kind, created, name, data = gd.parse_reply(rep, "a12zF9", WEATHER.upper())
        self.assertEqual((kind, name), ("ok", "weather_data_a12zF9.db"))
        self.assertRegex(created, r"^\d\d\.\d\d\.\d{4} \d\d:\d\d:\d\d$")
        self.assertTrue(data.startswith(b"SQLite format 3"))
        self.assertIsNone(gd.parse_reply(rep, "ZZZZZZ", WEATHER))              # чужой ID
        self.assertIsNone(gd.parse_reply(rep, "a12zF9", "other@example.com"))   # чужой отправитель
        os.remove(self.db)
        rep = email.message_from_bytes(self.reply_to(req).as_bytes(), policy=email.policy.default)
        kind, reason, _, _ = gd.parse_reply(rep, "a12zF9", WEATHER)
        self.assertEqual(kind, "error"); self.assertIn("копию", reason)

    def test_check_sqlite(self):
        self.assertEqual(gd.check_sqlite(self.db), 30)
        bad = self.tmp + "/bad.db"; open(bad, "wb").write(b"x" * 500)
        with self.assertRaises(gd.DbRequestError): gd.check_sqlite(bad)
        other = self.tmp + "/o.db"; sqlite3.connect(other).execute("create table t(x)").connection.close()
        with self.assertRaises(gd.DbRequestError): gd.check_sqlite(other)


class FakeImap:
    def __init__(self, mailbox): self.mb, self.stored, self.expunged = mailbox, [], False
    def uid(self, cmd, uid, *a):
        if cmd == "SEARCH":
            want = a[1].strip('"')
            hits = [str(i + 1).encode() for i, m in enumerate(self.mb) if want in str(m["Subject"])]
            return "OK", [b" ".join(hits)]
        if cmd == "FETCH":
            return "OK", [(b"1 (BODY[] {1}", self.mb[int(uid) - 1].as_bytes()), b")"]
        if cmd == "STORE": self.stored.append(uid); return "OK", [b""]
    def expunge(self): self.expunged = True
    def logout(self): pass


class TestWholeRequest(Base):
    def run_request(self, **kw):
        mailbox, sent = [], []
        def fake_send(cp, msg):
            sent.append(msg); mailbox.append(self.reply_to(msg))        # «сервер» отвечает сразу
        orig = gd.smtp_send, gd.imap_open
        gd.smtp_send, gd.imap_open = fake_send, lambda cp: FakeImap(mailbox)
        self.addCleanup(lambda: (setattr(gd, "smtp_send", orig[0]), setattr(gd, "imap_open", orig[1])))
        out = self.tmp + "/copy.db"
        res = gd.request_db(self.cp, out, timeout=5, poll=1, **kw)
        return res, out, sent

    def test_full_cycle(self):
        (rid, created, rows), out, sent = self.run_request()
        self.assertEqual(rows, 30)
        self.assertEqual(sent[0]["Subject"], f"get-weather-db {rid}")
        self.assertEqual(T.table_rows(out), T.table_rows(self.db))
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".wdb-")], [])

    def test_weather_mail_error_is_reported_and_no_file(self):
        os.remove(self.db)
        with self.assertRaisesRegex(gd.DbRequestError, "не смог создать копию"):
            self.run_request()
        self.assertFalse(os.path.exists(self.tmp + "/copy.db"))

    def test_timeout_without_reply(self):
        gd.smtp_send, gd.imap_open = lambda cp, m: None, lambda cp: FakeImap([])
        t = time.time()
        with self.assertRaisesRegex(gd.DbRequestError, "не получен"):
            gd.request_db(self.cp, self.tmp + "/c.db", timeout=2, poll=1)
        self.assertLess(time.time() - t, 6)


if __name__ == "__main__":
    unittest.main()
