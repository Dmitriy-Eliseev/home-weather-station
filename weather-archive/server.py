#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Program:   weather-archive
# File:      server.py
# Created:   2026-11-07
#
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT
"""Архив погодной станции: лёгкий веб-сервер на стандартной библиотеке Python.

Настройки (переменные окружения, значения по умолчанию подходят для задачи):
  WS_PORT        порт (201)
  WS_HOST        адрес привязки (0.0.0.0)
  WS_TEXT_DIR    каталог с txt-файлами (/weather_station_archive)
  WS_PLOT_DIR    каталог с графиками (/weather_station_plot_archive)
"""

import datetime
import http.client
import json
import os
import re
import socket
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HOST = os.environ.get("WS_HOST", "0.0.0.0")
PORT = int(os.environ.get("WS_PORT", "201"))
TEXT_DIR = os.environ.get("WS_TEXT_DIR", "/weather_station_archive")
PLOT_DIR = os.environ.get("WS_PLOT_DIR", "/weather_station_plot_archive")

# Графики: имя файла -> подпись
PLOTS = [
    ("temperature_ds18b20.png", "Температура (DS18B20)"),
    ("pressure_bmp280.png", "Давление (BMP280)"),
    ("humidity_htu21d.png", "Влажность (HTU21D)"),
    ("temperature_bmp280_htu21d.png", "Температура (BMP280 и HTU21D)"),
]
PLOT_NAMES = {name for name, _ in PLOTS}
MAX_TEXT_BYTES = 1024 * 1024

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PLOT_URL_RE = re.compile(r"^/plots/(\d{4}-\d{2}-\d{2})/([a-z0-9_]+\.png)$")


# Иконка вкладки (SVG): погода (солнце и облако) над архивной коробкой.
# Встроена в код, отдельный файл не нужен.
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#2b6cb0"/>'
    '<g stroke="#ffd34d" stroke-width="3.5" stroke-linecap="round">'
    '<path d="M44 5v3M55 10l-2 2M58 20h-3M33 10l2 2"/></g>'
    '<circle cx="44" cy="19" r="8" fill="#ffd34d"/>'
    '<circle cx="21" cy="25" r="5.5" fill="#fff"/>'
    '<circle cx="30" cy="21" r="8" fill="#fff"/>'
    '<rect x="14" y="25" width="28" height="8" rx="4" fill="#fff"/>'
    '<rect x="9" y="38" width="46" height="9" rx="2.5" fill="#fff"/>'
    '<rect x="13" y="47" width="38" height="12" rx="2.5" fill="#cfe3f7"/>'
    '<rect x="25" y="51" width="14" height="4" rx="2" fill="#2b6cb0"/>'
    '</svg>'
).encode("utf-8")


def valid_date(s):
    """Строгая проверка YYYY-MM-DD (защита от подстановки путей)."""
    if not s or not DATE_RE.match(s):
        return False
    try:
        datetime.date.fromisoformat(s)
    except ValueError:
        return False
    return True


def read_text(date):
    """Возвращает текст за день или None, если файла нет/он пуст."""
    path = os.path.join(TEXT_DIR, date + ".txt")
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_TEXT_BYTES)
    except OSError:
        return None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return text if text.strip() else None


def find_plots(date):
    result = []
    for name, title in PLOTS:
        if os.path.isfile(os.path.join(PLOT_DIR, date, name)):
            result.append({"title": title, "url": "/plots/%s/%s" % (date, name)})
    return result


PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Архив погоды</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         background: #f2f5f9; color: #1d2733; }
  main { max-width: 1100px; margin: 0 auto; padding: 24px 16px 48px; }
  h1 { margin: 0 0 6px; font-size: 28px; }
  .hint { margin: 0 0 18px; color: #5b6b7c; }
  .buttons { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  button, input[type=date] { font: inherit; padding: 10px 18px; border-radius: 8px;
         border: 1px solid #b8c4d1; background: #fff; color: inherit; }
  button { cursor: pointer; }
  button:hover { background: #e6eef7; }
  button.active { background: #2b6cb0; border-color: #2b6cb0; color: #fff; }
  #date-input { display: none; }
  #result { margin-top: 24px; }
  h2 { font-size: 20px; margin: 0 0 12px; }
  pre { background: #fff; border: 1px solid #d5dde6; border-radius: 8px; padding: 14px;
        overflow-x: auto; white-space: pre-wrap; word-break: break-word;
        font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 14px; }
  .msg { background: #fff3cd; border: 1px solid #f0dc8c; border-radius: 8px; padding: 12px 14px;
         margin: 12px 0; }
  .msg.error { background: #fde2e2; border-color: #f0a8a8; }
  .plots { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 14px; }
  @media (max-width: 520px) { .plots { grid-template-columns: 1fr; } }
  figure { margin: 0; background: #fff; border: 1px solid #d5dde6; border-radius: 8px; padding: 8px; }
  figcaption { font-size: 14px; color: #5b6b7c; margin-bottom: 6px; }
  figure img { width: 100%; height: auto; display: block; cursor: zoom-in; }
  #lightbox { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.92);
              z-index: 10; align-items: center; justify-content: center; cursor: zoom-out; }
  #lightbox.open { display: flex; }
  #lightbox img { max-width: 100vw; max-height: 100vh; object-fit: contain; background: #fff; }
</style>
</head>
<body>
<main>
  <h1>Архив погоды</h1>
  <p class="hint">Выберите дату для получения архивных данных</p>

  <div class="buttons">
    <button type="button" id="btn-yesterday">Вчера</button>
    <button type="button" id="btn-before">Позавчера</button>
    <button type="button" id="btn-custom">Ввести дату</button>
    <input type="date" id="date-input" lang="ru" min="2000-01-01" aria-label="Дата">
  </div>

  <div id="result"></div>
</main>

<div id="lightbox"><img alt=""></div>

<script>
(function () {
  var result = document.getElementById("result");
  var input = document.getElementById("date-input");
  var buttons = {
    yesterday: document.getElementById("btn-yesterday"),
    before: document.getElementById("btn-before"),
    custom: document.getElementById("btn-custom")
  };
  var lightbox = document.getElementById("lightbox");
  var lightboxImg = lightbox.querySelector("img");
  var requestId = 0;

  function pad(n) { return (n < 10 ? "0" : "") + n; }
  function iso(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function ru(isoDate) { var p = isoDate.split("-"); return p[2] + "." + p[1] + "." + p[0]; }
  function daysAgo(n) { var d = new Date(); d.setDate(d.getDate() - n); return d; }

  input.max = iso(new Date());

  function setActive(name) {
    for (var k in buttons) buttons[k].classList.toggle("active", k === name);
  }

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function showMessage(text, isError) {
    result.textContent = "";
    result.appendChild(el("div", "msg" + (isError ? " error" : ""), text));
  }

  function render(date, data) {
    result.textContent = "";
    if (!data.text && data.plots.length === 0) {
      showMessage("В архиве нет данных за указанный день");
      return;
    }
    result.appendChild(el("h2", null, "Данные за " + ru(date)));

    if (data.text) {
      result.appendChild(el("pre", null, data.text));
    } else {
      result.appendChild(el("div", "msg", "В архиве нет текстовой статистики за указанный день"));
    }

    if (data.plots.length) {
      var grid = el("div", "plots");
      data.plots.forEach(function (p) {
        var fig = el("figure");
        fig.appendChild(el("figcaption", null, p.title));
        var img = el("img");
        img.src = p.url;
        img.alt = p.title;
        img.loading = "lazy";
        img.addEventListener("click", function () {
          lightboxImg.src = p.url;
          lightboxImg.alt = p.title;
          lightbox.classList.add("open");
        });
        fig.appendChild(img);
        grid.appendChild(fig);
      });
      result.appendChild(grid);
    } else {
      result.appendChild(el("div", "msg", "В архиве нет графиков за указанный день"));
    }
  }

  function load(date) {
    var id = ++requestId;
    showMessage("Загрузка…");
    fetch("/api/data?date=" + encodeURIComponent(date), { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) { if (id === requestId) render(date, data); })
      .catch(function () {
        if (id === requestId) showMessage("Не удалось получить данные с сервера", true);
      });
  }

  buttons.yesterday.addEventListener("click", function () {
    setActive("yesterday"); input.style.display = "none"; load(iso(daysAgo(1)));
  });
  buttons.before.addEventListener("click", function () {
    setActive("before"); input.style.display = "none"; load(iso(daysAgo(2)));
  });
  buttons.custom.addEventListener("click", function () {
    setActive("custom");
    input.style.display = "inline-block";
    input.focus();
    if (input.showPicker) { try { input.showPicker(); } catch (e) {} }
  });
  input.addEventListener("change", function () {
    if (input.value) load(input.value);
  });

  function closeLightbox() { lightbox.classList.remove("open"); lightboxImg.removeAttribute("src"); }
  lightbox.addEventListener("click", closeLightbox);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeLightbox(); });
})();
</script>
</body>
</html>
"""
PAGE_BYTES = PAGE.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "WeatherArchive/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 15  # секунд на чтение запроса: «залипшие» соединения не копятся

    def log_message(self, fmt, *args):
        pass  # не пишем access-лог (экономия ресурсов); ошибки идут в stderr

    def _send(self, status, body, ctype, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj):
        self._send(HTTPStatus.OK, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def _not_found(self):
        self._send(HTTPStatus.NOT_FOUND, b"Not found", "text/plain; charset=utf-8")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            url = urlsplit(self.path)
            path = url.path

            if path == "/":
                self._send(HTTPStatus.OK, PAGE_BYTES, "text/html; charset=utf-8",
                           {"Cache-Control": "no-cache"})
            elif path in ("/favicon.svg", "/favicon.ico"):
                self._send(HTTPStatus.OK, FAVICON_SVG, "image/svg+xml",
                           {"Cache-Control": "public, max-age=86400"})
            elif path == "/health":
                self._send(HTTPStatus.OK, b"ok", "text/plain; charset=utf-8")
            elif path == "/api/data":
                date = (parse_qs(url.query).get("date") or [""])[0]
                if not valid_date(date):
                    self._send(HTTPStatus.BAD_REQUEST, b"Bad date", "text/plain; charset=utf-8")
                    return
                self._json({"date": date, "text": read_text(date), "plots": find_plots(date)})
            else:
                m = PLOT_URL_RE.match(path)
                if m and valid_date(m.group(1)) and m.group(2) in PLOT_NAMES:
                    self._serve_plot(m.group(1), m.group(2))
                else:
                    self._not_found()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except Exception as exc:  # не даём одному запросу уронить поток молча
            print("request error:", repr(exc), file=sys.stderr, flush=True)
            try:
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, b"Internal error",
                           "text/plain; charset=utf-8")
            except Exception:
                pass

    def _serve_plot(self, date, name):
        path = os.path.join(PLOT_DIR, date, name)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            self._not_found()
            return
        self._send(HTTPStatus.OK, data, "image/png", {"Cache-Control": "public, max-age=3600"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32


# ---------------------------------------------------------------- watchdog ---

def sd_notify(message):
    """Отправка уведомления systemd (sd_notify) без сторонних библиотек."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
    except OSError as exc:
        print("sd_notify failed:", exc, file=sys.stderr, flush=True)


def self_check():
    """Реальный HTTP-запрос к самому себе: убеждаемся, что сервер отвечает."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            return resp.status == 200 and resp.read() == b"ok"
        finally:
            conn.close()
    except Exception:
        return False


def watchdog_loop():
    # systemd передаёт WATCHDOG_USEC; пингуем вдвое чаще этого интервала.
    usec = int(os.environ.get("WATCHDOG_USEC", "0") or 0)
    interval = usec / 1e6 / 2 if usec else 10.0
    while True:
        if self_check():
            sd_notify("WATCHDOG=1")
        # если проверка не прошла — пинг не отправляется, и systemd
        # перезапустит службу по истечении WatchdogSec
        time.sleep(interval)


def main():
    server = Server((HOST, PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sd_notify("READY=1")
    threading.Thread(target=watchdog_loop, daemon=True).start()
    print("Listening on %s:%d" % (HOST, PORT), flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
