#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Program:   weather-bot
# File:      weather_bot.py
# Created:   2026-11-19
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""weather-bot — Telegram-бот метеостанции, устойчивый к блокировкам.

* Работает только с пользователями из белого списка (/etc/telegram-whitelist.conf),
  остальных молча игнорирует.
* Интерфейс — клавиатуры-меню (кнопки внизу экрана).
* Статистику и графики не считает: вызывает /usr/local/bin/weather-reporter и
  /usr/local/bin/weather-plot, текущую погоду читает из SQLite (только чтение).
* Если Telegram недоступен напрямую, сам находит рабочие бесплатные прокси
  (и/или использует ваши собственные), переключается между ними и периодически
  проверяет, не вернулся ли прямой доступ.
* Ничего не пишет на системный накопитель: временные файлы только в /tmp/weather-bot,
  логи — в stderr (journald).
"""
from __future__ import annotations

import argparse
import asyncio
import configparser
import contextlib
import json
import logging
import os
import random
import re
import shutil
import signal
import socket
import sqlite3
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from html import escape as html_escape
from pathlib import Path
from typing import Awaitable, Callable, Optional, Sequence
from urllib.parse import quote

try:  # без этих пакетов бот не запустится, но модуль можно импортировать (тесты)
    import aiohttp
    from aiohttp_socks import ProxyConnector
except ImportError:  # pragma: no cover
    aiohttp = None
    ProxyConnector = None

VERSION = "1.0.0"
DEFAULT_CONFIG = "/etc/weather-bot.conf"

log = logging.getLogger("weather-bot")


# =============================================================================
# Watchdog systemd
# =============================================================================
# Бот отмечает признаки жизни (HEALTH.touch()) в цикле опроса Telegram и при поиске прокси.
# Фоновая задача шлёт systemd «WATCHDOG=1» только пока отметки свежие. Если event loop завис
# или цикл опроса застрял, пинги прекращаются и systemd перезапускает бота (WatchdogSec в юните).
# Долгая недоступность Telegram — не зависание: пока бот ищет прокси и повторяет запросы,
# отметки идут (самый длинный промежуток между ними — около 4 минут).
HEALTH_MAX_STALL = 600  # секунд без признаков жизни → перестаём пинговать systemd


class Health:
    def __init__(self):
        self.last = time.monotonic()

    def touch(self) -> None:
        self.last = time.monotonic()

    def age(self) -> float:
        return time.monotonic() - self.last


HEALTH = Health()


def sd_notify(message: str) -> bool:
    """Отправить сообщение systemd (протокол sd_notify). Без NOTIFY_SOCKET ничего не делает."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), addr)
        return True
    except OSError as e:
        log.debug("sd_notify: %s", e)
        return False


async def watchdog_task() -> None:
    usec = os.environ.get("WATCHDOG_USEC")
    if not usec or not usec.isdigit() or int(usec) <= 0:
        return  # запуск не под watchdog
    interval = int(usec) / 2e6  # пингуем вдвое чаще, чем требует systemd
    warned = False
    while True:
        if HEALTH.age() < HEALTH_MAX_STALL:
            sd_notify("WATCHDOG=1")
            warned = False
        elif not warned:
            warned = True
            log.critical("нет признаков жизни %d с — перестаю пинговать watchdog, systemd перезапустит бота",
                         int(HEALTH.age()))
        await asyncio.sleep(interval)


# =============================================================================
# Конфигурация
# =============================================================================
class ConfigError(Exception):
    pass


class FatalError(Exception):
    """Ошибка, после которой продолжать работу нет смысла."""


@dataclass
class Config:
    token: str
    db: str = "/weather_fs/weather_data.db"
    reporter: str = "/usr/local/bin/weather-reporter"
    plotter: str = "/usr/local/bin/weather-plot"
    text_archive: str = "/weather_station_archive"
    plot_archive: str = "/weather_station_plot_archive"
    whitelist: str = "/etc/telegram-whitelist.conf"
    tmp_dir: str = "/tmp/weather-bot"
    tool_timeout: int = 60
    detailed_report: bool = False
    stale_minutes: int = 10
    max_update_age: int = 600
    log_level: str = "INFO"
    # прокси
    free_proxies: bool = True
    static_proxies: list = field(default_factory=list)
    extra_sources: list = field(default_factory=list)  # [(схема, url)]
    pool_target: int = 10
    pool_min: int = 3
    check_concurrency: int = 40
    max_candidates: int = 800
    check_timeout: int = 8
    ban_seconds: int = 900
    direct_probe_interval: int = 300


PROXY_URL_RE = re.compile(r"^(socks5|socks4|http)://\S+$", re.I)


