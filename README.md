**Русский** · [English](README.en.md)

# Домашняя погодная станция

Полный комплект программ для самодельной погодной станции: прошивка для **ESP32-S2** с датчиками,
серверная часть для **Orange Pi Zero 2** (приём и хранение данных, отчёты, графики, архив), веб-интерфейсы,
Telegram-бот, почтовый интерфейс и Android-приложение.

> **English summary.** A DIY home weather station: ESP32-S2 firmware (DS18B20, BMP280, HTU21D), a set of small
> C/Python daemons for a single-board server (data collection into SQLite, reports, PNG charts, daily archive),
> two web UIs, a Telegram bot, an e-mail interface and an Android app. The code, comments and documentation
> are in Russian. Licensed under the MIT License.

## Как всё устроено

```
 DS18B20 ─┐
 BMP280  ─┼─ ESP32-S2 ──Wi-Fi──┬─ TCP 8751 ─► weather-server ──► SQLite ◄───────┐
 HTU21D  ─┘                    └─ TCP 8752 ─► weather-log ──► файл журнала       │ чтение
                                                                                 │
   weather-station (веб, :200) ◄──────────────────────────────────────────────── ┤
   weather-reporter / weather-plot ──► weather-archive-daily ──► архив ──► weather-archive (веб, :201)
   weather-bot (Telegram) · weather-mail (e-mail) · weather-base (:8753) ──► Android-приложение
```

Подробное описание связей, портов, путей и формата базы — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

Документация доступна на русском и английском языках: у каждого `*.md` есть версия `*.en.md`.
Комментарии в коде и сообщения программ — на русском.

## Состав репозитория

Каждый каталог — самостоятельная программа со своим `README.md`, `Makefile` и (где есть) тестами.

| Каталог | Назначение | Язык |
|---|---|---|
| [`esp32-s2_weather-station_v3`](esp32-s2_weather-station_v3) | прошивка станции (ESP-IDF 5.1) | C |
| [`weather-server`](weather-server) | приём измерений от станции по сети, запись в SQLite (порт 8751) | C |
| [`weather-log`](weather-log) | приём и запись служебных сообщений станции (порт 8752) | C |
| [`weather-reporter`](weather-reporter) | текстовый статистический отчёт по базе | C |
| [`weather-plot`](weather-plot) | графики по базе в формате PNG | C (cairo) |
| [`weather-archive-daily`](weather-archive-daily) | ежедневное формирование архива отчётов и графиков | bash |
| [`weather-station`](weather-station) | веб-интерфейс: текущая погода, прогноз, статистика (порт 200) | Python, HTML/JS |
| [`weather-archive`](weather-archive) | веб-интерфейс архива отчётов и графиков (порт 201) | Python, HTML/JS |
| [`weather-bot`](weather-bot) | Telegram-бот | Python |
| [`weather-mail`](weather-mail) | получение данных по электронной почте | Python |
| [`weather-db-client`](weather-db-client) | клиент для других проектов: запрашивает копию базы по почте | Python |
| [`weather-base`](weather-base) | сервер синхронизации базы для Android-приложения (порт 8753) | C |
| [`weather-app`](weather-app) | Android-приложение | Kotlin |

## Что понадобится

* **Станция:** плата ESP32-S2 (разрабатывалось на Lolin/Wemos S2 mini), датчики DS18B20, BMP280, HTU21D,
  ESP-IDF 5.1.x на компьютере для сборки. Схема подключения — в README прошивки.
* **Сервер:** любой Linux с systemd; разрабатывалось и проверялось на Orange Pi Zero 2 (Armbian / Ubuntu 24.04 arm64).
  Для сборки C-программ: `sudo apt install build-essential libsqlite3-dev libcairo2-dev fonts-dejavu-core`.

## Быстрый старт

Порядок установки (подробности — в README каждого каталога):

1. **Сервер, обязательная часть.** Создайте пользователя `weather_station` и каталог `/weather_fs`
   (см. [weather-server](weather-server/README.md#требования)), затем в каждом из каталогов
   `weather-server`, `weather-log`, `weather-station` выполните `make && sudo make install`
   (у `weather-station` сборки нет — только `sudo make install`).
2. **Прошивка.** В `esp32-s2_weather-station_v3` задайте Wi-Fi и адрес сервера через `idf.py menuconfig`,
   соберите и прошейте плату ([инструкция](esp32-s2_weather-station_v3/README.md)).
3. **Отчёты, графики, архив (по желанию).** `weather-reporter`, `weather-plot`, затем `weather-archive-daily`
   и `weather-archive`.
4. **Дополнительные интерфейсы (по желанию).** `weather-bot`, `weather-mail`, `weather-base` + `weather-app`.

Установка каждой программы — `sudo make install`, удаление — `sudo make uninstall`; `make help` покажет все цели.

```bash
git clone https://github.com/Dmitriy-Eliseev/home-weather-station.git
cd home-weather-station/weather-server && make && sudo make install
```

## Настройки по умолчанию, которые стоит заменить

В примерах и значениях по умолчанию используется домашняя сеть автора: сервер `192.168.3.100`, станция
`192.168.3.200`, часовой пояс Europe/Moscow в отчётах. Замените адреса на свои (`menuconfig` прошивки,
`/etc/weather-server.conf`, `/etc/weather-log.conf` и т. д.). Адреса почты в примерах — вымышленные (`example.com`).

## Безопасность

Программы рассчитаны на **доверенную домашнюю сеть**: веб-интерфейсы и порты приёма данных не требуют
авторизации, не используют HTTPS и не должны быть доступны из Интернета напрямую. Для доступа извне используйте
VPN либо почтовый интерфейс, Telegram-бот или приложение. Пароли и токены хранятся только в файлах настроек
в `/etc` (права 600) и в репозиторий попадать не должны — в нём только файлы `*.example`.

## Тесты

| Каталог | Команда |
|---|---|
| `esp32-s2_weather-station_v3` | `make -C esp32-s2_weather-station_v3/test test` (нужны gcc и libz-dev) |
| `weather-reporter`, `weather-plot`, `weather-base`, `weather-mail`, `weather-bot`, `weather-archive-daily` | `make test` в каталоге |
| `weather-db-client` | `python3 tests/test_client.py` в каталоге (использует соседний каталог `weather-mail`) |

Код драйверов датчиков, Wi-Fi и сокетов прошивки, а также Android-приложение автоматическими тестами
не покрыты и проверялись на реальном оборудовании.

## Лицензия

Проект распространяется по лицензии [MIT](LICENSE). Copyright (C) 2026 Dmitriy Eliseev.
Сведения о зависимостях и сторонних материалах — в [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
Правила участия — в [CONTRIBUTING.md](CONTRIBUTING.md).
