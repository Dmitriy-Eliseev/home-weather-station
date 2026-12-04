#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Program:   weather-db-client
# File:      get_weather_db.py
# Created:   2026-11-21
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""
get_weather_db - получить копию базы данных погодной станции по почте.

Отправляет weather-mail письмо «get-weather-db <ID>», ждёт ответ с этим ID и сохраняет
вложение (копию базы SQLite). Только стандартная библиотека Python 3.

Использование:
    get_weather_db.py -c client.ini -o /path/to/copy.db [--timeout 300] [--delete-reply]

Код возврата: 0 - копия получена и проверена, 1 - ошибка (текст в stderr), 2 - неверные аргументы.
Пример файла настроек: client.ini.example
"""
from __future__ import annotations

import argparse
import configparser
import email
import email.policy
import email.utils
import imaplib
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import string
import sys
import tempfile
import time
from email.message import EmailMessage

ID_ALPHABET = string.ascii_letters + string.digits
ID_RE = re.compile(r"[A-Za-z0-9]{6}")
# тело ответа: "<ID> ДД.ММ.ГГГГ ЧЧ:ММ:СС" либо "<ID> ОШИБКА: <причина>"
OK_RE = re.compile(r"^(?P<id>[A-Za-z0-9]{6}) (?P<d>\d\d)\.(?P<m>\d\d)\.(?P<y>\d{4}) (?P<t>\d\d:\d\d:\d\d)$")
ERR_RE = re.compile(r"^(?P<id>[A-Za-z0-9]{6}) ОШИБКА: (?P<reason>.+)$")


class DbRequestError(Exception):
    pass


def new_request_id() -> str:
    """Шесть случайных символов (латинские буквы и цифры) - криптостойкий генератор."""
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(6))


def build_request(from_addr: str, to_addr: str, request_id: str) -> EmailMessage:
    if not ID_RE.fullmatch(request_id):
        raise ValueError("ID должен состоять из 6 латинских букв и цифр")
    msg = EmailMessage()
    msg["From"], msg["To"] = from_addr, to_addr
    msg["Subject"] = f"get-weather-db {request_id}"
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=from_addr.split("@", 1)[1])
    # ВАЖНО: никаких Auto-Submitted / Precedence: bulk - weather-mail выбрасывает такие письма
    msg.set_content(f"get-weather-db {request_id}\n")
    return msg


def parse_reply(msg, request_id: str, weather_addr: str):
    """Разбирает письмо. -> None, если это не ответ на данный запрос;
    иначе ('ok', 'ДД.ММ.ГГГГ ЧЧ:ММ:СС', имя_файла, байты) или ('error', причина, None, None)."""
    sender = email.utils.parseaddr(str(msg.get("From", "")))[1].lower()
    if sender != weather_addr.lower():
        return None
    if str(msg.get("Subject", "")).strip() != f"Weather-DB {request_id}":
        return None
    body = msg.get_body(preferencelist=("plain",))
    text = (body.get_content() if body is not None else "").strip()
    first = text
    m = ERR_RE.match(first)
    if m and m.group("id") == request_id:
        return ("error", m.group("reason"), None, None)
    m = OK_RE.match(first)
    if not m or m.group("id") != request_id:
        raise DbRequestError(f"неожиданный текст ответа: {text[:100]!r}")
    atts = list(msg.iter_attachments())
    if len(atts) != 1:
        raise DbRequestError(f"во вложении ожидался один файл, получено {len(atts)}")
    created = f"{m.group('d')}.{m.group('m')}.{m.group('y')} {m.group('t')}"
    return ("ok", created, atts[0].get_filename(), atts[0].get_content())


def check_sqlite(path: str) -> int:
    """Проверяет, что файл - целая база SQLite с таблицей данных; -> число записей."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise DbRequestError("копия базы не прошла проверку целостности")
        return con.execute('SELECT COUNT(*) FROM "Sensors data"').fetchone()[0]
    except sqlite3.Error as e:
        raise DbRequestError(f"полученный файл - не база погодной станции: {e}")
    finally:
        con.close()


def _security(cp, section):
    value = cp.get(section, "security", fallback="ssl").lower()
    if value not in ("ssl", "starttls", "none"):
        raise DbRequestError(f"[{section}] security: допустимо ssl | starttls | none")
    return value


def _password(cp, section) -> str:
    """Пароли приложений Google показываются группами через пробел - пробелы убираем."""
    value = cp.get(section, "password")
    return re.sub(r"\s+", "", value) if "gmail" in cp.get(section, "host", fallback="").lower() else value


