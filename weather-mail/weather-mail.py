#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Program:   weather-mail
# File:      weather-mail.py
# Created:   2026-11-08
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""
weather-mail - почтовый интерфейс к погодной станции.

Раз в poll_interval секунд программа заходит на почтовый ящик (IMAP), читает
письма, отвечает на команды отправителей из белого списка (SMTP) и удаляет
обработанные письма. Только стандартная библиотека Python 3.

Настройки: /etc/weather-mail.conf (путь можно переопределить ключом -c).
Работает под systemd (Type=notify): отправляет READY=1 и WATCHDOG=1.
SIGHUP - перечитать конфигурацию, SIGTERM/SIGINT - корректное завершение.
"""

from __future__ import annotations

import argparse
import configparser
import datetime as dt
import email
import email.policy
import email.utils
import html
import imaplib
import logging
import math
import os
import re
import shutil
import signal
import smtplib
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from collections import OrderedDict, defaultdict, deque
from email.message import EmailMessage
from html.parser import HTMLParser

VERSION = "1.2.1"
CONFIG_PATH = "/etc/weather-mail.conf"
TMP_PREFIX = "weather-mail-"

log = logging.getLogger("weather-mail")

MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря")

# ключ команды -> (режим weather-reporter, описание)
COMMANDS = {
    "1": ("current", "текущая погода"),
    "2": ("1h", "статистика за последний час"),
    "3": ("24h", "статистика за последние 24 часа"),
    "4": ("today", "статистика с начала текущих суток"),
    "5": ("workday", "статистика с начала рабочего дня"),
    "6": ("7d", "статистика за последние 7 дней"),
    "7": ("31d", "статистика за последний месяц (31 день)"),
}

# Техническая команда (в списке команд для пользователя не показывается):
#   get-weather-db <ID>  - ответить копией базы данных; ID - код запроса из 6 латинских
#   букв и цифр, программа его не придумывает, а возвращает как получила.
DB_COMMAND = "get-weather-db"
DB_BUSY_TIMEOUT = 10      # сколько ждать одну блокировку базы станцией, секунд
DB_COPY_TIMEOUT = 30      # сколько всего можно ждать копию, прежде чем сдаться, секунд

ARCHIVE_PLOTS = ("temperature_ds18b20", "pressure_bmp280",
                 "humidity_htu21d", "temperature_bmp280_htu21d")


# --------------------------------------------------------------------------
# Конфигурация
# --------------------------------------------------------------------------

class ConfigError(Exception):
    pass


class SendError(Exception):
    """Не удалось отправить ответ (письмо остаётся в ящике для повтора)."""


def _parse_hhmm(value: str, name: str) -> dt.time:
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return dt.datetime.strptime(value, fmt).time()
        except ValueError:
            pass
    raise ConfigError(f"параметр {name}: ожидается HH:MM или HH:MM:SS, получено {value!r}")


class Config:
    def __init__(self, path: str):
        cp = configparser.ConfigParser(interpolation=None)  # '%' в паролях допустим
        try:
            with open(path, encoding="utf-8") as fh:
                cp.read_file(fh)
        except OSError as e:
            raise ConfigError(f"не удалось прочитать {path}: {e}")
        except configparser.Error as e:
            raise ConfigError(f"ошибка разбора {path}: {e}")
        self.path = path

        def get(section, key, default=None):
            try:
                value = cp.get(section, key).strip()
            except (configparser.NoSectionError, configparser.NoOptionError):
                value = ""
            if value == "":
                if default is None:
                    raise ConfigError(f"не задан обязательный параметр [{section}] {key}")
                return default
            return value

        def get_int(section, key, default, lo, hi):
            raw = get(section, key, str(default))
            try:
                number = int(raw)
            except ValueError:
                raise ConfigError(f"параметр {key}: ожидается целое число, получено {raw!r}")
            if not lo <= number <= hi:
                raise ConfigError(f"параметр {key}: допустимо {lo}..{hi}, получено {number}")
            return number

        def get_security(section, key, default):
            value = get(section, key, default).lower()
            if value not in ("ssl", "starttls", "none"):
                raise ConfigError(f"параметр {key}: допустимо ssl | starttls | none")
            return value

        # --- [mail]
        self.provider = get("mail", "provider", "custom").lower()
        if self.provider not in ("custom", "gmail"):
            raise ConfigError("параметр provider: допустимо custom | gmail")
        gmail = self.provider == "gmail"
        self.imap_host = get("mail", "imap_host", "imap.gmail.com" if gmail else None)
        self.imap_security = get_security("mail", "imap_security", "ssl")
        self.imap_port = get_int("mail", "imap_port", 993 if self.imap_security == "ssl" else 143, 1, 65535)
        self.imap_folder = get("mail", "imap_folder", "INBOX")
        self.username = get("mail", "username")
        self.password = get("mail", "password")
        if gmail:   # Google показывает пароль приложения группами через пробел
            self.password = re.sub(r"\s+", "", self.password)
        # как удалять обработанные письма: expunge - обычное удаление;
        # trash - сначала скопировать в Корзину (для Gmail: иначе письма лишь архивируются)
        self.delete_mode = get("mail", "delete_mode", "trash" if gmail else "expunge").lower()
        if self.delete_mode not in ("expunge", "trash"):
            raise ConfigError("параметр delete_mode: допустимо expunge | trash")
        self.trash_folder = get("mail", "trash_folder", "")   # пусто - определить автоматически
        self.smtp_host = get("mail", "smtp_host", "smtp.gmail.com" if gmail else None)
        self.smtp_security = get_security("mail", "smtp_security", "ssl")
        default_smtp_port = {"ssl": 465, "starttls": 587, "none": 25}[self.smtp_security]
        self.smtp_port = get_int("mail", "smtp_port", default_smtp_port, 1, 65535)
        self.smtp_username = get("mail", "smtp_username", self.username)
        self.smtp_password = get("mail", "smtp_password", self.password)
        if gmail:
            self.smtp_password = re.sub(r"\s+", "", self.smtp_password)
        self.from_address = get("mail", "from_address", self.username).lower()
        if "@" not in self.from_address:
            raise ConfigError("[mail] from_address: нужен адрес вида name@domain "
                              "(или укажите username в виде адреса)")
        self.from_name = get("mail", "from_name", "Weather Mail")

        # --- [general]
        self.whitelist_file = get("general", "whitelist_file")
        self.poll_interval = get_int("general", "poll_interval", 60, 5, 3600)
        self.max_age = get_int("general", "max_age_hours", 6, 1, 24 * 365) * 3600
        self.rate_limit = get_int("general", "rate_limit_per_minute", 10, 1, 1000)
        self.max_messages = get_int("general", "max_messages_per_cycle", 100, 1, 10000)
        self.max_message_bytes = get_int("general", "max_message_kb", 1024, 16, 102400) * 1024
        # верхние пределы подобраны так, чтобы одна операция не превышала окно watchdog (300 с)
        self.net_timeout = get_int("general", "net_timeout", 30, 5, 60)
        self.reporter_timeout = get_int("general", "reporter_timeout", 60, 5, 120)
        # auto - как решит система; 4 - только IPv4 (если у сервера нет IPv6 в интернет,
        # иначе в журнале вместо настоящей ошибки появляется "Network is unreachable")
        self.ip_version = get("general", "ip_version", "auto").lower()
        if self.ip_version not in ("auto", "4"):
            raise ConfigError("параметр ip_version: допустимо auto | 4")
        # сколько раз повторить неудачное подключение к IMAP внутри одного опроса
        # (паузы 3, 6, 10, 15, 20 с); 0 - не повторять
        self.connect_retries = get_int("general", "connect_retries", 2, 0, 5)
        self.max_attachment = get_int("general", "max_attachment_mb", 20, 1, 100) * 1024 * 1024
        self.db_path = get("general", "db_path", "/weather_fs/weather_data.db")
        self.reporter_path = get("general", "reporter_path", "/usr/local/bin/weather-reporter")
        self.tmp_dir = get("general", "tmp_dir", "/tmp")
        self.archive_dir = get("general", "archive_dir", "/weather_station_archive")
        self.plot_archive_dir = get("general", "plot_archive_dir", "/weather_station_plot_archive")
        self.workday_start = _parse_hhmm(get("general", "workday_start", "06:00"), "workday_start")
        self.stale_minutes = get_int("general", "stale_minutes", 10, 1, 10000)
        self.pressure_unit = get("general", "pressure_unit", "auto").lower()
        if self.pressure_unit not in ("auto", "pa", "hpa", "mmhg"):
            raise ConfigError("параметр pressure_unit: допустимо auto | pa | hpa | mmhg")
        self.log_level = get("general", "log_level", "INFO").upper()
        if self.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise ConfigError("параметр log_level: допустимо DEBUG | INFO | WARNING | ERROR")


def load_whitelist(path: str) -> set:
    """Один адрес на строку, '#' - комментарий. Файл читается при каждом цикле."""
    result = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            addr = email.utils.parseaddr(line)[1] or line
            result.add(addr.strip().lower())
    return result


# --------------------------------------------------------------------------
# systemd: sd_notify и watchdog
# --------------------------------------------------------------------------

class Watchdog:
    def __init__(self):
        self.addr = os.environ.get("NOTIFY_SOCKET")
        try:
            self.interval = int(os.environ.get("WATCHDOG_USEC", "0")) / 1e6
        except ValueError:
            self.interval = 0.0
        self.step = max(1.0, min(5.0, self.interval / 4)) if self.interval else 5.0

    def notify(self, state: str) -> None:
        if not self.addr:
            return
        addr = self.addr
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
                sock.settimeout(2)
                sock.connect(addr)
                sock.sendall(state.encode("utf-8"))
        except OSError:
            pass

    def ping(self) -> None:
        self.notify("WATCHDOG=1")

    def sleep(self, seconds: float, ctl: "Control") -> None:
        """Сон короткими шагами с пингом watchdog; прерывается по сигналу."""
        end = time.monotonic() + seconds
        while not ctl.stop.is_set() and not ctl.reload.is_set():
            self.ping()
            left = end - time.monotonic()
            if left <= 0:
                break
            ctl.stop.wait(min(left, self.step))


class Control:
    def __init__(self):
        self.stop = threading.Event()
        self.reload = threading.Event()


# --------------------------------------------------------------------------
# Форматирование
# --------------------------------------------------------------------------

def fmt_dt(d: dt.datetime) -> str:
    """'8 ноября 2026, 18:57:12' (местное время сервера). Месяц словом - чтобы дата
    в наших ответах не распознавалась как запрос архива, если пользователь процитирует ответ."""
    d = d.astimezone()
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}, {d:%H:%M:%S}"


def fmt_date(d: dt.date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def fmt_age(sec: float) -> str:
    minutes = int(sec // 60)
    if minutes < 60:
        return f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} ч {minutes} мин"
    return f"{hours // 24} сут"


def num(value, digits: int = 2):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    text = f"{number:.{digits}f}"
    zero = "0." + "0" * digits if digits else "0"
    return zero if text.lstrip("-") == zero else text  # без "-0.0"


def guide_text(cfg: Config) -> str:
    start = cfg.workday_start.strftime("%H:%M")
    return (
        "**Краткое руководство по командам**\n"
        "(команду можно написать в теме или в тексте письма):\n"
        "  **1** - текущая погода\n"
        "  **2** - статистика за последний час\n"
        "  **3** - статистика за последние 24 часа\n"
        "  **4** - статистика с начала текущих суток\n"
        f"  **5** - статистика с начала рабочего дня (с {start})\n"
        "  **6** - статистика за последние 7 дней\n"
        "  **7** - статистика за последний месяц (31 день)\n"
        "  **ДД.ММ.ГГГГ** или **ГГГГ-ММ-ДД** - архив за указанную дату (текст и графики)\n"
        "Если команда не распознана, будет отправлена текущая погода."
    )


# --------------------------------------------------------------------------
# Текущая погода (единственное прямое обращение к БД)
# --------------------------------------------------------------------------

def read_current(cfg: Config):
    uri = "file:" + urllib.parse.quote(cfg.db_path) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        con.execute("PRAGMA query_only = ON")
        return con.execute(
            'SELECT "Timestamp", "DS18B20_temp", "BMP280_press", "HTU21D_hum", '
            '"BMP280_HTU21D_avg_temp" FROM "Sensors data" '
            'ORDER BY "Timestamp" DESC LIMIT 1').fetchone()
    finally:
        con.close()


def pressure_text(cfg: Config, value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v):
        return None
    unit = cfg.pressure_unit
    if unit == "auto":
        unit = "pa" if v > 20000 else ("hpa" if v > 850 else "mmhg")
    mmhg = {"pa": v / 100.0 * 0.750061683, "hpa": v * 0.750061683, "mmhg": v}[unit]
    return f"{mmhg:.2f} мм рт. ст."


def weather_block(cfg: Config, now: dt.datetime) -> str:
    try:
        rec = read_current(cfg)
    except (sqlite3.Error, OSError) as e:
        log.error("чтение базы данных: %s", e)
        return "**Текущая погода: данные недоступны (не удалось прочитать базу данных).**"
    if rec is None:
        return "**Текущая погода: в базе данных пока нет записей.**"
    ts, t_out, press, hum, t_in = rec

    when, age = "время записи неизвестно", None
    try:
        ts = float(ts)
        when = fmt_dt(dt.datetime.fromtimestamp(ts))
        age = now.timestamp() - ts
    except (TypeError, ValueError, OverflowError, OSError):
        pass

    def val(text, unit=""):
        return "**" + (f"{text} {unit}".strip() if text is not None else "нет данных") + "**"

    lines = [
        f"**Текущая погода** (данные от {when}):",
        f"  Температура на улице: {val(num(t_out), '°C')}",
        f"  Атмосферное давление: {val(pressure_text(cfg, press))}",
        f"  Влажность воздуха: {val(num(hum), '%')}",
        f"  Температура в помещении: {val(num(t_in), '°C')}",
    ]
    if age is not None and age > cfg.stale_minutes * 60:
        lines.append(f"**ВНИМАНИЕ: данные устарели, последняя запись получена {fmt_age(age)} назад. "
                     "Возможно, погодная станция не работает.**")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Статистика (через weather-reporter)
# --------------------------------------------------------------------------

def make_stats(cfg: Config, key: str):
    """-> (данные | None, имя вложения | None, описание ошибки | None)"""
    mode = COMMANDS[key][0]
    args, tag = [mode], mode
    if mode == "workday":   # начало рабочего дня weather-reporter берёт из того же файла настроек
        args += ["--config", cfg.path]
    try:
        # отдельный каталог на каждый запрос + уникальное имя файла внутри
        tmpdir = tempfile.mkdtemp(prefix=TMP_PREFIX, dir=cfg.tmp_dir)
    except OSError as e:
        log.error("временный каталог: %s", e)
        return None, None, "не удалось создать временный каталог"
    try:
        report = os.path.join(tmpdir, f"weather_stats_{tag}_{uuid.uuid4().hex[:8]}.txt")
        cmd = [cfg.reporter_path, *args, cfg.db_path, report]
        log.debug("запуск: %s", cmd)
        try:
            proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=cfg.reporter_timeout,
                                  cwd=tmpdir, check=False)
        except subprocess.TimeoutExpired:
            log.error("weather-reporter: превышено время ожидания (%d с)", cfg.reporter_timeout)
            return None, None, "превышено время ожидания"
        except OSError as e:
            log.error("weather-reporter не запустился: %s", e)
            return None, None, "программа статистики не запустилась"
        if proc.returncode != 0:
            tail = proc.stderr.decode("utf-8", "replace").strip()[-300:]
            log.error("weather-reporter: код %s: %s", proc.returncode, tail)
            return None, None, f"программа статистики завершилась с ошибкой (код {proc.returncode})"
        try:
            size = os.path.getsize(report)
        except OSError:
            return None, None, "файл отчёта не был создан"
        if size == 0:
            return None, None, "отчёт пустой"
        if size > cfg.max_attachment:
            return None, None, "отчёт слишком большой для отправки"
        with open(report, "rb") as fh:
            return fh.read(), f"weather_stats_{tag}.txt", None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def cleanup_stale_tmp(cfg: Config) -> None:
    """При старте убираем каталоги, оставшиеся после аварийного завершения."""
    try:
        for name in os.listdir(cfg.tmp_dir):
            if name.startswith(TMP_PREFIX):
                shutil.rmtree(os.path.join(cfg.tmp_dir, name), ignore_errors=True)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Разбор письма: команда / дата
# --------------------------------------------------------------------------

_SUBJ_PREFIX = re.compile(r"^\s*(?:re|fw|fwd|aw|sv|отв|ответ|пер|переслано)\s*(?:\[\d+\])?\s*:\s*", re.I)
_QUOTE_WORDS = re.compile(r"wrote|писал|написал|пишет|schrieb|a écrit", re.I)
_DMY = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
_ISO = re.compile(r"(?<![\d-])(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_SKIP_LEAD = " \t\r\n\ufeff\u200b\xa0"
_DB_CMD = re.compile(re.escape(DB_COMMAND) + r"(?![\w-])(?P<rest>.*)$", re.I)
_DB_ID = re.compile(r"[A-Za-z0-9]{6}")


def clean_subject(subject: str) -> str:
    s = (subject or "").replace("\r", " ").replace("\n", " ")
    for _ in range(10):
        new = _SUBJ_PREFIX.sub("", s, count=1)
        if new == s:
            break
        s = new
    return s.strip()


def strip_quoted(text: str) -> str:
    """Отбрасывает цитирование предыдущей переписки и подпись (по возможности)."""
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        s = line.strip()
        if s.startswith(">"):
            continue
        if line.rstrip() == "--":
            break
        if re.match(r"^-{2,}\s*(original message|исходное сообщение|пересылаемое сообщение|forwarded message)", s, re.I):
            break
        if s.endswith(":") and ("@" in s or _QUOTE_WORDS.search(s)):
            break
        out.append(line)
    return "\n".join(out)[:20000]


def find_dates(text: str) -> list:
    """Даты DD.MM.YYYY и YYYY-MM-DD в порядке появления; несуществующая дата -> None."""
    found = []
    for m in _DMY.finditer(text):
        found.append((m.start(), int(m.group(3)), int(m.group(2)), int(m.group(1))))
    for m in _ISO.finditer(text):
        found.append((m.start(), int(m.group(1)), int(m.group(2)), int(m.group(3))))
    found.sort()
    result = []
    for _, y, mo, d in found:
        try:
            result.append(dt.date(y, mo, d))
        except ValueError:
            result.append(None)
    return result


def pick_command(subject: str, body: str):
    """Тема, затем текст письма: команда определяется по первому символу.
    -> (ключ команды, распознана ли команда)"""
    for text in (subject, body):
        first = text.lstrip(_SKIP_LEAD)[:1]
        if first in COMMANDS:
            return first, True
    return "1", False


def parse_db_request(subject: str, body: str):
    """Техническая команда «get-weather-db <ID>»: в теме или в начале текста письма
    (как и обычные команды: сначала тема, потом текст).
    -> None - это не она | ID | "" - команда есть, но код отсутствует или некорректен"""
    for text in (subject, body):
        text = text.lstrip(_SKIP_LEAD)
        m = _DB_CMD.match(text.split("\n", 1)[0].strip())
        if m:
            tokens = m.group("rest").split()
            return tokens[0] if tokens and _DB_ID.fullmatch(tokens[0]) else ""
        if text[:1] in COMMANDS:             # обычная команда в теме - до текста дело не доходит
            return None
    return None


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def extract_text(msg) -> str:
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception:
        part = None
    if part is None:
        return ""
    try:
        text = part.get_content()
    except Exception:
        try:
            text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        except Exception:
            return ""
    if part.get_content_type() == "text/html":
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
        except Exception:
            pass
        text = "".join(parser.parts)
    return text


# --------------------------------------------------------------------------
# Формирование ответа
# --------------------------------------------------------------------------

def to_html(text: str) -> str:
    body = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(text, quote=False))
    return ('<div style="white-space:pre-wrap;font-family:Arial,Helvetica,sans-serif;'
            'font-size:14px;line-height:1.4">' + body + "</div>")


def finish_reply(cfg: Config, to: str, orig_mid, subject: str, text: str, attachments) -> EmailMessage:
    msg = EmailMessage(policy=email.policy.SMTP.clone(cte_type="7bit"))
    msg["From"] = email.utils.formataddr((cfg.from_name, cfg.from_address))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=cfg.from_address.split("@", 1)[1])
    if orig_mid:
        msg["In-Reply-To"] = orig_mid
        msg["References"] = orig_mid
    msg["Auto-Submitted"] = "auto-replied"          # защита от почтовых петель
    msg["X-Auto-Response-Suppress"] = "All"
    # текст размечается **так** для жирного: в обычной части маркеры убираются,
    # а в HTML-части превращаются в <b>
    msg.set_content(text.replace("**", ""), charset="utf-8")
    msg.add_alternative(to_html(text), subtype="html", charset="utf-8")
    for name, maintype, subtype, data in attachments:
        if maintype == "text":
            msg.add_attachment(data.decode("utf-8", "replace"), subtype=subtype,
                               charset="utf-8", filename=name)
        else:
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg


DB_TABLE = '"Sensors data"'
TRIM_TARGET = 0.97   # оставляем около 97% лимита: размер после усечения предсказывается приблизительно


def trim_copy(path, limit):
    """Оставляет в КОПИИ только самые новые записи, чтобы файл уложился в limit байт.
    Оригинал не затрагивается: функция работает только с файлом копии.
    -> (оставлено, было, время самой старой оставшейся записи) | None, если усечение не помогло"""
    con = sqlite3.connect(path, isolation_level=None, timeout=DB_BUSY_TIMEOUT)
    try:
        total = con.execute(f"SELECT COUNT(*) FROM {DB_TABLE}").fetchone()[0]
        keep, size = total, os.path.getsize(path)
        for _ in range(8):
            if size <= limit:
                break
            new_keep = int(keep * TRIM_TARGET * limit / size)
            if new_keep >= keep:
                new_keep = keep - 1
            if new_keep < 1:
                return None
            keep = new_keep
            con.execute(f'DELETE FROM {DB_TABLE} WHERE "Timestamp" IS NULL OR "Timestamp" < '
                        f'(SELECT "Timestamp" FROM {DB_TABLE} ORDER BY "Timestamp" DESC LIMIT 1 OFFSET ?)',
                        (keep - 1,))
            con.execute("VACUUM")
            size = os.path.getsize(path)
        if size > limit:
            return None
        kept, oldest = con.execute(f'SELECT COUNT(*), MIN("Timestamp") FROM {DB_TABLE}').fetchone()
        return kept, total, oldest
    finally:
        con.close()


def make_db_copy(cfg: Config):
    """Целостная копия базы данных (backup API SQLite: можно копировать, пока станция
    пишет в базу, а не просто читать файл). Исходная база открывается только на чтение.
    -> (данные | None, время создания | None, описание ошибки | None, пояснение об усечении | None)"""
    try:
        tmpdir = tempfile.mkdtemp(prefix=TMP_PREFIX, dir=cfg.tmp_dir)
    except OSError as e:
        log.error("временный каталог: %s", e)
        return None, None, "не удалось создать временный каталог", None
    try:
        copy = os.path.join(tmpdir, "weather_data.db")
        uri = "file:" + urllib.parse.quote(cfg.db_path) + "?mode=ro"
        src = dst = None
        deadline = time.monotonic() + DB_COPY_TIMEOUT

        def progress(status, remaining, total):
            # backup() при занятой базе повторяет попытки бесконечно: без этой проверки
            # зависшая запись станции подвесила бы весь weather-mail (и watchdog перезапустил бы его)
            if time.monotonic() > deadline:
                raise TimeoutError

        try:
            src = sqlite3.connect(uri, uri=True, timeout=DB_BUSY_TIMEOUT)
            dst = sqlite3.connect(copy)
            src.backup(dst, progress=progress)
            created = dt.datetime.now().astimezone()
        except TimeoutError:
            log.error("копия базы данных %s: база занята дольше %d с", cfg.db_path, DB_COPY_TIMEOUT)
            return None, None, "база данных занята, копию создать не удалось", None
        except (sqlite3.Error, OSError) as e:
            log.error("копия базы данных %s: %s", cfg.db_path, e)
            return None, None, "не удалось создать копию базы данных", None
        finally:
            for con in (dst, src):
                if con is not None:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass
        try:
            size = os.path.getsize(copy)
            note = None
            if size > cfg.max_attachment:
                too_big = (f"копия базы данных ({size / 1048576:.1f} МБ) больше допустимого "
                           f"размера вложения ({cfg.max_attachment // 1048576} МБ)")
                try:
                    res = trim_copy(copy, cfg.max_attachment)
                except sqlite3.Error as e:
                    log.error("усечение копии: %s", e)
                    res = None
                if res is None:
                    return None, None, too_big, None
                kept, total, oldest = res
                since = ""
                try:
                    since = f", начиная с {dt.datetime.fromtimestamp(int(oldest)):%d.%m.%Y %H:%M:%S}"
                except (TypeError, ValueError, OverflowError, OSError):
                    pass
                note = f"Копия усечена: оставлены самые новые записи ({kept} из {total}){since}"
                log.info("копия базы усечена до %d из %d записей", kept, total)
            with open(copy, "rb") as fh:
                return fh.read(), created, None, note
        except OSError as e:
            log.error("копия базы данных: %s", e)
            return None, None, "не удалось прочитать копию базы данных", None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def build_db_reply(cfg, db_id):
    """Ответ на get-weather-db: только код запроса, время создания копии и сама копия -
    без руководства, текущей погоды и прочего, что бывает в ответах на обычные команды."""
    if not db_id:
        return "Weather-DB", f"Неверная команда. Формат: {DB_COMMAND} <код из 6 латинских букв и цифр>", []
    data, created, err, note = make_db_copy(cfg)
    subject = f"Weather-DB {db_id}"
    if data is None:
        return subject, f"{db_id} ОШИБКА: {err}", []
    return (subject, f"{db_id} {created:%d.%m.%Y %H:%M:%S}",
            [(f"weather_data_{db_id}.db", "application", "x-sqlite3", data)])


def build_weather_reply(cfg, now, key, recognized):
    mode, label = COMMANDS[key]
    if recognized:
        requested = f"Запрошено: {label} (команда {key})"
    else:
        requested = "Запрошено: текущая погода (команда не распознана, использована команда по умолчанию)"
    parts = [f"**{requested}**", f"Письмо обработано: {fmt_dt(now)}", "", weather_block(cfg, now), ""]
    attachments = []
    if mode != "current" and recognized:
        data, name, err = make_stats(cfg, key)
        if data is None:
            parts += [f"**Не удалось сформировать отчёт со статистикой: {err}.**", ""]
        else:
            attachments.append((name, "text", "plain", data))
            parts += [f"**Отчёт со статистикой ({label}) - во вложении.**", ""]
    parts.append(guide_text(cfg))
    return "Weather-Mail", "\n".join(parts), attachments


def collect_archive(cfg: Config, day: dt.date):
    iso = day.isoformat()
    candidates = [(os.path.join(cfg.archive_dir, f"{iso}.txt"), f"weather_{iso}.txt", "text", "plain")]
    for stem in ARCHIVE_PLOTS:
        candidates.append((os.path.join(cfg.plot_archive_dir, iso, f"{stem}.png"),
                           f"{stem}_{iso}.png", "image", "png"))
    attachments, skipped, total = [], [], 0
    for path, name, maintype, subtype in candidates:
        try:
            if not os.path.isfile(path):
                continue
            size = os.path.getsize(path)
            if total + size > cfg.max_attachment:
                skipped.append(name)
                continue
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as e:
            log.warning("архив: %s: %s", path, e)
            continue
        total += len(data)
        attachments.append((name, maintype, subtype, data))
    return attachments, skipped


def build_archive_reply(cfg, now, dates):
    valid = []
    for d in dates:
        if d is not None and d not in valid:
            valid.append(d)
    attachments = []
    if not valid:
        parts = ["**Запрошен архив, но указанная дата некорректна (такой даты нет в календаре).**",
                 f"Письмо обработано: {fmt_dt(now)}", ""]
    else:
        day = valid[0]
        parts = [f"**Запрошен архив за: {fmt_date(day)}**",
                 f"Письмо обработано: {fmt_dt(now)}", ""]
        if len(valid) > 1:
            parts += ["В письме указано несколько дат, обработана первая.", ""]
        attachments, skipped = collect_archive(cfg, day)
        if attachments:
            parts += [f"**Файлов во вложении: {len(attachments)}.**", ""]
        else:
            parts += ["**В архиве отсутствуют запрошенные данные.**", ""]
        if skipped:
            parts += [f"Не отправлено из-за ограничения размера: {', '.join(skipped)}.", ""]
    parts.append(guide_text(cfg))
    return "Weather-Archive", "\n".join(parts), attachments


def compose_reply(cfg: Config, sender: str, mid, subject: str, body: str) -> EmailMessage:
    now = dt.datetime.now().astimezone()
    subj = clean_subject(subject)
    text = strip_quoted(body)
    db_id = parse_db_request(subj, text)         # техническая команда - раньше всех остальных
    dates = find_dates(subj + "\n" + text)
    if db_id is not None:
        out_subject, out_text, attachments = build_db_reply(cfg, db_id)
        log.info("ответ %s: %s %s%s", sender, DB_COMMAND, db_id or "(неверный код)",
                 "" if attachments else " - без вложения")
    elif dates:                                  # дата в письме: остальные команды игнорируются
        out_subject, out_text, attachments = build_archive_reply(cfg, now, dates)
        log.info("ответ %s: архив", sender)
    else:
        key, recognized = pick_command(subj, text)
        out_subject, out_text, attachments = build_weather_reply(cfg, now, key, recognized)
        log.info("ответ %s: команда %s%s", sender, key, "" if recognized else " (по умолчанию)")
    return finish_reply(cfg, sender, mid, out_subject, out_text, attachments)


# --------------------------------------------------------------------------
# Почта: IMAP / SMTP
# --------------------------------------------------------------------------

def imap_connect(cfg: Config):
    ctx = ssl.create_default_context()
    if cfg.imap_security == "ssl":
        conn = imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port, ssl_context=ctx, timeout=cfg.net_timeout)
    else:
        conn = imaplib.IMAP4(cfg.imap_host, cfg.imap_port, timeout=cfg.net_timeout)
        if cfg.imap_security == "starttls":
            conn.starttls(ssl_context=ctx)
    try:
        conn.login(cfg.username, cfg.password)
        typ, _ = conn.select(cfg.imap_folder)
        if typ != "OK":
            raise imaplib.IMAP4.error(f"не удалось открыть папку {cfg.imap_folder}")
    except Exception:
        try:
            conn.shutdown()
        except Exception:
            pass
        raise
    return conn


_ORIG_GETADDRINFO = socket.getaddrinfo
IMAP_RETRY_PAUSES = (3, 6, 10, 15, 20)


def apply_ip_version(cfg: Config) -> None:
    """ip_version = 4: все исходящие соединения программы идут только по IPv4
    (imaplib и smtplib берут адреса через socket.getaddrinfo)."""
    if cfg.ip_version == "4":
        def ipv4_only(host, port, family=0, type=0, proto=0, flags=0):
            return _ORIG_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
        socket.getaddrinfo = ipv4_only
    else:
        socket.getaddrinfo = _ORIG_GETADDRINFO


def _transient(e: Exception) -> bool:
    """Сбой, после которого имеет смысл сразу повторить попытку (обрыв, таймаут,
    временная ошибка сервера). Неверный пароль и т.п. не повторяются."""
    if isinstance(e, ssl.SSLCertVerificationError):
        return False
    if isinstance(e, (OSError, imaplib.IMAP4.abort)):
        return True
    return isinstance(e, imaplib.IMAP4.error) and bool(
        re.search(r"UNAVAILABLE|internal server error|temporar", str(e), re.I))


def _pause(seconds: float, wd: "Watchdog") -> None:
    end = time.monotonic() + seconds
    while True:
        wd.ping()
        left = end - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(left, 1.0))


def connect_with_retry(cfg: Config, wd: "Watchdog"):
    """imap_connect с быстрыми повторами: одиночные обрывы проходят незаметно."""
    attempt = 0
    while True:
        try:
            return imap_connect(cfg)
        except (OSError, imaplib.IMAP4.error) as e:
            if attempt >= cfg.connect_retries or not _transient(e):
                raise
            pause = IMAP_RETRY_PAUSES[attempt]
            attempt += 1
            log.debug("подключение к IMAP не удалось (%s: %s), повтор через %d с (%d из %d)",
                      type(e).__name__, e, pause, attempt, cfg.connect_retries)
            _pause(pause, wd)


def next_delay(poll_interval: int, fails: int) -> float:
    """Пауза до следующего опроса: при сбоях растёт (x2 за каждую подряд неудачу), максимум 2 минуты."""
    if not fails:
        return poll_interval
    return min(poll_interval * (2 ** min(fails - 1, 6)), max(120, poll_interval))


def smtp_open(cfg: Config):
    """SMTP-соединение с выполненным входом (использовать в `with`)."""
    ctx = ssl.create_default_context()
    helo = socket.gethostname()      # без getfqdn(): он может надолго зависнуть без DNS
    if cfg.smtp_security == "ssl":
        smtp = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, local_hostname=helo,
                                timeout=cfg.net_timeout, context=ctx)
    else:
        smtp = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, local_hostname=helo, timeout=cfg.net_timeout)
    try:
        if cfg.smtp_security == "starttls":
            smtp.ehlo()
            smtp.starttls(context=ctx)
        smtp.ehlo()
        if cfg.smtp_username:
            smtp.login(cfg.smtp_username, cfg.smtp_password)
    except Exception:
        smtp.close()
        raise
    return smtp


def smtp_send(cfg: Config, msg: EmailMessage) -> None:
    with smtp_open(cfg) as smtp:
        smtp.send_message(msg, from_addr=cfg.from_address, to_addrs=[msg["To"]])


_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)$')


def find_trash_folder(conn, cfg: Config):
    """Имя папки «Корзина» в том виде, как её нужно передавать в IMAP-команды
    (для Gmail имя зависит от языка аккаунта, поэтому ищем по атрибуту \\Trash)."""
    if cfg.trash_folder:
        return cfg.trash_folder
    try:
        typ, data = conn.list()
    except Exception as e:
        log.warning("LIST: %s", e)
        return None
    if typ != "OK":
        return None
    for item in data or []:
        if not isinstance(item, (bytes, bytearray)):
            continue
        m = _LIST_RE.match(bytes(item).decode("latin-1", "replace").strip())
        if m and "\\trash" in m.group("flags").lower():
            name = m.group("name").strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            return name
    return None


def imap_quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def test_connection(cfg: Config) -> int:
    """--test-mail: проверка входа в IMAP и SMTP без отправки писем."""
    ok = True
    try:
        conn = imap_connect(cfg)
        try:
            typ, data = conn.uid("SEARCH", None, "UNDELETED")
            count = len(data[0].split()) if typ == "OK" and data and data[0] else 0
            print(f"IMAP: вход выполнен, папка {cfg.imap_folder}, писем: {count}")
            if cfg.delete_mode == "trash":
                trash = find_trash_folder(conn, cfg)
                if trash:
                    print(f"IMAP: удалённые письма будут перемещаться в {trash!r}")
                else:
                    print("IMAP: папка «Корзина» не найдена - письма будут удаляться обычным способом "
                          "(укажите trash_folder в настройках)")
        finally:
            try:
                conn.logout()
            except Exception:
                pass
    except Exception as e:
        ok = False
        print(f"IMAP: ОШИБКА: {e}")
        if cfg.provider == "gmail":
            print("  Для Gmail нужен пароль приложения (не пароль от аккаунта), "
                  "а в аккаунте должна быть включена двухэтапная аутентификация.")
    try:
        with smtp_open(cfg):
            print(f"SMTP: вход выполнен ({cfg.smtp_host}:{cfg.smtp_port})")
    except Exception as e:
        ok = False
        print(f"SMTP: ОШИБКА: {e}")
    return 0 if ok else 1


def delete_message(conn, cfg: Config, uid: str, state_trash: dict) -> None:
    """Помечает письмо удалённым (для delete_mode=trash сначала копирует в Корзину)."""
    if cfg.delete_mode == "trash":
        if "name" not in state_trash:
            state_trash["name"] = find_trash_folder(conn, cfg)
            if not state_trash["name"]:
                log.warning("папка «Корзина» не найдена, письма удаляются обычным способом "
                            "(задайте trash_folder в настройках)")
        if state_trash["name"]:
            typ, _ = conn.uid("COPY", uid, imap_quote(state_trash["name"]))
            if typ != "OK":
                log.warning("не удалось скопировать письмо в %r, удаляю обычным способом",
                            state_trash["name"])
    conn.uid("STORE", uid, "+FLAGS", r"(\Deleted)")


_ADDR_RE = re.compile(r"^[^\s<>,;\"'()\[\]\\]+@[^\s<>,;\"'()\[\]\\]+$")


def sender_address(hdr):
    try:
        raw = str(hdr.get("From", "") or "")
    except Exception:
        return None
    addr = email.utils.parseaddr(raw)[1].strip().lower()
    return addr if _ADDR_RE.match(addr) else None


def is_automatic(hdr) -> bool:
    try:
        auto = str(hdr.get("Auto-Submitted", "no") or "no").strip().lower()
        prec = str(hdr.get("Precedence", "") or "").strip().lower()
    except Exception:
        return False
    return auto != "no" or prec in ("bulk", "junk", "list")


def clean_msgid(hdr):
    try:
        mid = str(hdr.get("Message-ID", "") or "").strip()
    except Exception:
        return None
    return mid if re.fullmatch(r"<[^\s<>]+>", mid) else None


def parse_fetch(data):
    meta, payload = [], b""
    for item in data or []:
        if isinstance(item, tuple):
            meta.append(item[0].decode("latin-1", "replace"))
            if not payload and len(item) > 1 and isinstance(item[1], (bytes, bytearray)):
                payload = bytes(item[1])
        elif isinstance(item, (bytes, bytearray)):
            meta.append(bytes(item).decode("latin-1", "replace"))
    return " ".join(meta), payload


def message_timestamp(meta: str, hdr):
    tup = imaplib.Internaldate2tuple(meta.encode("latin-1", "replace"))
    if tup:
        try:
            return time.mktime(tup)
        except (OverflowError, ValueError):
            pass
    try:
        return email.utils.parsedate_to_datetime(str(hdr.get("Date"))).timestamp()
    except Exception:
        return None


class RateLimiter:
    """Не более `limit` ответов за скользящую минуту на один адрес."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit, self.window = limit, window
        self.hist = defaultdict(deque)

    def _prune(self, key, now):
        q = self.hist[key]
        while q and now - q[0] >= self.window:
            q.popleft()
        if not q:
            self.hist.pop(key, None)

    def allow(self, key, now=None) -> bool:
        now = time.monotonic() if now is None else now
        self._prune(key, now)
        return len(self.hist.get(key, ())) < self.limit

    def record(self, key, now=None) -> None:
        now = time.monotonic() if now is None else now
        self.hist[key].append(now)


