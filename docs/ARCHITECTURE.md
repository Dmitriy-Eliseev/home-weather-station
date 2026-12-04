<!--
  Copyright (C) 2026 Dmitriy Eliseev
  SPDX-License-Identifier: MIT
-->
**Русский** · [English](ARCHITECTURE.en.md)

# Архитектура системы

Документ описывает, как программы репозитория связаны между собой. Подробности каждой программы — в её `README.md`.

## Узлы

* **Станция** — плата ESP32-S2 с датчиками. Раз в 120 с усредняет замеры и отправляет их на сервер.
* **Сервер** — одноплатный компьютер с Linux и systemd (Orange Pi Zero 2). Принимает данные, хранит их
  в SQLite и обслуживает все интерфейсы.
* **Клиенты** — браузер, Telegram, почта, Android-приложение, а также сторонние проекты (`weather-db-client`).

## Потоки данных

```
                         ┌───────────────────────────────── сервер ──────────────────────────────────┐
 ESP32-S2 ─ TCP 8751 ──► │ weather-server ──► /weather_fs/weather_data.db (SQLite, "Sensors data")   │
          ─ TCP 8752 ──► │ weather-log    ──► /weather_fs/weather-station.log                        │
                         │                                                                           │
 браузер ─ HTTP 200 ───► │ weather-station ──(чтение БД)                                             │
 браузер ─ HTTP 201 ───► │ weather-archive ──(чтение архива)                                         │
 приложение ─ HTTP 8753► │ weather-base    ──(чтение БД)                                             │
 Telegram ◄──► бот       │ weather-bot  ──(чтение БД и архива, вызов reporter/plot)                  │
 e-mail ◄──► IMAP/SMTP   │ weather-mail ──(чтение БД и архива, вызов reporter; копия БД)             │
                         │ таймер systemd ► weather-archive-daily ► weather-reporter, weather-plot   │
                         │                       └──► /weather_station_archive, /weather_station_plot_archive
                         └───────────────────────────────────────────────────────────────────────────┘
```

Единственная программа, пишущая в базу, — `weather-server`. Все остальные открывают её только на чтение.

## Порты и пути по умолчанию

| Программа | Порт | Данные |
|---|---|---|
| `weather-server` | TCP 8751 (приём пакетов станции) | пишет `/weather_fs/weather_data.db` |
| `weather-log` | TCP 8752 | пишет `/weather_fs/weather-station.log` |
| `weather-station` | HTTP 200 | читает базу |
| `weather-archive` | HTTP 201 | читает `/weather_station_archive`, `/weather_station_plot_archive` |
| `weather-base` | HTTP 8753 | читает базу |
| `weather-archive-daily` | — | пишет `/weather_station_archive/ГГГГ-ММ-ДД.txt` и `/weather_station_plot_archive/ГГГГ-ММ-ДД/*.png` |
| `weather-bot`, `weather-mail` | исходящие соединения (Telegram, IMAP/SMTP) | читают базу и архив; файл настроек в `/etc` |

Все пути и порты настраиваются (файлы `/etc/*.conf`, переменные окружения, `menuconfig` прошивки).

## Формат данных

**Пакет станции** (TCP 8751): 32 байта, little-endian — метка времени `int64`, пять значений `float`
(температура DS18B20, давление BMP280, влажность HTU21D, температура BMP280, температура HTU21D) и CRC32 `uint32`
по первым 28 байтам. Подробности — в README [`weather-server`](../weather-server/README.md) и
[прошивки](../esp32-s2_weather-station_v3/README.md#протокол-и-служебные-сообщения).

**База данных** — SQLite, таблица `"Sensors data"`:

| Столбец | Содержимое |
|---|---|
| `ID` | автоматический номер |
| `Timestamp` | Unix time, уникален |
| `DS18B20_temp` | температура на улице, °C |
| `BMP280_press` | давление, мм рт. ст. |
| `HTU21D_hum` | влажность, % |
| `BMP280_temp`, `HTU21D_temp` | температура двух датчиков в помещении, °C |
| `BMP280_HTU21D_avg_temp` | температура в помещении (среднее), °C |

**Протокол приложения** — `weather-base` отдаёт записи по HTTP; описание в [`weather-base/PROTOCOL.md`](../weather-base/PROTOCOL.md).
Вне домашней сети приложение получает копию базы по почте через `weather-mail` (команда `get-weather-db`,
описана в [`weather-db-client/README.md`](../weather-db-client/README.md)).

## Зависимости между программами

| Программа | Вызывает / использует |
|---|---|
| `weather-archive-daily` | `weather-reporter`, `weather-plot` |
| `weather-bot` | `weather-reporter`, `weather-plot`, архив |
| `weather-mail` | `weather-reporter`, архив |
| `weather-db-client` | `weather-mail` (по почте); его тесты используют код `weather-mail` из соседнего каталога |
| `weather-app` | `weather-base` (в локальной сети), `weather-mail` (по почте) |

## Надёжность

Серверные службы работают под systemd как `Type=notify` со сторожевым таймером (watchdog) и перезапускаются
при зависании. Программы стараются не писать на системный накопитель (SQLite открывается на чтение, временные
файлы — в памяти или `/tmp`), чтобы не изнашивать SD-карту/eMMC. Прошивка сама перезагружается при зависании задач,
потере Wi-Fi или нехватке памяти.
