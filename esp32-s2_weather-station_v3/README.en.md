[Русский](README.md) · **English**

# esp32-s2_weather-station_v3 — weather station firmware

Firmware for the ESP32-S2 board (Wemos/Lolin S2 mini) with **DS18B20** (outdoor temperature), **BMP280**
(pressure and temperature) and **HTU21D** (humidity and temperature) sensors. Every 2 minutes the station averages its measurements
and sends them over Wi-Fi to the **weather-server**. It sends service messages (startup, loss of connection, sensor faults)
to **weather-log**. Version 3.0, ESP-IDF 5.1.x.

```
DS18B20 ─┐                                        TCP 8751, 32-byte packet
BMP280  ─┼─ ESP32-S2 ── Wi-Fi ──┬──> weather-server ──> SQLite ──> weather-station (web)
HTU21D  ─┘                      ├──> weather-log (TCP 8752, text lines)
                                └──> NTP (time synchronization)
```

## Contents

1. [Features](#features)
2. [Hardware and Wiring](#hardware-and-wiring)
3. [Setting Up the Development Environment](#setting-up-the-development-environment)
4. [Building and Flashing](#building-and-flashing)
5. [Configuration (menuconfig)](#configuration-menuconfig)
6. [How the Station Works](#how-the-station-works)
7. [Protocol and Service Messages](#protocol-and-service-messages)
8. [Failure Protection](#failure-protection)
9. [Diagnostics](#diagnostics)
10. [Project Structure and Tests](#project-structure-and-tests)
11. [Changelog](#changelog)

## Features

- Measurements every 2 seconds, sent every 120 seconds: 30 samples, averaged excluding one minimum and one maximum.
- Protection against "stuck" and inflated DS18B20 readings: CRC check, rejection of 85 °C and jumps.
- Unattended operation: recovery from Wi-Fi loss, power loss, hangs and sensor failures.
- Time via NTP (3 servers). If there is no time, packets are sent with a zero timestamp and the server sets the time.
- Service log on the server: restart reason, link quality, sensor state, hourly summary.
- Configuration through `idf.py menuconfig`; the Wi-Fi password is stored separately from the source code.
- Hardware-independent logic is covered by host tests (1238 checks).

## Hardware and Wiring

| Component | Connection |
|---|---|
| DS18B20 | GPIO4 (1-Wire), 4.7 kΩ pull-up to 3.3 V, powered by a separate three-wire connection (parasitic power is not supported) |
| BMP280 | I2C0: SDA GPIO8, SCL GPIO9, address 0x76 |
| HTU21D | I2C1: SDA GPIO36, SCL GPIO35, address 0x40 |
| Measurement LED | GPIO15 (lit for the duration of each measurement) |
| Connectivity LED | GPIO5 (lit while a packet is being sent) |

All pins and the BMP280 address can be changed in `menuconfig` (the "Pins" section).

If a BME280 (chip ID 0x60) is installed instead of a BMP280, the firmware works with it, uses its pressure and temperature,
and reports this to the log once a day. Humidity is not taken from it.

**Power.** An example of a real circuit: a 5 V supply → two AMS1117 3.3 V regulators, one powering the controller, BMP280 and HTU21D,
the other powering the DS18B20. When connected to a computer over USB, the DS18B20 is left without power, and the console reports that it is not responding.
In this case the data can only be viewed on the server. The board is not designed for simultaneous power over USB and through the 3.3 V pin,
and this may damage it, so check the schematic of your board.

## Setting Up the Development Environment

ESP-IDF version 5.1.x is required (the `release/v5.1` branch is recommended). Example for Ubuntu, Debian and Linux Mint:

```bash
sudo apt update
sudo apt install -y git wget flex bison gperf python3 python3-pip python3-venv cmake ninja-build ccache \
                    libffi-dev libssl-dev dfu-util libusb-1.0-0
mkdir -p ~/esp && cd ~/esp
git clone -b release/v5.1 --recursive https://github.com/espressif/esp-idf.git
cd esp-idf && ./install.sh esp32s2
```

To access the board's port without `sudo`: `sudo usermod -aG dialout $USER`, then log out and log in again.

In every new terminal, run `. ~/esp/esp-idf/export.sh` before working.

## Building and Flashing

```bash
. ~/esp/esp-idf/export.sh
cd esp32-s2_weather-station_v3
cp sdkconfig.secrets.example sdkconfig.secrets      # enter the Wi-Fi SSID and password
idf.py set-target esp32s2
idf.py build flash monitor                          # exit the monitor: Ctrl+]
```

The port is detected automatically. To specify it explicitly: `idf.py -p /dev/ttyACM0 flash monitor`.

If the board is not detected, put it into bootloader mode: hold button 0, press and release RST, then
release button 0. After flashing, press RST.

- **Wi-Fi password** is stored only in `sdkconfig.secrets`; this file is not committed to git. After changing it, run
  `idf.py fullclean`.
- **Upgrading from a version where the data port was 8080.** An existing `sdkconfig` keeps the old values. Delete it
  (`rm sdkconfig`) and run `idf.py set-target esp32s2 && idf.py build`, or change the port in `menuconfig`.
- **Partition table:** 2 MB flash, 1.75 MB application, no OTA (`partitions.csv`). Updates over USB only.

## Configuration (menuconfig)

Open `idf.py menuconfig`, the **Weather station v3** section. Default values are set in `sdkconfig.defaults`
and in the Kconfig file of the `ws_core` component.

### Wi-Fi and server

| Parameter | Default | Description |
|---|---|---|
| `WS_WIFI_SSID`, `WS_WIFI_PASSWORD` | empty | Wi-Fi network (best set in `sdkconfig.secrets`) |
| `WS_HOSTNAME` | weather-station | station name on the network |
| `WS_SERVER_IP` | 192.168.3.100 | IP of weather-server (and weather-log) |
| `WS_SERVER_PORT` | 8751 | measurement data port |
| `WS_LOG_PORT` | 8752 | weather-log port |
| `WS_LOG_ENABLE` | yes | send service messages |
| `WS_NTP_SERVER_1…3` | 192.168.3.100, 2.ru.pool.ntp.org, ntp3.ntp-servers.net | time servers (an empty value means not used) |
| `WS_MIN_VALID_TIME` | 1767225600 | a time earlier than this (1 January 2026) is considered invalid |

### Measurements

| Parameter | Default | Description |
|---|---|---|
| `WS_SAMPLES` | 30 | samples in the averaging window (5…100) |
| `WS_SAMPLE_INTERVAL_MS` | 2000 | interval between samples (1000…10000) |
| `WS_CYCLE_PERIOD_S` | 120 | sending period (20…3600) |
| `WS_MIN_VALID_SAMPLES` | 10 | minimum number of valid samples, otherwise the value is NaN (3…100) |
| `WS_DS18B20_BITS` | 12 | DS18B20 resolution in bits (9…12) |
| `WS_HTU21D_RH_TEMP_COMP` | no | humidity temperature compensation per the datasheet |

The averaging window must not exceed the sending period: `WS_SAMPLES × WS_SAMPLE_INTERVAL_MS` must be less than
`WS_CYCLE_PERIOD_S`. Humidity compensation is off by default so as not to shift the data relative to the previous firmware
(at 0 °C this is about 3.75 %RH).

### Pins (GPIO)

`WS_GPIO_DS18B20`, `WS_GPIO_BMP_SDA`, `WS_GPIO_BMP_SCL`, `WS_BMP280_ADDR`, `WS_GPIO_HTU_SDA`, `WS_GPIO_HTU_SCL`,
`WS_GPIO_LED_DATA`, `WS_GPIO_LED_TRX` (default values are in the table above).

### Hang protection

| Parameter | Default | Description |
|---|---|---|
| `WS_MAX_PACKET_AGE_S` | 130 | a packet older than this is not sent |
| `WS_MAX_WIFI_OFFLINE_S` | 900 | reboot if Wi-Fi has been down longer than this (0 — do not reboot) |
| `WS_MAX_NO_SEND_S` | 3600 | reboot if no packet has been sent for longer than this (0 — do not reboot) |

## How the Station Works

### Measurement cycle

The measurement task runs in cycles of `WS_CYCLE_PERIOD_S` seconds. In each cycle it takes `WS_SAMPLES` samples at an interval of
`WS_SAMPLE_INTERVAL_MS` (by default 30 × 2 s, about 59 seconds), then pauses until the end of the period. The average is computed
separately for each of the five quantities: NaNs are skipped, one minimum and one maximum are discarded, at least `WS_MIN_VALID_SAMPLES`
valid values are required, otherwise the quantity is considered NaN (the server will store it as NULL). The packet timestamp is the end of the averaging window.
It is computed at send time as "current time minus the age of the result".

### Sensors

- **DS18B20:** one conversion per sample, waiting via `vTaskDelay` with readiness polling, scratchpad read with CRC8.
  The following are rejected: 85 °C (the value after reset), a mismatch in the configuration register (it is restored),
  a "ready" signal that comes too early, and jumps of more than 2 °C per step. If a new value holds for 4 samples in a row, it is accepted.
  Interrupts are disabled only for windows of up to 60 µs.
- **BMP280:** custom driver, forced mode (one measurement per sample, temperature oversampling ×2 and pressure ×16, filter off),
  compensation per the Bosch datasheet. Pressure is converted to mmHg.
- **HTU21D:** no-hold-master commands, CRC and status bit checks, re-read on NACK.
- **Sensor loss:** after 5 consecutive failures the sensor is considered lost and is reinitialized every 20 seconds
  (for I2C, with bus recovery: 9 SCL clocks and STOP). This does not stop the other sensors from working.

### Network and time

- **Wi-Fi:** reconnection attempts with a growing delay from 1 to 30 seconds. When the link is lost, the "connected" flag is cleared.
- **NTP:** three servers, polled every 15 minutes, and while there is no time the client is restarted once a minute with no limit on attempts.
  The time is considered valid if it is not earlier than `WS_MIN_VALID_TIME`.
- **Data sending:** non-blocking connect with a 5 s timeout, TCP keepalive, a socket liveness check (`recv` with `MSG_PEEK`)
  before sending, and a retry on a new connection on error. Only the latest result is kept; a packet older than
  `WS_MAX_PACKET_AGE_S` is not sent, because the server would replace its timestamp with its own time.
- **No time:** packets are sent with a zero timestamp. The current weather-server sets its own time or defers the write
  until its own clock is synchronized. The queue on the server is kept in memory and is lost when the service restarts.
- **No delivery acknowledgements:** the protocol does not provide for them. The station notices a connection closed by the server,
  but not a packet lost in transit.

## Protocol and Service Messages

### Data packet (port 8751)

32 bytes, little-endian. The format is the same as in the previous firmware; the server does not need to be changed.

| Bytes | Type | Contents |
|---|---|---|
| 0…7 | int64 | timestamp (Unix time); 0 — no time |
| 8…11 | float | DS18B20: outdoor temperature, °C |
| 12…15 | float | BMP280: pressure, mmHg |
| 16…19 | float | HTU21D: humidity, % |
| 20…23 | float | BMP280: temperature, °C |
| 24…27 | float | HTU21D: temperature, °C |
| 28…31 | uint32 | CRC32 over bytes 0…27 (same as `crc32()` in zlib) |

### Service messages (port 8752, weather-log)

The station sends short text lines to the same IP, but to port `WS_LOG_PORT`. Only while Wi-Fi is connected,
and delivery is not verified. While there is no connection, messages accumulate in a queue of 24 entries (on overflow the oldest are lost,
and then a loss message is sent). A connection is opened for a batch of up to 40 lines; on error the next attempt is after
5 seconds, then with a delay of up to 5 minutes. Measurements do not go into this log.

Line format (UTF-8, fields separated by tabs, the line ends with `\n`):

```
<unix_time> <uptime_s> <level E|W|I> <tag> <text>
```

| What | Level | Examples |
|---|---|---|
| startup | I / W | restart reason: power, watchdog, panic, brownout, own restart with a reason |
| Wi-Fi | I / W | connected (address, signal, channel, number of attempts), link lost (reason), restored (how long it was down) |
| NTP | I / W | time received; later — only if the clock changed by more than a second |
| sensors | I / W | sensor ready, not responding, faulty, working again, reading jump rejected, DS18B20 settings reset |
| data | W | no valid values in the averaging window, packet stale or replaced, packets sent without a timestamp |
| data server | I / W | connection established, failed to connect, send error |
| critical error | E | restart reason, 5 seconds before the restart |
| status | I | once an hour: uptime, Wi-Fi signal, packet counters, free memory |

Repeating messages are rate-limited: for example, "sensor not responding" no more than once every 30 minutes,
"failed to connect to the server" once every 5 minutes.

Example of an hourly summary (the message text is in Russian; the English gloss is below):

```
status  работает 5 ч, Wi-Fi -75 дБм, пакетов отправлено 150, потеряно 0, соединений 1, свободно 115808 байт (мин. 87828)
```

(English gloss: uptime 5 h, Wi-Fi -75 dBm, packets sent 150, lost 0, connections 1, free 115808 bytes (min. 87828).)

There should be 30 packets per hour. Installation and setup of the receiver are described in the weather-log documentation.

## Failure Protection

| Situation | Station response |
|---|---|
| Any task hangs for more than 40 s | reboot by the task watchdog (with panic) |
| Hang in an interrupt for more than 300 ms | reboot by the interrupt watchdog |
| Power sag | reboot by brownout, the reason goes into the log |
| No Wi-Fi for longer than `WS_MAX_WIFI_OFFLINE_S` (15 min) | reboot |
| No packet sent for longer than `WS_MAX_NO_SEND_S` (1 hour) | reboot |
| Free memory below 16,000 bytes | reboot |
| Fatal error at startup (NVS, event loop, task creation, Wi-Fi) | reboot after 5 s |
| Sensor not responding | not fatal: repeated search every 20 s, the other sensors keep working |
| Loss of Wi-Fi or the server | reconnection attempts with a growing delay, data is not accumulated |

The reason for its own restart is saved in memory (`RTC_NOINIT_ATTR`) and reported to the log after boot.
Wi-Fi settings are stored in RAM and are not written to flash at every startup.

## Diagnostics

| Symptom | What to check |
|---|---|
| Build: "no module named …", `idf.py` not found | run `. ~/esp/esp-idf/export.sh` in the current terminal |
| `Path '/dev/ttyACM0' is not readable` | add your user to the `dialout` group and log in again |
| Port disappeared after flashing | the board rebooted and USB reconnected; wait a couple of seconds or restart `idf.py monitor` |
| Console shows "DS18B20 не отвечает" (DS18B20 not responding) when powered over USB | normal if the DS18B20 is powered from a separate regulator (see "Power") |
| Station does not connect to Wi-Fi | SSID and password in `sdkconfig.secrets`; run `idf.py fullclean` after changing them; signal weaker than −80 dBm |
| Data does not reach the server | the data port in the firmware and in `weather-server.conf` is the same (8751); whether the port is open in the firewall; `station_ip` in the server config matches the station's address; the weather-log journal |
| Packets arrive but timestamps are zero | no NTP: the station has not obtained the time (see the `ntp` messages in the log) |
| After a firmware update, data goes to the old port | delete `sdkconfig` and rebuild |
| Frequent restarts | check the startup reason in the log: power sag, watchdog, out of memory or a long Wi-Fi loss |
| BMP280 pressure or temperature differs slightly from the previous firmware | different measurement mode (forced): less self-heating, so the temperature may be lower by tenths of a degree |

For debugging, over the USB console each sensor prints readiness messages, and a status is printed once a minute.

## Project Structure and Tests

```
esp32-s2_weather-station_v3/
├── CMakeLists.txt, partitions.csv, sdkconfig.defaults, sdkconfig.secrets.example
├── README.md, CHANGELOG.md
├── main/main.c                     measurement cycle, watchdog checks, hourly summary
├── components/
│   ├── ws_core/                    pure logic without ESP-IDF: packet, CRC, averaging, sensor calculations, Kconfig
│   ├── ws_sensors/                 DS18B20, BMP280, HTU21D and I2C drivers, and the common sensor polling
│   ├── ws_net/                     Wi-Fi, NTP, sending of data and service messages
│   └── ws_rlog/                    service message queue and the RLOGE/RLOGW/RLOGI macros
└── test/                           host tests of the ws_core logic
```

The host tests require neither hardware nor ESP-IDF, only `gcc` and `zlib` (`sudo apt install gcc make zlib1g-dev`):

```bash
make -C test        # build with AddressSanitizer and UBSan and run; result: "1238 проверок, 0 ошибок" (1238 checks, 0 errors)
```

The tests cover: CRC32 (against zlib), packet format and parsing, averaging, DS18B20 and HTU21D CRC8, DS18B20 scratchpad parsing,
BMP280 compensation (using the example from the Bosch datasheet), HTU21D conversion, retry delays, the service message format
and the ring queue.

The driver, Wi-Fi and socket code is not covered by tests without hardware and was verified on a real station.

## Changelog

Changes relative to the previous version v2 and the behaviors that were intentionally left unchanged are described in [CHANGELOG.en.md](CHANGELOG.en.md).

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