class State:
    def __init__(self, cfg: Config):
        self.rate = RateLimiter(cfg.rate_limit)
        self.handled = OrderedDict()   # Message-ID уже отправленных ответов (защита от дублей)

    def remember(self, mid) -> None:
        if mid:
            self.handled[mid] = time.time()
            while len(self.handled) > 1000:
                self.handled.popitem(last=False)


def process_uid(cfg, state, conn, uid, whitelist, counters, wd) -> str:
    """-> 'delete' | 'keep'"""
    typ, data = conn.uid("FETCH", uid, "(INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER])")
    if typ != "OK":
        return "keep"
    meta, raw_header = parse_fetch(data)
    if not raw_header and "BODY[HEADER]" not in meta:
        return "keep"                      # письмо исчезло между SEARCH и FETCH
    hdr = email.message_from_bytes(raw_header, policy=email.policy.default)

    sender = sender_address(hdr)
    if not sender or sender not in whitelist:
        counters["не из белого списка"] += 1
        return "delete"
    if sender in (cfg.from_address, cfg.username.lower()):
        counters["от самого себя"] += 1
        return "delete"
    ts = message_timestamp(meta, hdr)
    if ts is not None and time.time() - ts > cfg.max_age:
        counters["старше лимита"] += 1
        return "delete"
    if is_automatic(hdr):
        counters["автоматические"] += 1
        return "delete"
    mid = clean_msgid(hdr)
    if mid and mid in state.handled:
        return "delete"                    # ответ уже отправлен, но удалить письмо не успели
    if not state.rate.allow(sender):
        counters["сверх лимита ответов"] += 1
        log.warning("лимит %d ответов в минуту для %s исчерпан, письмо удалено без ответа",
                    cfg.rate_limit, sender)
        return "delete"

    m = re.search(r"RFC822\.SIZE\s+(\d+)", meta)
    size = int(m.group(1)) if m else None
    try:
        subject = str(hdr.get("Subject", "") or "")
    except Exception:
        subject = ""
    body = ""
    if size is None or size <= cfg.max_message_bytes:
        typ, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        if typ == "OK":
            _, raw = parse_fetch(data)
            if raw:
                full = email.message_from_bytes(raw, policy=email.policy.default)
                body = extract_text(full)
    wd.ping()
    reply = compose_reply(cfg, sender, mid, subject, body)
    wd.ping()
    try:
        smtp_send(cfg, reply)
    except smtplib.SMTPRecipientsRefused as e:
        log.warning("адрес %s отклонён сервером: %s", sender, e)
        return "delete"
    except (smtplib.SMTPException, OSError) as e:
        raise SendError(str(e)) from e
    state.rate.record(sender)
    state.remember(mid)
    return "delete"