def load_config(path: str) -> Config:
    cp = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    try:
        with open(path, encoding="utf-8") as f:
            cp.read_file(f)
    except FileNotFoundError:
        raise ConfigError(f"файл настроек не найден: {path}")
    except (OSError, configparser.Error) as e:
        raise ConfigError(f"не удалось прочитать {path}: {e}")

    try:
        st = os.stat(path)
        if st.st_mode & stat.S_IROTH:
            log.warning("файл %s доступен всем на чтение, а в нём токен бота: chmod 600", path)
    except OSError:
        pass

    def get(sec, key, default=""):
        return cp.get(sec, key, fallback=default).strip()

    def get_int(sec, key, default, lo=0):
        raw = get(sec, key, str(default))
        try:
            v = int(raw)
        except ValueError:
            raise ConfigError(f"[{sec}] {key}: ожидается целое число, получено {raw!r}")
        if v < lo:
            raise ConfigError(f"[{sec}] {key}: значение должно быть не меньше {lo}")
        return v

    def get_bool(sec, key, default):
        raw = get(sec, key, "yes" if default else "no").lower()
        if raw in ("1", "yes", "true", "on", "да"):
            return True
        if raw in ("0", "no", "false", "off", "нет"):
            return False
        raise ConfigError(f"[{sec}] {key}: ожидается yes/no, получено {raw!r}")

    token = get("telegram", "token")
    if not re.fullmatch(r"\d{3,}:[A-Za-z0-9_-]{20,}", token):
        raise ConfigError("[telegram] token не задан или имеет неверный формат (ожидается 123456:ABC...)")

    d = Config(token=token)
    cfg = Config(
        token=token,
        db=get("paths", "db", d.db),
        reporter=get("paths", "reporter", d.reporter),
        plotter=get("paths", "plotter", d.plotter),
        text_archive=get("paths", "text_archive", d.text_archive),
        plot_archive=get("paths", "plot_archive", d.plot_archive),
        whitelist=get("paths", "whitelist", d.whitelist),
        tmp_dir=get("paths", "tmp_dir", d.tmp_dir),
        tool_timeout=get_int("general", "tool_timeout", d.tool_timeout, 5),
        detailed_report=get_bool("general", "detailed_report", d.detailed_report),
        stale_minutes=get_int("general", "stale_minutes", d.stale_minutes, 1),
        max_update_age=get_int("general", "max_update_age", d.max_update_age, 0),
        log_level=get("general", "log_level", d.log_level).upper(),
        free_proxies=get_bool("proxy", "free_proxies", d.free_proxies),
        pool_target=get_int("proxy", "pool_target", d.pool_target, 1),
        pool_min=get_int("proxy", "pool_min", d.pool_min, 1),
        check_concurrency=get_int("proxy", "check_concurrency", d.check_concurrency, 1),
        max_candidates=get_int("proxy", "max_candidates", d.max_candidates, 10),
        check_timeout=get_int("proxy", "check_timeout", d.check_timeout, 2),
        ban_seconds=get_int("proxy", "ban_seconds", d.ban_seconds, 10),
        direct_probe_interval=get_int("proxy", "direct_probe_interval", d.direct_probe_interval, 30),
    )
    if cfg.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError("[general] log_level: DEBUG, INFO, WARNING или ERROR")
    if not os.path.isabs(cfg.tmp_dir) or cfg.tmp_dir.rstrip("/") in ("", "/tmp"):
        raise ConfigError("[paths] tmp_dir: нужен отдельный абсолютный каталог (например /tmp/weather-bot)")

    for p in re.split(r"[\s,]+", get("proxy", "static_proxies")):
        if not p:
            continue
        if not PROXY_URL_RE.match(p):
            raise ConfigError(f"[proxy] static_proxies: неверный адрес {p!r} (socks5://host:port, socks4://…, http://…)")
        cfg.static_proxies.append(p)
    for line in get("proxy", "extra_sources").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or parts[0].lower() not in ("socks5", "socks4", "http") or not parts[1].startswith("https://"):
            raise ConfigError(f"[proxy] extra_sources: ожидается «схема https://url», получено {line!r}")
        cfg.extra_sources.append((parts[0].lower(), parts[1]))
    return cfg


# =============================================================================
# Белый список
# =============================================================================
class Whitelist:
    """Файл с числовыми Telegram ID, по одному в строке; # — комментарий.
    Перечитывается автоматически при изменении файла (перезапуск не нужен)."""

    def __init__(self, path: str):
        self.path = path
        self._sig = None
        self._ids: frozenset = frozenset()

    def _load(self) -> None:
        try:
            st = os.stat(self.path)
        except OSError as e:
            if self._sig != "missing":
                log.error("белый список недоступен (%s): %s — доступ закрыт для всех", self.path, e)
            self._sig, self._ids = "missing", frozenset()
            return
        sig = (st.st_mtime_ns, st.st_size)
        if sig == self._sig:
            return
        try:
            text = Path(self.path).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            if self._sig != "unreadable":
                log.error("не удалось прочитать белый список %s: %s", self.path, e)
            self._sig, self._ids = "unreadable", frozenset()
            return
        ids = set()
        for n, line in enumerate(text.splitlines(), 1):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            tok = line.split()[0]
            if re.fullmatch(r"\d+", tok):
                ids.add(int(tok))
            else:
                log.warning("белый список, строка %d: %r — ожидается числовой ID, пропущено", n, tok)
        self._ids, self._sig = frozenset(ids), sig
        log.info("белый список загружен: %d польз.", len(ids))

    def allows(self, user_id) -> bool:
        self._load()
        return isinstance(user_id, int) and user_id in self._ids

    def count(self) -> int:
        self._load()
        return len(self._ids)


# =============================================================================
# Даты и периоды
# =============================================================================
_DATE_RE = re.compile(
    r"^\s*(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2}))\s*$"
)


def parse_date(text: str) -> Optional[date]:
    """ГГГГ-ММ-ДД, ДД.ММ.ГГГГ, ДД/ММ/ГГГГ, ДД.ММ.ГГ. Возвращает None, если не разобрать."""
    m = _DATE_RE.match(text or "")
    if not m:
        return None
    try:
        if m.group(1):
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        y = int(m.group(6))
        if y < 100:
            y += 2000
        return date(y, int(m.group(5)), int(m.group(4)))
    except ValueError:
        return None


@dataclass(frozen=True)
class Period:
    label: str
    args: tuple          # аргументы режима для weather-reporter и weather-plot
    tag: Optional[str] = None  # часть имени файлов графиков


PRESET_PERIODS = {
    "Последний 1 час": Period("Последний 1 час", ("1h",)),
    "Последние 24 часа": Period("Последние 24 часа", ("24h",)),
    "С начала текущих суток": Period("С начала текущих суток", ("today",)),
    "С начала рабочего дня": Period("С начала рабочего дня", ("workday",)),
    "Последняя неделя": Period("Последняя неделя", ("7d",)),
    "Последний месяц": Period("Последний месяц", ("31d",)),
}


def custom_period(d1: date, d2: date, today: Optional[date] = None) -> Period:
    """С 00:00:00 даты d1 по 23:59:59 даты d2 (местное время сервера).
    Если d2 — сегодня или позже, конец периода «сейчас» (режим from): данные те же,
    но покрытие считается по реальному, а не по будущему времени."""
    today = today or date.today()
    start = int(datetime.combine(d1, dtime(0, 0, 0)).timestamp())
    label = f"{d1:%d.%m.%Y} — {d2:%d.%m.%Y}"
    tag = f"{d1:%Y-%m-%d}_{d2:%Y-%m-%d}"
    if d2 >= today:
        return Period(label, ("from", str(start)), tag)
    end = int(datetime.combine(d2, dtime(23, 59, 59)).timestamp())
    return Period(label, ("range", str(start), str(end)), tag)


# =============================================================================
# Вызов weather-reporter / weather-plot
# =============================================================================
class ToolError(Exception):
    pass


@dataclass
class ReportResult:
    text: str
    records: Optional[int]  # None — не удалось определить


