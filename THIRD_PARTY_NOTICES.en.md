[Русский](THIRD_PARTY_NOTICES.md) · **English**

# Third-Party Components

The source code of this repository was written entirely by the author and is distributed under the [MIT](LICENSE) license.
**There is no third-party source code in the repository**: all the components listed below are installed separately
(by the package manager, ESP-IDF, the Android SDK) and are not part of the repository. They remain under their own licenses;
the licenses are given as of the time the repository was prepared, so check the authors for the current terms.

| Component | Where it is used | License |
|---|---|---|
| [ESP-IDF](https://github.com/espressif/esp-idf) 5.1.x (includes FreeRTOS, lwIP, etc.) | building the firmware | Apache-2.0 and the licenses of the components it includes |
| [SQLite](https://www.sqlite.org/) | `weather-server`, `weather-reporter`, `weather-plot`, `weather-base`, Python programs (`sqlite3` module) | public domain |
| [cairo](https://www.cairographics.org/) | `weather-plot` (dynamic linking) | LGPL-2.1 or MPL-1.1 |
| DejaVu Sans font | `weather-plot` (system font, package `fonts-dejavu-core`) | free Bitstream Vera / DejaVu license |
| [zlib](https://zlib.net/) | firmware host tests only (`esp32-s2_weather-station_v3/test`) | zlib license |
| Python 3 and its standard library | `weather-station`, `weather-archive`, `weather-mail`, `weather-db-client`, `weather-bot`, tests | PSF License |
| [aiohttp](https://github.com/aio-libs/aiohttp), [aiohttp-socks](https://github.com/romis2012/aiohttp-socks) | `weather-bot` (installed from apt: `python3-aiohttp`, `python3-aiohttp-socks`) | Apache-2.0 |
| Android SDK, Android Gradle Plugin, Kotlin standard library | `weather-app` (the project has no third-party libraries) | Apache-2.0 (SDK: also the terms of the Android SDK License) |

## Notes

* **Binary builds.** If you publish a prebuilt firmware or APK rather than only the sources, include
  the license notices of the components they contain (ESP-IDF and its parts; the Kotlin
  standard library), as their licenses require.
* **Sensor drivers.** The DS18B20, BMP280 and HTU21D drivers were written from scratch based on the manufacturers' documentation
  (the BMP280 compensation formulas and the test check values are taken from the Bosch datasheet). The manufacturers' source code
  (including the Bosch BME280/BMP280 API) is not included in the repository.
* **Proxy lists (`weather-bot`).** When Telegram is blocked, the bot downloads publicly available
  lists of free proxies from GitHub at runtime (`TheSpeedX/PROXY-List`, `hookzof/socks5_list`, `monosans/proxy-list`;
  the addresses are in `weather_bot.py`; the `free_proxies = no` parameter in `weather-bot.conf` disables downloading entirely). The contents of these lists are not
  part of the repository and do not affect the terms of their licenses. Using free proxies is at your own risk; traffic to Telegram
  is encrypted with TLS, but the proxy can see whom you are connecting to.
* **Trademarks.** The names ESP32, Espressif, Orange Pi, Armbian, Android, Telegram, Gmail, Yandex
  and others belong to their owners and are mentioned only to describe compatibility. The project is not affiliated with them
  and is not endorsed by them.