def run_cycle(cfg: Config, state: State, wd: Watchdog) -> None:
    whitelist = load_whitelist(cfg.whitelist_file)     # ошибка чтения -> цикл пропускается
    counters = defaultdict(int)
    conn = connect_with_retry(cfg, wd)
    flagged = False
    trash = {}                                          # кэш имени папки «Корзина»
    try:
        wd.ping()
        typ, data = conn.uid("SEARCH", None, "UNDELETED")
        if typ != "OK":
            raise imaplib.IMAP4.error(f"SEARCH: {typ}")
        uids = data[0].split() if data and data[0] else []
        for raw_uid in uids[:cfg.max_messages]:
            uid = raw_uid.decode("ascii")
            wd.ping()
            try:
                action = process_uid(cfg, state, conn, uid, whitelist, counters, wd)
            except SendError as e:
                log.error("не удалось отправить ответ: %s (письмо оставлено, повтор в следующем цикле)", e)
                break
            if action == "delete":
                delete_message(conn, cfg, uid, trash)
                flagged = True
    finally:
        try:
            if flagged:
                conn.expunge()
        except Exception as e:
            log.warning("expunge: %s", e)
        try:
            conn.logout()
        except Exception:
            pass
    if counters:
        log.info("удалено без ответа: %s",
                 ", ".join(f"{k} - {v}" for k, v in sorted(counters.items())))


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def setup_logging(level: str = "INFO") -> None:
    fmt = "%(levelname)s %(message)s" if os.environ.get("JOURNAL_STREAM") \
        else "%(asctime)s %(levelname)s %(message)s"
    logging.basicConfig(stream=sys.stderr, format=fmt, level=getattr(logging, level, logging.INFO))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="weather-mail",
                                 description="Почтовый интерфейс к погодной станции")
    ap.add_argument("-c", "--config", default=CONFIG_PATH, help=f"файл настроек (по умолчанию {CONFIG_PATH})")
    ap.add_argument("--once", action="store_true", help="выполнить один цикл опроса и выйти")
    ap.add_argument("--check-config", action="store_true", help="проверить настройки и выйти")
    ap.add_argument("--test-mail", action="store_true",
                    help="проверить вход в IMAP и SMTP (письма не отправляются и не удаляются) и выйти")
    ap.add_argument("--version", action="version", version=f"weather-mail {VERSION}")
    args = ap.parse_args(argv)

    setup_logging()
    try:
        cfg = Config(args.config)
    except ConfigError as e:
        log.error("ошибка конфигурации: %s", e)
        return 2
    logging.getLogger().setLevel(cfg.log_level)
    apply_ip_version(cfg)
    if args.check_config:
        print("Конфигурация корректна")
        return 0
    if args.test_mail:
        return test_connection(cfg)

    ctl, wd, state = Control(), Watchdog(), State(cfg)
    signal.signal(signal.SIGTERM, lambda *_: ctl.stop.set())
    signal.signal(signal.SIGINT, lambda *_: ctl.stop.set())
    signal.signal(signal.SIGHUP, lambda *_: ctl.reload.set())

    cleanup_stale_tmp(cfg)
    log.info("weather-mail %s запущен, опрос каждые %d с", VERSION, cfg.poll_interval)
    wd.notify("READY=1\nSTATUS=работает")

    fails = 0
    while not ctl.stop.is_set():
        if ctl.reload.is_set():
            ctl.reload.clear()
            try:
                cfg = Config(args.config)
                state.rate.limit = cfg.rate_limit
                logging.getLogger().setLevel(cfg.log_level)
                apply_ip_version(cfg)
                log.info("конфигурация перечитана")
            except ConfigError as e:
                log.error("конфигурация не перечитана, работаю со старой: %s", e)
        try:
            run_cycle(cfg, state, wd)
            if fails:
                log.info("работа восстановлена после %d неудачных циклов", fails)
            fails = 0
        except (OSError, imaplib.IMAP4.error, smtplib.SMTPException, sqlite3.Error) as e:
            fails += 1
            log.error("ошибка цикла опроса (подряд: %d): %s: %s", fails, type(e).__name__, e)
            if cfg.provider == "gmail" and re.search(r"auth|password|credentials", str(e), re.I):
                log.error("Gmail: нужен пароль приложения (не пароль аккаунта); "
                          "проверьте вход командой: weather-mail --test-mail")
        except Exception:
            fails += 1
            log.exception("непредвиденная ошибка цикла опроса (подряд: %d)", fails)
        if args.once:
            break
        wd.sleep(next_delay(cfg.poll_interval, fails), ctl)    # при сбоях опрашиваем реже

    wd.notify("STOPPING=1")
    log.info("weather-mail остановлен")
    return 0


if __name__ == "__main__":
    sys.exit(main())
