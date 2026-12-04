#!/usr/bin/env python3
# Program:   weather-base
# File:      test_weather_base.py
# Created:   2026-12-02
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Тесты weather-base: запускают настоящий бинарник на временной копии базы.

    make test
    python3 tests/test_weather_base.py [-v]

Переменная WB_BIN - путь к бинарнику (по умолчанию ../weather-base),
WB_SAMPLE_DB - база для проверки на реальных данных (необязательно).
"""
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import wb_sync_client as wc  # noqa: E402

BIN = os.environ.get("WB_BIN", os.path.join(HERE, "..", "weather-base"))
SAMPLE = os.environ.get("WB_SAMPLE_DB", "")
T = '"Sensors data"'


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_db(path, rows=0, wal=False, start_id=1, ts0=1_700_000_000):
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute(wc.SCHEMA)
    add_rows(con, rows, start_id, ts0)
    con.close()


def add_rows(con, n, start_id=None, ts0=1_700_000_000):
    if start_id is None:
        start_id = (con.execute('SELECT COALESCE(MAX("ID"),0) FROM %s' % T).fetchone()[0]) + 1
    data = []
    for i in range(start_id, start_id + n):
        data.append((i, ts0 + i * 120, 5.0 + (i % 50) / 10.0, 740.0 + (i % 30) / 7.0,
                     60.0 + (i % 40) / 3.0, 20.1, 20.3, 20.2))
    with con:
        con.executemany('INSERT INTO %s VALUES (?,?,?,?,?,?,?,?)' % T, data)


def dump(path):
    con = sqlite3.connect(path)
    try:
        return con.execute('SELECT %s FROM %s ORDER BY "ID"' % (wc.COLS, T)).fetchall()
    finally:
        con.close()


class Server:
    def __init__(self, db, env=None, extra=()):
        self.port = free_port()
        self.url = "http://127.0.0.1:%d" % self.port
        e = dict(os.environ)
        e.update(env or {})
        self.proc = subprocess.Popen([BIN, "-d", db, "-p", str(self.port), "-b", "127.0.0.1", *extra],
                                     env=e, stderr=subprocess.PIPE)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("сервер не запустился")

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        err = self.proc.stderr.read().decode()
        self.proc.stderr.close()
        return err


class Base(unittest.TestCase):
    wal = False
    rows = 2500

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wbtest")
        self.db = os.path.join(self.tmp, "weather_data.db")
        make_db(self.db, self.rows, wal=self.wal)
        self.srv = Server(self.db)
        self.cl = wc.Client(self.srv.url)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def writer(self):
        c = sqlite3.connect(self.db, timeout=5)
        self.addCleanup(c.close)
        return c

    def local(self):
        c = sqlite3.connect(os.path.join(self.tmp, "local.db"))
        self.addCleanup(c.close)
        return c

    def settle(self):
        time.sleep(2.1)       # сервер доверяет кэшу только для файла, не менявшегося >= 2 с


class TestProtocol(Base):
    def test_info(self):
        i = self.cl.info()
        self.assertEqual((i["proto"], i["rows"], i["min_id"], i["max_id"], i["chunk"]), (1, 2500, 1, 2500, 1024))
        self.assertEqual(i["max_ts"], 1_700_000_000 + 2500 * 120)
        self.assertEqual(i["pressure_unit"], "mmhg")

    def test_rows_binary_roundtrip(self):
        rows, more = self.cl.rows(0, limit=10000)
        self.assertFalse(more)
        self.assertEqual(rows, dump(self.db))

    def test_rows_paging_and_range(self):
        rows, more = self.cl.rows(100, limit=50)
        self.assertTrue(more)
        self.assertEqual([r[0] for r in rows], list(range(101, 151)))
        rows, more = self.cl.rows(1024, upto=2048)
        self.assertFalse(more)
        self.assertEqual((rows[0][0], rows[-1][0], len(rows)), (1025, 2048, 1024))
        rows, more = self.cl.rows(2500)
        self.assertEqual((rows, more), ([], False))

    def test_tsv_and_headers(self):
        with urllib.request.urlopen(self.srv.url + "/v1/rows?after=2498&fmt=tsv") as r:
            self.assertEqual(r.headers["X-Rows"], "2")
            self.assertEqual(r.headers["X-More"], "0")
            lines = r.read().decode().splitlines()
        self.assertTrue(lines[0].startswith("ID\tTimestamp"))
        self.assertEqual(lines[1].split("\t")[0], "2499")

    def test_nulls(self):
        con = self.writer()
        with con:
            con.execute('INSERT INTO %s VALUES (2501,NULL,NULL,741.5,NULL,NULL,NULL,NULL)' % T)
        rows, _ = self.cl.rows(2500)
        self.assertEqual(rows, [(2501, None, None, 741.5, None, None, None, None)])

    def test_errors(self):
        def code(path, method="GET"):
            req = urllib.request.Request(self.srv.url + path, method=method)
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(code("/nope"), 404)
        self.assertEqual(code("/v1/info", "POST"), 405)
        self.assertEqual(code("/v1/rows?after=abc"), 400)
        self.assertEqual(code("/v1/rows?fmt=xml"), 400)
        self.assertEqual(code("/healthz"), 200)
        self.assertEqual(code("/v1/info", "HEAD"), 200)

    def test_digest_matches_local(self):
        d = self.cl.digest()
        self.assertEqual(d["count"], 3)
        loc = self.local()
        wc.sync(loc, self.cl)
        self.assertEqual(wc.local_digest(loc, 1024, 3), d["crc"])


class TestSync(Base):
    def test_full_then_incremental(self):
        loc = self.local()
        st = wc.sync(loc, self.cl)
        self.assertEqual(st["appended"], 2500)
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))
        self.assertEqual(wc.sync(loc, self.cl)["appended"], 0)
        add_rows(self.writer(), 700)
        st = wc.sync(loc, self.cl)
        self.assertEqual((st["appended"], st["repaired_chunks"], st["verified"]), (700, 0, False))
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))

    def test_digest_incremental_after_append(self):
        loc = self.local()
        wc.sync(loc, self.cl)
        self.settle()
        first = self.cl.digest()
        add_rows(self.writer(), 1200)               # теперь 3700 записей, 4 блока
        d = self.cl.digest()
        self.assertEqual(d["count"], 4)
        self.assertEqual(d["crc"][:2], first["crc"][:2])
        wc.sync(loc, self.cl)
        self.assertEqual(wc.local_digest(loc, 1024, 4), d["crc"])

    def test_detect_edit(self):
        loc = self.local()
        wc.sync(loc, self.cl)
        self.settle()
        with self.writer() as c:
            c.execute('UPDATE %s SET "BMP280_press"=111.5 WHERE "ID"=300' % T)
        self.settle()
        st = wc.sync(loc, self.cl, verify=True)
        self.assertEqual((st["verified"], st["repaired_chunks"]), (True, 1))
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))
        self.assertEqual(wc.sync(loc, self.cl, verify=True)["repaired_chunks"], 0)

    def test_detect_delete_middle_and_tail(self):
        loc = self.local()
        wc.sync(loc, self.cl)
        self.settle()
        with self.writer() as c:
            c.execute('DELETE FROM %s WHERE "ID" BETWEEN 1100 AND 1110' % T)
            c.execute('DELETE FROM %s WHERE "ID">2490' % T)
        self.settle()
        st = wc.sync(loc, self.cl)                  # без verify: должно сработать по числу записей
        self.assertTrue(st["verified"])
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))

    def test_edit_after_incremental_scan_is_not_lost(self):
        """Правка, сделанная до неполной (инкрементальной) проверки, должна найтись при verify."""
        loc = self.local()
        wc.sync(loc, self.cl)
        self.settle()
        self.cl.digest()
        with self.writer() as c:
            c.execute('UPDATE %s SET "HTU21D_hum"=1.0 WHERE "ID"=5' % T)
        add_rows(self.writer(), 5)
        self.settle()
        self.cl.digest()                            # обычное обращение - инкрементальное
        time.sleep(0)                               # MIN_FULL_INTERVAL = 30 с: проверим через rescan=1
        self.srv.stop()
        self.srv = Server(self.db, extra=("-r", "1"))
        self.cl = wc.Client(self.srv.url)
        st = wc.sync(loc, self.cl, verify=True)
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))
        self.assertTrue(st["verified"])

    def test_server_db_replaced(self):
        loc = self.local()
        wc.sync(loc, self.cl)
        self.settle()
        self.cl.digest()
        os.unlink(self.db)
        make_db(self.db, 1500, ts0=1_800_000_000)   # новая, меньшая база
        self.settle()
        wc.sync(loc, self.cl, verify=True)
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))


class TestWal(TestSync):
    wal = True


class TestRobustness(Base):
    def raw(self, data, timeout=3):
        s = socket.create_connection(("127.0.0.1", self.srv.port), timeout)
        s.sendall(data)
        out = b""
        try:
            while True:
                b = s.recv(65536)
                if not b:
                    break
                out += b
        except socket.timeout:
            pass
        except ConnectionResetError:     # сервер закрыл соединение, не дочитав мусор - это нормально
            pass
        s.close()
        return out

    def test_keepalive_and_pipelining(self):
        req = b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n" * 3 + b"GET /healthz HTTP/1.1\r\nConnection: close\r\n\r\n"
        out = self.raw(req)
        self.assertEqual(out.count(b"HTTP/1.1 200 OK"), 4)

    def test_garbage_and_oversize(self):
        self.assertIn(b"400", self.raw(b"HELLO\r\n\r\n").split(b"\r\n")[0])
        out = self.raw(b"GET / HTTP/1.1\r\nX: " + b"a" * 6000)
        self.assertTrue(out == b"" or b"431" in out.split(b"\r\n")[0])   # ответ мог потеряться из-за RST
        self.assertEqual(self.cl.info()["rows"], 2500)      # сервер жив

    def test_stalled_clients_do_not_block(self):
        stalled = []
        for _ in range(5):                                   # недописанные запросы
            s = socket.create_connection(("127.0.0.1", self.srv.port))
            s.sendall(b"GET /v1/info HTTP/1.1\r\nHost:")
            stalled.append(s)
        t = time.time()
        self.assertEqual(self.cl.info()["rows"], 2500)
        self.assertLess(time.time() - t, 1.0)
        for s in stalled:
            s.close()

    def test_connection_limit(self):
        socks = [socket.create_connection(("127.0.0.1", self.srv.port)) for _ in range(60)]
        time.sleep(0.3)
        for s in socks:
            s.close()
        time.sleep(0.2)
        self.assertEqual(self.cl.info()["rows"], 2500)

    def test_slow_reader_does_not_block_writer(self):
        """Клиент не читает большой ответ - запись станции в базу не должна зависнуть."""
        con = self.writer()
        add_rows(con, 40000)
        s = socket.create_connection(("127.0.0.1", self.srv.port))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.sendall(b"GET /v1/rows?after=0&limit=50000 HTTP/1.1\r\n\r\n")
        time.sleep(0.5)
        t = time.time()
        add_rows(con, 1)                                     # sqlite timeout=5 с
        self.assertLess(time.time() - t, 1.0)
        self.assertEqual(self.cl.info()["rows"], 42501)      # и остальные клиенты обслуживаются
        s.close()

    def test_no_writes_to_database_dir(self):
        before = (os.stat(self.db).st_mtime_ns, sorted(os.listdir(self.tmp)))
        wc.sync(self.local(), self.cl, verify=True)
        self.cl.digest(verify=True)
        after = (os.stat(self.db).st_mtime_ns, sorted(os.listdir(self.tmp)))
        self.assertEqual(before[0], after[0])
        self.assertEqual([f for f in after[1] if f != "local.db"], before[1])

    def test_missing_database(self):
        os.rename(self.db, self.db + ".bak")
        for path in ("/v1/info", "/v1/digest", "/v1/rows"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(self.srv.url + path)
            self.assertEqual(cm.exception.code, 503)
        self.assertEqual(self.cl.get("/healthz"), b"ok\n")   # сам сервер при этом жив
        os.rename(self.db + ".bak", self.db)
        self.assertEqual(self.cl.info()["rows"], 2500)


class TestEdgeCases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wbtest")
        self.db = os.path.join(self.tmp, "w.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_sparse_and_nonpositive_ids(self):
        make_db(self.db, 10)
        con = sqlite3.connect(self.db)
        add_rows(con, 11, start_id=5000)
        with con:
            con.execute('INSERT INTO %s VALUES (0,1,1,1,1,1,1,1)' % T)
            con.execute('INSERT INTO %s VALUES (-7,2,1,1,1,1,1,1)' % T)
        con.close()
        srv = Server(self.db)
        try:
            cl = wc.Client(srv.url)
            i = cl.info()
            self.assertEqual((i["rows"], i["min_id"], i["max_id"]), (21, 1, 5010))
            d = cl.digest()
            self.assertEqual(d["count"], 5)
            self.assertEqual(d["crc"][1:4], [0, 0, 0])
            loc = sqlite3.connect(os.path.join(self.tmp, "local.db"))
            wc.sync(loc, cl, verify=True)
            loc.close()
            want = [r for r in dump(self.db) if r[0] > 0]
            self.assertEqual(dump(os.path.join(self.tmp, "local.db")), want)
        finally:
            srv.stop()

    def test_odd_query_values(self):
        make_db(self.db, 50)
        srv = Server(self.db)
        try:
            def get(q):
                try:
                    with urllib.request.urlopen(srv.url + q) as r:
                        return r.status, r.read()
                except urllib.error.HTTPError as e:
                    return e.code, b""
            self.assertEqual(get("/v1/rows?limit=0&fmt=tsv")[0], 200)          # зажимается до 1
            self.assertEqual(get("/v1/rows?limit=-5&fmt=tsv")[0], 200)
            self.assertEqual(get("/v1/rows?after=-100&limit=3")[0], 200)
            self.assertEqual(get("/v1/rows?after=9223372036854775807")[0], 200)
            self.assertEqual(get("/v1/rows?upto=-1")[0], 200)
            self.assertEqual(get("/v1/rows?limit=99999999999999999999")[0], 400)
            self.assertEqual(get("/v1/rows?after=")[0], 400)
            self.assertEqual(get("/v1/rows?after=1&after=2&xafter=9")[0], 200)
            self.assertEqual(get("/v1/rows?limit=10000000")[0], 200)           # зажимается до 50000
            self.assertEqual(wc.Client(srv.url).info()["rows"], 50)
        finally:
            srv.stop()

    def test_fuzz_and_abrupt_disconnects(self):
        import random
        make_db(self.db, 3000)
        srv = Server(self.db)
        rnd = random.Random(12345)
        try:
            port = srv.port
            valid = [b"GET /v1/info HTTP/1.1\r\n\r\n",
                     b"GET /v1/rows?after=5&limit=100 HTTP/1.1\r\nConnection: close\r\n\r\n",
                     b"GET /v1/digest?verify=1 HTTP/1.0\r\n\r\n",
                     b"HEAD /v1/rows HTTP/1.1\r\n\r\n"]
            for n in range(400):
                kind = n % 4
                if kind == 0:
                    data = bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 600)))
                elif kind == 1:
                    v = rnd.choice(valid)
                    data = v[:rnd.randint(1, len(v))]
                elif kind == 2:
                    data = b"GET /" + bytes(rnd.choice(b"abc/?&=%0123456789.-") for _ in range(rnd.randint(0, 900))) + b" HTTP/1.1\r\n\r\n"
                else:
                    data = rnd.choice(valid) * rnd.randint(1, 6)
                s = socket.create_connection(("127.0.0.1", port), 2)
                try:
                    s.sendall(data)
                    if rnd.random() < 0.5:
                        s.settimeout(0.05)
                        try:
                            s.recv(100)
                        except OSError:
                            pass
                    if rnd.random() < 0.5:         # оборвать «жёстко», с RST
                        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                finally:
                    s.close()
            # большой ответ и обрыв клиента на середине
            for _ in range(20):
                s = socket.create_connection(("127.0.0.1", port), 2)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                s.sendall(b"GET /v1/rows?limit=50000 HTTP/1.1\r\n\r\n")
                s.recv(1000)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                s.close()
            time.sleep(0.3)
            self.assertIsNone(srv.proc.poll(), "сервер упал")
            self.assertEqual(wc.Client(srv.url).info()["rows"], 3000)
            loc = sqlite3.connect(os.path.join(self.tmp, "local.db"))
            wc.sync(loc, wc.Client(srv.url), verify=True)
            loc.close()
            self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))
        finally:
            err = srv.stop()
        self.assertNotIn("ERROR: AddressSanitizer", err)
        self.assertNotIn("runtime error", err)

    def test_concurrent_writer_during_scans(self):
        import threading
        make_db(self.db, 3000, wal=True)
        srv = Server(self.db)
        stop = threading.Event()
        errors = []

        def writer():
            con = sqlite3.connect(self.db, timeout=5)
            try:
                while not stop.is_set():
                    add_rows(con, 5)
                    time.sleep(0.01)
            except Exception as e:                    # noqa: BLE001
                errors.append(e)
            finally:
                con.close()
        th = threading.Thread(target=writer)
        th.start()
        try:
            cl = wc.Client(srv.url)
            loc = sqlite3.connect(os.path.join(self.tmp, "local.db"))
            for _ in range(15):
                wc.sync(loc, cl, verify=True)
                time.sleep(0.05)
        finally:
            stop.set()
            th.join()
        try:
            self.assertEqual(errors, [])
            self.settle_and_sync(srv, loc)
        finally:
            loc.close()
            srv.stop()

    def settle_and_sync(self, srv, loc):
        time.sleep(2.2)
        cl = wc.Client(srv.url)
        wc.sync(loc, cl, verify=True)
        wc.sync(loc, cl, verify=True)
        self.assertEqual(dump(os.path.join(self.tmp, "local.db")), dump(self.db))


class TestSystemd(unittest.TestCase):
    def test_notify_and_watchdog(self):
        tmp = tempfile.mkdtemp(prefix="wbtest")
        try:
            db = os.path.join(tmp, "w.db")
            make_db(db, 10)
            sock_path = os.path.join(tmp, "notify.sock")
            ns = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            ns.bind(sock_path)
            ns.settimeout(5)
            srv = Server(db, env={"NOTIFY_SOCKET": sock_path, "WATCHDOG_USEC": "1500000"})
            try:
                msgs = []
                t0 = time.time()
                while time.time() - t0 < 3 and sum(m == "WATCHDOG=1" for m in msgs) < 3:
                    msgs.append(ns.recv(256).decode())
                self.assertTrue(any(m.startswith("READY=1") for m in msgs), msgs)
                self.assertGreaterEqual(sum(m == "WATCHDOG=1" for m in msgs), 3, msgs)
                srv.proc.terminate()
                srv.proc.wait(5)
                ns.settimeout(1)
                self.assertEqual(ns.recv(256).decode(), "STOPPING=1")
            finally:
                srv.stop()
                ns.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(SAMPLE and os.path.exists(SAMPLE), "WB_SAMPLE_DB не задан")
class TestSample(unittest.TestCase):
    def test_sample(self):
        tmp = tempfile.mkdtemp(prefix="wbtest")
        try:
            db = os.path.join(tmp, "w.db")
            shutil.copy(SAMPLE, db)
            srv = Server(db)
            try:
                cl = wc.Client(srv.url)
                con = sqlite3.connect(os.path.join(tmp, "local.db"))
                wc.sync(con, cl, verify=True)
                con.close()
                self.assertEqual(dump(os.path.join(tmp, "local.db")), dump(db))
            finally:
                srv.stop()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if not os.path.exists(BIN):
        sys.exit("Нет бинарника %s - сначала выполните make" % BIN)
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[a for a in sys.argv if a != "-v"])
