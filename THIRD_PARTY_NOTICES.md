**Русский** · [English](THIRD_PARTY_NOTICES.en.md)

# Сторонние компоненты

Исходный код этого репозитория целиком написан автором и распространяется по лицензии [MIT](LICENSE).
**Чужого исходного кода в репозитории нет**: все перечисленные ниже компоненты устанавливаются отдельно
(пакетным менеджером, ESP-IDF, Android SDK) и в репозиторий не входят. Они остаются под своими лицензиями;
лицензии указаны по состоянию на момент подготовки репозитория, актуальные условия смотрите у авторов.

| Компонент | Где используется | Лицензия |
|---|---|---|
| [ESP-IDF](https://github.com/espressif/esp-idf) 5.1.x (в составе — FreeRTOS, lwIP и др.) | сборка прошивки | Apache-2.0 и лицензии включённых в него компонентов |
| [SQLite](https://www.sqlite.org/) | `weather-server`, `weather-reporter`, `weather-plot`, `weather-base`, Python-программы (модуль `sqlite3`) | общественное достояние |
| [cairo](https://www.cairographics.org/) | `weather-plot` (динамическая линковка) | LGPL-2.1 или MPL-1.1 |
| шрифт DejaVu Sans | `weather-plot` (системный шрифт, пакет `fonts-dejavu-core`) | свободная лицензия Bitstream Vera / DejaVu |
| [zlib](https://zlib.net/) | только хост-тесты прошивки (`esp32-s2_weather-station_v3/test`) | лицензия zlib |
| Python 3 и его стандартная библиотека | `weather-station`, `weather-archive`, `weather-mail`, `weather-db-client`, `weather-bot`, тесты | PSF License |
| [aiohttp](https://github.com/aio-libs/aiohttp), [aiohttp-socks](https://github.com/romis2012/aiohttp-socks) | `weather-bot` (ставятся из apt: `python3-aiohttp`, `python3-aiohttp-socks`) | Apache-2.0 |
| Android SDK, Android Gradle Plugin, стандартная библиотека Kotlin | `weather-app` (сторонних библиотек в проекте нет) | Apache-2.0 (SDK — также условия Android SDK License) |

## Замечания

* **Бинарные сборки.** Если вы публикуете готовую прошивку или APK, а не только исходники, приложите
  уведомления о лицензиях включённых в них компонентов (ESP-IDF и его составляющие; стандартная библиотека
  Kotlin), как этого требуют их лицензии.
* **Драйверы датчиков.** Драйверы DS18B20, BMP280 и HTU21D написаны заново по документации производителей
  (формулы компенсации BMP280 и контрольные числа тестов взяты из даташита Bosch). Исходный код производителей
  (в том числе Bosch BME280/BMP280 API) в репозиторий не включён.
* **Списки прокси (`weather-bot`).** При блокировке Telegram бот во время работы скачивает общедоступные
  списки бесплатных прокси с GitHub (`TheSpeedX/PROXY-List`, `hookzof/socks5_list`, `monosans/proxy-list`;
  адреса — в `weather_bot.py`; параметр `free_proxies = no` в `weather-bot.conf` отключает скачивание совсем). Содержимое этих списков в репозиторий
  не входит и на условия их лицензий не влияет. Использование бесплатных прокси — на ваш риск; трафик к Telegram
  шифруется TLS, но прокси видит, с кем вы соединяетесь.
* **Товарные знаки.** Названия ESP32, Espressif, Orange Pi, Armbian, Android, Telegram, Gmail, Яндекс
  и другие принадлежат их владельцам и упоминаются только для описания совместимости. Проект с ними не связан
  и ими не одобрен.