@dataclass
class PlotResult:
    files: list          # [(Path, заголовок)]
    no_data: bool = False


PLOT_FILES = [
    ("temperature_ds18b20.png", "Температура на улице (DS18B20)"),
    ("pressure_bmp280.png", "Атмосферное давление (BMP280)"),
    ("humidity_htu21d.png", "Влажность воздуха (HTU21D)"),
    ("temperature_bmp280_htu21d.png", "Температура в помещении (BMP280 + HTU21D)"),
]
MAX_REPORT_BYTES = 256 * 1024
NO_DATA_MARK = "Данные отсутствуют в запрошенном диапазоне"


class Tools:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._sem = asyncio.Semaphore(2)  # 1 ГБ ОЗУ: не запускаем много процессов сразу

    async def _run(self, args: Sequence[str]):
        async with self._sem:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as e:
                raise ToolError(f"не удалось запустить {args[0]}: {e}")
            try:
                out, err = await asyncio.wait_for(proc.communicate(), self.cfg.tool_timeout)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
                raise ToolError(f"{os.path.basename(args[0])}: превышено время ожидания {self.cfg.tool_timeout} с")
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                raise
        return (proc.returncode,
                out.decode("utf-8", "replace"),
                err.decode("utf-8", "replace"))

    async def report(self, period: Period, workdir: Path) -> ReportResult:
        out = workdir / "report.txt"
        args = [self.cfg.reporter]
        if self.cfg.detailed_report:
            args.append("-D")
        args += [*period.args, self.cfg.db, str(out)]
        rc, so, se = await self._run(args)
        if rc != 0:
            raise ToolError(f"weather-reporter завершился с кодом {rc}: {se.strip()[:300]}")
        try:
            with open(out, "rb") as f:
                text = f.read(MAX_REPORT_BYTES).decode("utf-8", "replace").strip()
        except OSError as e:
            raise ToolError(f"отчёт не создан: {e}")
        m = re.search(r"записей:\s*(\d+)", so)
        return ReportResult(text, int(m.group(1)) if m else None)

    async def plots(self, period: Period, workdir: Path) -> PlotResult:
        outdir = workdir / "plots"
        outdir.mkdir(exist_ok=True)
        args = [self.cfg.plotter, "all", *period.args, "-O", str(outdir), self.cfg.db]
        rc, so, se = await self._run(args)
        files = []
        for name, title in PLOT_FILES:
            p = outdir / name
            with contextlib.suppress(OSError):
                if p.is_file() and p.stat().st_size > 0:
                    files.append((p, title))
        if rc == 0 or files:
            return PlotResult(files)
        if rc == 1 and re.search(r"нет данных", se, re.I):
            return PlotResult([], no_data=True)
        raise ToolError(f"weather-plot завершился с кодом {rc}: {se.strip()[:300]}")


# =============================================================================
# Архив и текущая погода
# =============================================================================
@dataclass
class ArchiveDay:
    text: Optional[str]
    plots: list  # [(Path, заголовок)]

    @property
    def empty(self) -> bool:
        return not self.text and not self.plots


def load_archive(cfg: Config, d: date) -> ArchiveDay:
    iso = d.isoformat()  # имя файла строится только из разобранной даты
    text = None
    p = Path(cfg.text_archive) / f"{iso}.txt"
    try:
        if p.is_file():
            with open(p, "rb") as f:
                t = f.read(MAX_REPORT_BYTES).decode("utf-8", "replace").strip()
            if t and NO_DATA_MARK not in t:  # «сутки без данных» = в архиве ничего нет
                text = t
    except OSError as e:
        log.warning("не удалось прочитать %s: %s", p, e)
    plots = []
    base = Path(cfg.plot_archive) / iso
    for name, title in PLOT_FILES:
        f = base / name
        try:
            if f.is_file() and f.stat().st_size > 0:
                plots.append((f, title))
        except OSError:
            pass
    return ArchiveDay(text, plots)


SENSORS = [
    ("DS18B20_temp", "🌡 Температура на улице", "°C"),
    ("BMP280_press", "🧭 Атмосферное давление", "мм рт. ст."),
    ("HTU21D_hum", "💧 Влажность воздуха", "%"),
    ("BMP280_HTU21D_avg_temp", "🏠 Температура в помещении", "°C"),
]


def read_latest(db_path: str) -> dict:
    """Последнее корректное значение каждого датчика: {столбец: (timestamp, значение) | None}.
    База открывается только на чтение."""
    uri = "file:" + quote(db_path) + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        con.execute("PRAGMA query_only = 1")
        result = {}
        for col, _, _ in SENSORS:  # имена столбцов — константы выше
            row = con.execute(
                f'SELECT "Timestamp", "{col}" FROM "Sensors data" '
                f'WHERE "{col}" IS NOT NULL AND typeof("{col}") IN (\'real\', \'integer\') '
                f'AND abs("{col}") < 1e300 ORDER BY "Timestamp" DESC LIMIT 1'
            ).fetchone()
            result[col] = (int(row[0]), float(row[1])) if row else None
        return result
    finally:
        con.close()


def fmt_num(v: float, nd: int = 2) -> str:
    v = round(v, nd)
    if v == 0:
        v = 0.0
    return f"{v:.{nd}f}"