def smtp_send(cp, msg) -> None:
    sec = _security(cp, "smtp")
    host = cp.get("smtp", "host")
    default_port = {"ssl": 465, "starttls": 587, "none": 25}[sec]
    port = cp.getint("smtp", "port", fallback=default_port)
    ctx = ssl.create_default_context()
    cls = smtplib.SMTP_SSL if sec == "ssl" else smtplib.SMTP
    kw = {"context": ctx} if sec == "ssl" else {}
    with cls(host, port, timeout=30, **kw) as smtp:
        if sec == "starttls":
            smtp.starttls(context=ctx)
        smtp.login(cp.get("smtp", "username"), _password(cp, "smtp"))
        smtp.send_message(msg)


def imap_open(cp):
    sec = _security(cp, "imap")
    host = cp.get("imap", "host")
    port = cp.getint("imap", "port", fallback=993 if sec == "ssl" else 143)
    ctx = ssl.create_default_context()
    if sec == "ssl":
        conn = imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=30)
    else:
        conn = imaplib.IMAP4(host, port, timeout=30)
        if sec == "starttls":
            conn.starttls(ssl_context=ctx)
    conn.login(cp.get("imap", "username"), _password(cp, "imap"))
    typ, _ = conn.select(cp.get("imap", "folder", fallback="INBOX"))
    if typ != "OK":
        raise DbRequestError("не удалось открыть папку IMAP")
    return conn


def wait_for_reply(cp, request_id, weather_addr, timeout, poll, delete_reply):
    deadline = time.monotonic() + timeout
    while True:
        conn = None
        try:
            conn = imap_open(cp)
            typ, data = conn.uid("SEARCH", None, "SUBJECT", f'"Weather-DB {request_id}"')
            for uid in (data[0].split() if typ == "OK" and data and data[0] else []):
                typ, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
                raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
                if not raw:
                    continue
                result = parse_reply(email.message_from_bytes(raw, policy=email.policy.default),
                                     request_id, weather_addr)
                if result is None:
                    continue
                if delete_reply:
                    conn.uid("STORE", uid, "+FLAGS", r"(\Deleted)")
                    conn.expunge()
                return result
        except (OSError, imaplib.IMAP4.error) as e:      # временный сбой связи - пробуем ещё раз
            print(f"предупреждение: IMAP: {e}", file=sys.stderr)
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
        if time.monotonic() + poll > deadline:
            raise DbRequestError(f"ответ на запрос {request_id} не получен за {timeout} с")
        time.sleep(poll)


def request_db(cp, out_path, timeout=300, poll=15, delete_reply=False):
    """Главная функция. -> (ID, время создания копии, число записей). Файл out_path пишется атомарно."""
    weather_addr = cp.get("client", "weather_address")
    from_addr = cp.get("smtp", "from_address", fallback=cp.get("smtp", "username"))
    request_id = new_request_id()
    smtp_send(cp, build_request(from_addr, weather_addr, request_id))
    result = wait_for_reply(cp, request_id, weather_addr, timeout, poll, delete_reply)
    if result[0] == "error":
        raise DbRequestError(f"weather-mail не смог создать копию: {result[1]}")
    _, created, _, data = result
    out_dir = os.path.dirname(os.path.abspath(out_path))
    fd, tmp = tempfile.mkstemp(prefix=".wdb-", dir=out_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        rows = check_sqlite(tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return request_id, created, rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Получить копию базы погодной станции по почте")
    ap.add_argument("-c", "--config", required=True, help="файл настроек (см. client.ini.example)")
    ap.add_argument("-o", "--output", required=True, help="куда сохранить копию базы")
    ap.add_argument("--timeout", type=int, default=300, help="сколько ждать ответ, секунд (по умолчанию 300)")
    ap.add_argument("--poll", type=int, default=15, help="как часто проверять ящик, секунд (по умолчанию 15)")
    ap.add_argument("--delete-reply", action="store_true", help="удалить письмо-ответ после получения")
    args = ap.parse_args(argv)
    cp = configparser.ConfigParser(interpolation=None)
    try:
        with open(args.config, encoding="utf-8") as fh:
            cp.read_file(fh)
        rid, created, rows = request_db(cp, args.output, args.timeout, args.poll, args.delete_reply)
    except (DbRequestError, configparser.Error, OSError, smtplib.SMTPException, imaplib.IMAP4.error) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    print(f"{rid} {created}: копия сохранена в {args.output} (записей: {rows})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