def fmt_dt(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S")


def human_age(sec: float) -> str:
    m = int(sec // 60)
    if m < 1:
        return "менее минуты"
    if m < 60:
        return f"{m} мин"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} ч {m} мин"
    return f"{h // 24} сут {h % 24} ч"


def format_weather(latest: dict, now_ts: float, stale_minutes: int) -> str:
    items = [v for v in latest.values() if v]
    if not items:
        return "В базе пока нет данных."
    newest = max(ts for ts, _ in items)
    lines = ["🌤 Погода сейчас", f"Данные на {fmt_dt(newest)}", ""]
    for col, label, unit in SENSORS:
        item = latest.get(col)
        if not item:
            lines.append(f"{label}: нет данных")
            continue
        ts, val = item
        s = f"{label}: {fmt_num(val)} {unit}"
        if ts != newest:
            s += f" (на {fmt_dt(ts)})"
        lines.append(s)
    age = now_ts - newest
    if age > stale_minutes * 60:
        lines += ["", f"⚠️ Последняя запись получена {human_age(age)} назад — станция могла отключиться."]
    return "\n".join(lines)


def split_text(text: str, limit: int = 4000) -> list:
    text = text.strip() or "—"
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


# =============================================================================
# Прокси
# =============================================================================
BUILTIN_SOURCES = [
    ("socks5", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt"),
    ("socks5", "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt"),
    ("socks5", "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt"),
    ("socks4", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt"),
    ("http", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt"),
    ("http", "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt"),
]
PROXY_RE = re.compile(r"(?:(\w+)://)?(\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})")
# Заведомо неверный токен: Telegram всё равно отвечает своим JSON (ok=false), а значит
# через прокси до Telegram дошли. TLS проверяется, подделать такой ответ прокси не может.
CHECK_URL = "https://api.telegram.org/bot0:proxycheck/getMe"
STATIC_BAN_SECONDS = 60


def make_connector(proxy: Optional[str]):
    if not proxy:
        return aiohttp.TCPConnector()
    if proxy.startswith("socks5://"):
        try:  # имя хоста разрешает сам прокси — защита от подмены DNS
            return ProxyConnector.from_url(proxy, rdns=True)
        except TypeError:
            pass
    return ProxyConnector.from_url(proxy)


class ProxyPool:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.good: dict = {}      # прокси -> задержка проверки
        self.banned: dict = {}    # прокси -> время окончания бана
        self.current: Optional[str] = None
        self.enabled = cfg.free_proxies or bool(cfg.static_proxies)
        self.use_direct = True
        self.direct_fails = 0
        self._lock = asyncio.Lock()
        self._cache_path = Path(cfg.tmp_dir) / "proxy_cache.json"
        self._seed = self._load_cache()
        self._last_probe = time.monotonic()

    # ---- кэш (в /tmp, пишется только после пополнения пула) ----
    def _load_cache(self) -> list:
        try:
            data = json.loads(self._cache_path.read_text())
            return [p for p in data if isinstance(p, str) and PROXY_URL_RE.match(p)]
        except Exception:
            return []

    def _save_cache(self) -> None:
        free = [p for p in self.good if p not in self.cfg.static_proxies]
        try:
            tmp = self._cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(free))
            os.replace(tmp, self._cache_path)
        except OSError:
            pass

    # ---- проверка ----
    async def check(self, proxy: Optional[str]) -> Optional[float]:
        """Задержка в секундах, если через proxy виден настоящий Telegram, иначе None."""
        t0 = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=self.cfg.check_timeout)
            async with aiohttp.ClientSession(connector=make_connector(proxy), timeout=timeout) as s:
                async with s.get(CHECK_URL) as r:
                    data = await r.json(content_type=None)
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        if isinstance(data, dict) and isinstance(data.get("ok"), bool):
            return time.monotonic() - t0
        return None

    # ---- источники ----
    async def fetch_candidates(self) -> list:
        found = set(self._seed)
        self._seed = []
        sources = BUILTIN_SOURCES + list(self.cfg.extra_sources)
        vias = [None] + ([random.choice(list(self.good))] if self.good else [])

        async def one(default_scheme: str, url: str) -> None:
            text = None
            for via in vias:
                try:
                    timeout = aiohttp.ClientTimeout(total=20)
                    async with aiohttp.ClientSession(connector=make_connector(via), timeout=timeout) as s:
                        async with s.get(url) as r:
                            if r.status != 200:
                                continue
                            text = await r.text()
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue
            if text is None:
                log.debug("источник списка прокси недоступен: %s", url)
                return
            for m in PROXY_RE.finditer(text):
                scheme = (m.group(1) or default_scheme).lower()
                if scheme == "https":
                    scheme = "http"
                if scheme in ("socks5", "socks4", "http"):
                    found.add(f"{scheme}://{m.group(2)}:{m.group(3)}")

        await asyncio.gather(*(one(sc, u) for sc, u in sources))
        return list(found)

    async def refill(self, min_needed: int) -> None:
        async with self._lock:
            if len(self.good) >= min_needed:
                return
            now = time.time()
            self.banned = {p: t for p, t in self.banned.items() if t > now}
            static = [p for p in self.cfg.static_proxies if p not in self.banned and p not in self.good]
            free = []
            if self.cfg.free_proxies:
                free = [p for p in await self.fetch_candidates()
                        if p not in self.banned and p not in self.good and p not in static]
                random.shuffle(free)
                free = free[: self.cfg.max_candidates]
            cands = static + free
            if not cands:
                return
            log.info("проверяю кандидатов в прокси: %d", len(cands))
            sem = asyncio.Semaphore(self.cfg.check_concurrency)
            target = self.cfg.pool_target

            async def worker(p: str) -> None:
                if len(self.good) >= target and p not in static:
                    return
                async with sem:
                    if len(self.good) >= target and p not in static:
                        return
                    lat = await self.check(p)
                if lat is not None and (len(self.good) < target or p in static):
                    self.good[p] = lat

            await asyncio.gather(*(worker(p) for p in cands))
            log.info("рабочих прокси в пуле: %d", len(self.good))
            self._save_cache()

    # ---- интерфейс для клиента ----
    def _pick(self) -> str:
        mine = [p for p in self.good if p in self.cfg.static_proxies]
        pool = mine or list(self.good)
        return min(pool, key=lambda p: self.good[p])

    async def get(self) -> Optional[str]:
        """None — идти напрямую, иначе URL прокси."""
        HEALTH.touch()
        if self.use_direct:
            return None
        if self.current and self.current in self.good:
            return self.current
        self.current = None
        while not self.good and not self.use_direct:
            HEALTH.touch()  # идёт поиск прокси — это работа, а не зависание
            await self.refill(1)
            if not self.good and not self.use_direct:
                log.warning("рабочих прокси не нашлось, повтор через 30 с")
                await asyncio.sleep(30)
        if self.use_direct:
            return None
        self.current = self._pick()
        log.info("использую прокси (в пуле: %d)", len(self.good))
        return self.current

    def report_ok(self, proxy: Optional[str]) -> None:
        if proxy is None:
            self.direct_fails = 0

    def report_fail(self, proxy: Optional[str], reason: str = "") -> None:
        if proxy is None:
            if not self.enabled:
                return
            self.direct_fails += 1
            if self.use_direct:
                log.info("прямое подключение к Telegram не удалось: %s", reason or "сбой")
            if self.direct_fails >= 2 and self.use_direct:
                self.use_direct = False
                self._last_probe = time.monotonic()
                log.warning("прямой доступ к Telegram не работает, перехожу на прокси")
            return
        was_good = self.good.pop(proxy, None) is not None
        ttl = STATIC_BAN_SECONDS if proxy in self.cfg.static_proxies else self.cfg.ban_seconds
        self.banned[proxy] = time.time() + ttl
        if self.current == proxy:
            self.current = None
        if was_good:
            log.info("прокси исключён (%s), в пуле осталось %d", reason or "сбой", len(self.good))

    async def maintain(self) -> None:
        """Фон: пополняет пул и проверяет, не вернулся ли прямой доступ."""
        while True:
            await asyncio.sleep(30)
            try:
                if self.use_direct:
                    continue
                interval = 60 if not self.good else self.cfg.direct_probe_interval
                if time.monotonic() - self._last_probe >= interval:
                    self._last_probe = time.monotonic()
                    if await self.check(None) is not None:
                        log.info("прямой доступ к Telegram снова работает")
                        self.use_direct = True
                        self.direct_fails = 0
                        self.current = None
                        continue
                await self.refill(self.cfg.pool_min)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ошибка фонового обслуживания прокси")

    def status(self) -> str:
        if self.use_direct:
            return "напрямую"
        return f"через прокси (в пуле: {len(self.good)})"


# =============================================================================
# Клиент Telegram Bot API
# =============================================================================
class TelegramError(Exception):
    def __init__(self, method: str, code: int, description: str):
        super().__init__(f"{method}: [{code}] {description}")
        self.code = code


class NetworkError(Exception):
    pass


@dataclass
class Doc:
    path: Path
    filename: str
    caption: str


class Telegram:
    # Через прокси ожидание обновлений короткое: бесплатные прокси обычно обрывают простаивающие
    # соединения через 10–15 с, и длинный опрос (15 с) у них не доживает до ответа Telegram.
    POLL_TIMEOUT_DIRECT = 15
    POLL_TIMEOUT_PROXY = 4

    def __init__(self, token: str, pool: ProxyPool):
        self.token = token
        self.pool = pool
        self._base = f"https://api.telegram.org/bot{token}"

    def _redact(self, s) -> str:
        return str(s).replace(self.token, "***")

    async def call(self, method: str, payload: Optional[dict] = None, *,
                   files: Optional[list] = None, timeout: int = 30, attempts: int = 6):
        """files: [(поле, имя_файла, байты)]. Каждая попытка идёт через актуальный маршрут
        (напрямую или прокси); при сбое маршрут меняется."""
        for attempt in range(attempts):
            proxy = await self.pool.get()
            try:
                if files:
                    body = aiohttp.FormData()
                    for k, v in (payload or {}).items():
                        body.add_field(k, v if isinstance(v, str) else
                                       json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
                    for field_name, filename, data in files:
                        body.add_field(field_name, data, filename=filename,
                                       content_type="application/octet-stream")
                    kwargs = {"data": body}
                else:
                    kwargs = {"json": payload or {}}
                client_timeout = aiohttp.ClientTimeout(total=timeout)
                async with aiohttp.ClientSession(connector=make_connector(proxy), timeout=client_timeout) as s:
                    async with s.post(f"{self._base}/{method}", **kwargs) as r:
                        data = await r.json(content_type=None)
                if not isinstance(data, dict) or "ok" not in data:
                    raise ValueError("ответ не похож на ответ Telegram")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                reason = str(e) if isinstance(e, ValueError) else type(e).__name__
                log.debug("%s: сбой запроса (%s): %s", method, type(e).__name__, self._redact(e))
                self.pool.report_fail(proxy, f"{method}: {reason}")
                continue
            self.pool.report_ok(proxy)
            if data.get("ok"):
                return data.get("result")
            code = int(data.get("error_code") or 0)
            if code == 429:
                wait = int((data.get("parameters") or {}).get("retry_after", 1))
                await asyncio.sleep(min(max(wait, 1), 60))
                continue
            if code >= 500:
                await asyncio.sleep(1)
                continue
            raise TelegramError(method, code, str(data.get("description", "")))
        raise NetworkError(f"{method}: нет связи с Telegram после {attempts} попыток")

    async def get_updates(self, offset: Optional[int]) -> list:
        poll = self.POLL_TIMEOUT_DIRECT if self.pool.use_direct else self.POLL_TIMEOUT_PROXY
        payload = {"timeout": poll, "allowed_updates": ["message"]}
        if offset is not None:
            payload["offset"] = offset
        return await self.call("getUpdates", payload, timeout=poll + 15) or []

    async def send_message(self, chat_id: int, text: str, keyboard: Optional[dict] = None) -> None:
        parts = split_text(text)
        for i, part in enumerate(parts):
            payload = {"chat_id": chat_id, "text": part}
            if keyboard and i == len(parts) - 1:
                payload["reply_markup"] = keyboard
            await self.call("sendMessage", payload)

    async def send_report(self, chat_id: int, text: str, keyboard: Optional[dict] = None,
                          header: Optional[str] = None) -> None:
        """Текст отчёта weather-reporter моноширинным шрифтом (блок <pre>), чтобы столбцы и
        отступы в отчёте не «плыли». header — обычный текст над отчётом."""
        parts = split_text(text, 3500)
        for i, part in enumerate(parts):
            body = f"<pre>{html_escape(part, quote=False)}</pre>"
            if i == 0 and header:
                body = f"{html_escape(header, quote=False)}\n\n{body}"
            payload = {"chat_id": chat_id, "text": body, "parse_mode": "HTML"}
            if keyboard and i == len(parts) - 1:
                payload["reply_markup"] = keyboard
            await self.call("sendMessage", payload)

    async def send_documents(self, chat_id: int, docs: Sequence[Doc]) -> None:
        """PNG уходят как документы (без сжатия). Несколько файлов — одним альбомом."""
        files, media = [], []
        for i, d in enumerate(docs):
            files.append((f"f{i}", d.filename, d.path.read_bytes()))
            media.append({"type": "document", "media": f"attach://f{i}", "caption": d.caption[:1000]})
        if len(files) == 1:
            await self.call("sendDocument",
                            {"chat_id": chat_id, "caption": docs[0].caption[:1000]},
                            files=[("document", files[0][1], files[0][2])], timeout=90, attempts=4)
        elif files:
            await self.call("sendMediaGroup", {"chat_id": chat_id, "media": media},
                            files=files, timeout=120, attempts=4)

    async def send_action(self, chat_id: int, action: str = "upload_document") -> None:
        with contextlib.suppress(Exception):
            await self.call("sendChatAction", {"chat_id": chat_id, "action": action}, attempts=1, timeout=10)


# =============================================================================
# Меню и логика бота
# =============================================================================
BTN_NOW = "Погода сейчас"
BTN_STATS = "Статистика"
BTN_ARCHIVE = "Архив"
BTN_YESTERDAY = "Вчера"
BTN_DAY_BEFORE = "Позавчера"
BTN_ENTER_DATE = "Ввести дату"
BTN_ENTER_PERIOD = "Ввести период"
BTN_PLOTS = "Графики"
BTN_MAIN = "Главное меню"
BTN_CANCEL = "Отмена"


def _kb(rows, placeholder: Optional[str] = None) -> dict:
    kb = {"keyboard": [[{"text": t} for t in row] for row in rows],
          "resize_keyboard": True, "is_persistent": True}
    if placeholder:
        kb["input_field_placeholder"] = placeholder
    return kb


KEYBOARDS = {
    "main": _kb([[BTN_NOW], [BTN_STATS, BTN_ARCHIVE]]),
    "archive": _kb([[BTN_YESTERDAY, BTN_DAY_BEFORE], [BTN_ENTER_DATE], [BTN_MAIN]]),
    "stats": _kb([["Последний 1 час", "Последние 24 часа"],
                  ["С начала текущих суток", "С начала рабочего дня"],
                  ["Последняя неделя", "Последний месяц"],
                  [BTN_ENTER_PERIOD], [BTN_MAIN]]),
    "result": _kb([[BTN_PLOTS, BTN_MAIN]]),
    "prompt": _kb([[BTN_CANCEL]], placeholder="ДД.ММ.ГГГГ"),
}

WELCOME = (
    "👋 Здравствуйте, {name}!\n\n"
    "Это бот домашней метеостанции. Он умеет:\n"
    "• показывать погоду прямо сейчас;\n"
    "• считать статистику за выбранный период и присылать графики;\n"
    "• доставать из архива данные за любой день.\n\n"
    "Выберите действие в меню внизу экрана."
)
HELP = (
    "ℹ️ Как пользоваться\n\n"
    "«Погода сейчас» — последние данные датчиков с временем замера.\n"
    "«Статистика» — среднее, минимум и максимум за период, затем можно получить графики.\n"
    "«Архив» — отчёт и графики за прошедшие сутки (вчера, позавчера или любая дата).\n\n"
    "Даты вводятся в формате ДД.ММ.ГГГГ, например 15.11.2026. "
    "Вернуться в главное меню: /start или кнопка «Главное меню»."
)
DATE_HINT = "Не удалось разобрать дату. Введите её в формате ДД.ММ.ГГГГ, например 15.11.2026."


@dataclass
class Session:
    menu: str = "main"
    awaiting: Optional[str] = None       # archive_date | period_from | period_to
    pending_from: Optional[date] = None
    period: Optional[Period] = None


class Bot:
    def __init__(self, cfg: Config, tg, tools: Tools, whitelist: Whitelist):
        self.cfg, self.tg, self.tools, self.wl = cfg, tg, tools, whitelist
        self.sessions: dict = {}
        self._locks: dict = {}
        self._tasks: set = set()
        self._seen_denied: set = set()
        self._buttons: dict[str, Callable[[int, Session], Awaitable[None]]] = {
            BTN_MAIN: self._a_main,
            BTN_NOW: self._a_now,
            BTN_STATS: self._a_stats_menu,
            BTN_ARCHIVE: self._a_archive_menu,
            BTN_YESTERDAY: lambda c, s: self._archive(c, s, self.today() - timedelta(days=1)),
            BTN_DAY_BEFORE: lambda c, s: self._archive(c, s, self.today() - timedelta(days=2)),
            BTN_ENTER_DATE: self._a_ask_archive_date,
            BTN_ENTER_PERIOD: self._a_ask_period_from,
            BTN_PLOTS: self._a_plots,
            BTN_CANCEL: self._a_cancel,
        }
        for label, period in PRESET_PERIODS.items():
            self._buttons[label] = (lambda p: (lambda c, s: self._stats(c, s, p)))(period)

    # ---- вспомогательное ----
    @staticmethod
    def today() -> date:
        return date.today()

    def session(self, chat_id: int) -> Session:
        return self.sessions.setdefault(chat_id, Session())

    @contextlib.contextmanager
    def workdir(self, chat_id: int):
        os.makedirs(self.cfg.tmp_dir, mode=0o700, exist_ok=True)
        d = tempfile.mkdtemp(prefix=f"{chat_id}-", dir=self.cfg.tmp_dir)
        try:
            yield Path(d)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    async def _say(self, chat_id: int, text: str, menu: Optional[str] = None, s: Optional[Session] = None):
        if menu and s:
            s.menu = menu
        kb = KEYBOARDS[menu] if menu else None
        await self.tg.send_message(chat_id, text, kb)

    async def _say_report(self, chat_id: int, text: str, menu: str, s: Session,
                          header: Optional[str] = None):
        """Отчёт weather-reporter (моноширинный шрифт) + переключение меню."""
        s.menu = menu
        await self.tg.send_report(chat_id, text, KEYBOARDS[menu], header)

    # ---- приём обновлений ----
    def dispatch(self, update: dict) -> None:
        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat") or {}
        user = msg.get("from") or {}
        uid = user.get("id")
        if chat.get("type") != "private" or not self.wl.allows(uid):
            if uid not in self._seen_denied:  # чтобы владелец мог увидеть ID и добавить в список
                self._seen_denied.add(uid)
                log.info("игнорирую сообщение от пользователя вне белого списка: id=%s username=%s",
                         uid, user.get("username"))
            return
        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        max_age = self.cfg.max_update_age
        if max_age and time.time() - msg.get("date", time.time()) > max_age:
            log.info("пропускаю устаревшее сообщение от id=%s (старше %d с)", uid, max_age)
            return
        task = asyncio.create_task(self._handle(chat["id"], user, text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle(self, chat_id: int, user: dict, text: str) -> None:
        lock = self._locks.setdefault(chat_id, asyncio.Lock())
        async with lock:  # сообщения одного чата обрабатываются строго по порядку
            try:
                await self._route(chat_id, user, text.strip())
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ошибка обработки сообщения")
                with contextlib.suppress(Exception):
                    s = self.session(chat_id)
                    await self._say(chat_id, "⚠️ Что-то пошло не так. Попробуйте ещё раз немного позже.",
                                    "main", s)

    async def _route(self, chat_id: int, user: dict, text: str) -> None:
        s = self.session(chat_id)
        if text.startswith("/"):
            cmd = text.split()[0].split("@")[0].lower()
            s.awaiting = s.pending_from = None
            if cmd == "/help":
                await self._say(chat_id, HELP, s.menu if s.menu in KEYBOARDS else "main", s)
            elif cmd == "/start":
                name = user.get("first_name") or "друг"
                await self._say(chat_id, WELCOME.format(name=name), "main", s)
            else:
                await self._say(chat_id, "Главное меню", "main", s)
            return
        action = self._buttons.get(text)
        if action:
            if text != BTN_CANCEL:
                s.awaiting = s.pending_from = None
            await action(chat_id, s)
        elif s.awaiting:
            await self._on_input(chat_id, s, text)
        else:
            await self._say(chat_id, "Пожалуйста, воспользуйтесь кнопками меню внизу экрана.",
                            s.menu if s.menu in KEYBOARDS else "main", s)

    # ---- действия кнопок ----
    async def _a_main(self, chat_id, s):
        await self._say(chat_id, "Главное меню", "main", s)

    async def _a_cancel(self, chat_id, s):
        was_stats = s.awaiting in ("period_from", "period_to")
        s.awaiting = s.pending_from = None
        if was_stats:
            await self._say(chat_id, "Выберите период для статистики:", "stats", s)
        else:
            await self._say(chat_id, "Выберите день из архива:", "archive", s)

    async def _a_stats_menu(self, chat_id, s):
        await self._say(chat_id, "Выберите период для статистики:", "stats", s)

    async def _a_archive_menu(self, chat_id, s):
        await self._say(chat_id, "Выберите день из архива:", "archive", s)

    async def _a_ask_archive_date(self, chat_id, s):
        s.awaiting = "archive_date"
        await self._say(chat_id, "Введите дату в формате ДД.ММ.ГГГГ (например, 15.11.2026):", "prompt", s)

    async def _a_ask_period_from(self, chat_id, s):
        s.awaiting, s.pending_from = "period_from", None
        await self._say(chat_id, "Введите дату начала периода в формате ДД.ММ.ГГГГ (например, 01.11.2026):",
                        "prompt", s)

    async def _a_now(self, chat_id, s):
        try:
            latest = await asyncio.to_thread(read_latest, self.cfg.db)
        except (sqlite3.Error, OSError) as e:
            log.error("не удалось прочитать базу данных: %s", e)
            await self._say(chat_id, "⚠️ База данных сейчас недоступна. Попробуйте позже.", "main", s)
            return
        await self._say(chat_id, format_weather(latest, time.time(), self.cfg.stale_minutes), "main", s)

    # ---- ввод даты/периода ----
    async def _on_input(self, chat_id: int, s: Session, text: str) -> None:
        d = parse_date(text)
        if d is None:
            await self._say(chat_id, DATE_HINT, "prompt", s)
            return
        mode = s.awaiting
        if mode == "archive_date":
            s.awaiting = None
            await self._archive(chat_id, s, d)
        elif mode == "period_from":
            if d > self.today():
                await self._say(chat_id, "Дата начала не может быть в будущем. Введите другую дату:", "prompt", s)
                return
            s.pending_from, s.awaiting = d, "period_to"
            await self._say(chat_id,
                            f"Начало периода: {d:%d.%m.%Y}.\nТеперь введите дату окончания (ДД.ММ.ГГГГ):",
                            "prompt", s)
        elif mode == "period_to":
            if d < s.pending_from:
                await self._say(chat_id, "Дата окончания раньше даты начала. Введите дату окончания ещё раз:",
                                "prompt", s)
                return
            start, s.awaiting, s.pending_from = s.pending_from, None, None
            await self._stats(chat_id, s, custom_period(start, d, self.today()))

    # ---- статистика ----
    async def _stats(self, chat_id: int, s: Session, period: Period) -> None:
        s.period = None
        try:
            with self.workdir(chat_id) as wd:
                res = await self.tools.report(period, wd)
        except ToolError as e:
            log.error("статистика: %s", e)
            await self._say(chat_id, "⚠️ Не удалось получить статистику. Попробуйте позже.", "stats", s)
            return
        text = res.text or "Отчёт пуст."
        if res.records == 0:
            await self._say_report(chat_id, text, "stats", s)  # графиков не будет — другой период
            return
        s.period = period
        await self._say_report(chat_id, text, "result", s)

    async def _a_plots(self, chat_id: int, s: Session) -> None:
        period = s.period
        if period is None:
            await self._say(chat_id, "Сначала выберите период в разделе «Статистика».", "stats", s)
            return
        await self.tg.send_action(chat_id)
        try:
            with self.workdir(chat_id) as wd:
                res = await self.tools.plots(period, wd)
                if res.files:
                    tag = period.tag or datetime.now().strftime("%Y-%m-%d_%H%M")
                    docs = [Doc(p, f"{tag}_{p.name}", f"{title}\n{period.label}") for p, title in res.files]
                    # Пользователь получает то, что хотел, — сразу возвращаем главное меню.
                    # Альбом не может нести клавиатуру, поэтому меню переключается коротким сообщением
                    # перед ним, а графики приходят последним сообщением в чате.
                    await self._say(chat_id, "📈 Отправляю графики…", "main", s)
                    await self.tg.send_documents(chat_id, docs)
                    return
        except ToolError as e:
            log.error("графики: %s", e)
            await self._say(chat_id, "⚠️ Не удалось построить графики. Попробуйте позже.", "result", s)
            return
        await self._say(chat_id, "Нет данных для построения графиков за выбранный период.", "result", s)

    # ---- архив ----
    async def _archive(self, chat_id: int, s: Session, d: date) -> None:
        s.menu = "archive"
        s.awaiting = s.pending_from = None
        day = await asyncio.to_thread(load_archive, self.cfg, d)
        if day.empty:
            msg = "В архиве нет данных за указанный день"
            if d >= self.today():
                msg += ("\n\nАрхив за текущие сутки формируется в конце дня. "
                        "Текущие данные смотрите в разделе «Статистика».")
            await self._say(chat_id, msg, "archive", s)
            return
        header = f"📁 Архив за {d:%d.%m.%Y}"
        # День получен — возвращаем главное меню (если ничего не нашлось, остаёмся в архиве, см. выше)
        if day.text:
            await self._say_report(chat_id, day.text, "main", s, header=header)
        else:
            await self._say(chat_id, header, "main", s)
        if day.plots:
            await self.tg.send_action(chat_id)
            docs = [Doc(p, f"{d.isoformat()}_{p.name}", f"{title}\n{d:%d.%m.%Y}") for p, title in day.plots]
            await self.tg.send_documents(chat_id, docs)


# =============================================================================
# Запуск
# =============================================================================
class RedactingFormatter(logging.Formatter):
    def __init__(self, fmt, token):
        super().__init__(fmt)
        self._token = token

    def format(self, record):
        return super().format(record).replace(self._token, "***")


def setup_logging(cfg: Config) -> None:
    handler = logging.StreamHandler(sys.stderr)
    fmt = "%(asctime)s %(levelname)s %(message)s" if sys.stderr.isatty() else "%(levelname)s %(message)s"
    handler.setFormatter(RedactingFormatter(fmt, cfg.token))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(cfg.log_level)


def prepare_tmp_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise FatalError(f"{path} должен быть обычным каталогом, принадлежащим пользователю бота")
    os.chmod(path, 0o700)
    for entry in os.scandir(path):  # остатки прошлого запуска; кэш прокси оставляем
        if entry.name == "proxy_cache.json":
            continue
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.unlink(entry.path)


class ConnectionState:
    """Пишет в журнал только смену состояния связи с Telegram (без спама на каждый запрос)."""

    def __init__(self, pool: ProxyPool):
        self.pool = pool
        self.connected: Optional[bool] = None  # None — ещё не было ни успеха, ни неудачи
        self.ever_connected = False

    def ok(self) -> bool:
        """Вызывать после успешного ответа Telegram. True, если это первое подключение."""
        was, self.connected = self.connected, True
        if was is True:
            return False
        if self.ever_connected:
            log.info("связь с Telegram восстановлена: %s", self.pool.status())
            return False
        self.ever_connected = True
        log.info("подключение к Telegram установлено: %s", self.pool.status())
        return True

    def lost(self) -> None:
        was, self.connected = self.connected, False
        if was is True:
            log.warning("связь с Telegram потеряна, повторяю попытки")
        elif was is None:
            log.warning("пока не удалось подключиться к Telegram, повторяю попытки")


async def run(cfg: Config) -> None:
    prepare_tmp_dir(cfg.tmp_dir)
    pool = ProxyPool(cfg)
    tg = Telegram(cfg.token, pool)
    bot = Bot(cfg, tg, Tools(cfg), Whitelist(cfg.whitelist))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    conn = ConnectionState(pool)

    async def poll() -> None:
        offset = None
        while True:
            HEALTH.touch()
            try:
                updates = await tg.get_updates(offset)
                HEALTH.touch()
                if conn.ok():  # первое успешное обращение: узнаём имя бота
                    with contextlib.suppress(Exception):
                        me = await tg.call("getMe", attempts=2, timeout=15)
                        log.info("бот: @%s", me.get("username"))
            except NetworkError as e:
                conn.lost()
                log.debug("%s", e)
                await asyncio.sleep(3)
                continue
            except TelegramError as e:
                if e.code in (401, 404):
                    raise FatalError(f"Telegram отклонил токен бота ({e})")
                log.error("%s", e)
                await asyncio.sleep(10 if e.code == 409 else 5)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                bot.dispatch(u)

    HEALTH.touch()
    maintenance = asyncio.create_task(pool.maintain())
    poller = asyncio.create_task(poll())
    waiter = asyncio.create_task(stop.wait())
    watchdog = asyncio.create_task(watchdog_task())
    log.info("weather-bot %s запущен, польз. в белом списке: %d", VERSION, bot.wl.count())
    sd_notify("READY=1")
    try:
        done, _ = await asyncio.wait({poller, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if poller in done:
            poller.result()  # пробросит FatalError
    finally:
        sd_notify("STOPPING=1")
        for t in (poller, waiter, maintenance, watchdog, *bot._tasks):
            t.cancel()
        await asyncio.gather(poller, waiter, maintenance, watchdog, *bot._tasks, return_exceptions=True)
        log.info("weather-bot остановлен")


def check_config(cfg: Config) -> int:
    problems = 0

    def line(ok: bool, text: str, warn: bool = False):
        nonlocal problems
        mark = "OK  " if ok else ("WARN" if warn else "FAIL")
        if not ok and not warn:
            problems += 1
        print(f"[{mark}] {text}")

    for label, p in (("weather-reporter", cfg.reporter), ("weather-plot", cfg.plotter)):
        line(os.access(p, os.X_OK), f"{label}: {p}")
    line(os.path.isfile(cfg.db), f"база данных: {cfg.db}")
    line(os.path.isdir(cfg.text_archive), f"текстовый архив: {cfg.text_archive}", warn=True)
    line(os.path.isdir(cfg.plot_archive), f"архив графиков: {cfg.plot_archive}", warn=True)
    n = Whitelist(cfg.whitelist).count()
    line(n > 0, f"белый список ({cfg.whitelist}): пользователей {n}")
    line(aiohttp is not None, "python3-aiohttp и python3-aiohttp-socks установлены")
    print(f"[INFO] временные файлы: {cfg.tmp_dir}; прокси: "
          f"бесплатные {'вкл' if cfg.free_proxies else 'выкл'}, собственные: {len(cfg.static_proxies)}")
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="weather-bot", description="Telegram-бот метеостанции")
    ap.add_argument("-c", "--config", default=DEFAULT_CONFIG, help=f"файл настроек (по умолчанию {DEFAULT_CONFIG})")
    ap.add_argument("--check-config", action="store_true", help="проверить настройки и пути, затем выйти")
    ap.add_argument("--version", action="version", version=f"weather-bot {VERSION}")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 2
    setup_logging(cfg)
    if args.check_config:
        return check_config(cfg)
    if aiohttp is None:
        print("Ошибка: не установлены python3-aiohttp и python3-aiohttp-socks (sudo make deps)", file=sys.stderr)
        return 1
    try:
        asyncio.run(run(cfg))
    except FatalError as e:
        log.critical("%s", e)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
