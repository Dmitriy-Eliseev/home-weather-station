<!--
  Copyright (C) 2026 Dmitriy Eliseev
  SPDX-License-Identifier: MIT
-->
[Русский](CHANGELOG.md) · **English**

# Firmware Changelog

## Version 3.0: what was fixed compared to v2 (based on a review of the old code)

**Reliability**
1. The sending task terminated permanently after 3 failed SNTP attempts, and the station only measured from then on. Now SNTP is started once, and if there is no time it is restarted every minute with no limit on the number of attempts.
2. The "Wi-Fi connected" bit was not cleared when the network was lost, so the connectivity checks never triggered. Now it is cleared; reconnection attempts proceed with a growing delay of 1..30 s instead of an avalanche without pauses.
3. The task watchdog in the old configuration did not enable a reboot (`TASK_WDT_PANIC` was off) - it only printed a warning. Now a hung task = reboot (40 s); additionally, a reboot if Wi-Fi is down for 15 minutes, if no data is sent for an hour, or if memory is low.
4. On an initialization error `app_main` simply returned, and the station "went silent" until a manual reboot. Now fatal errors lead to a restart, while a missing sensor is not fatal: it is searched for again every 20 s (with a "shake" of the I2C bus).
5. Setting the time depended on the first server in the list, which was also the weather-server itself. Now there are three servers, polled every 15 minutes.
6. The timestamp was taken at the moment the averaging finished, while the validity check was done later and was "fixed" by substituting the current time. Now timestamp = real time minus the age of the result, computed at send time; a result obtained before the clock was synchronized is not lost.
7. The first packet after a server restart was lost (sent into an already closed socket). Now before sending it checks whether the server has closed the connection; on error the send is retried on a new connection. Connect with a 5 s timeout (non-blocking connect), TCP keepalive.
8. A stale packet is not sent (by default older than 130 s): the server would replace its timestamp with its own time, and an incorrect record would end up in the database. While there is no connection, only the latest result is kept.

**Sensors**
9. DS18B20: every sample started a conversion twice (in `requestTemperatures` and in `get_temp`), `get_temp` blocked for 750 ms, and the former spun `vPortYield()` in a loop (the CPU was busy, IDLE did not run). Only 2 bytes were read without a CRC check, and the value 85 °C after reset was accepted. Now: one conversion, waiting via `vTaskDelay`, scratchpad read with CRC8, 85 °C and garbage are rejected, and the resolution register is checked and restored.
10. DS18B20: disabling interrupts for the entire bus reset (~1 ms, three times per sample) interfered with Wi-Fi. Now interrupts are disabled only for windows of up to ~60 µs.
11. The BMP280 worked through the BME280 driver, in whose header the chip ID was substituted (0x60 -> 0x58). Replaced with a custom 150-line driver (verified against the datasheet example), forced mode instead of continuous normal mode + filter 16: less self-heating.
12. HTU21D: any error was turned into "0", then into -999; the status bit (temperature or humidity) was not checked; reads had no retries on NACK. Now CRC + status + re-read, and ranges are checked separately.
13. A typo `#elif DS18B21D_RESOLUTION == 10` - the 10-bit resolution could not be selected. Removed along with that code.
14. DS18B20 protection against "inflated" and "stuck" readings: CRC of the whole scratchpad, rejection of jumps greater than 2 °C per step (if the new value holds for 4 samples in a row, it is accepted as real), and rejection of a sample if the sensor is "ready" earlier than the calculated conversion time (the start command was not accepted and the old value is returned).
15. I2C bus recovery added (9 SCL clocks + STOP).

**Other**
16. The Wi-Fi password was in the source in plain text. Now it is in `sdkconfig.secrets`.
17. Removed unnecessary components (Bosch BME280, old `component.mk`, `.bak`), enterprise Wi-Fi, the 60-second startup delay, and global variables without synchronization (the result is passed through a queue).
18. Wi-Fi settings are not written to flash at every startup (`WIFI_STORAGE_RAM`).

## Intentionally unchanged, and what to pay attention to

- **Packet format and the 120 s period** - as before, the server is compatible without changes.
- **HTU21D humidity temperature compensation** (per the datasheet) exists but is off: it would shift the data relative to the old data (at 0 °C by about 3.75 %RH). It can be enabled in menuconfig.
- **No delivery acknowledgement**: the protocol does not provide for it. The station notices a connection closed by the server, but not a packet lost in transit. Full re-sending of accumulated data would require the server to accept old timestamps (currently it replaces them); this is a possible future protocol extension.
- **No time (NTP unavailable, for example no internet after power-up):** the station still sends packets, but with a zero timestamp. The current `weather-server` in this case substitutes its own time, and if the server's own clock is not set, it defers the write into the `time_queue` queue until the clock is synchronized (verified on a test bench). The queue on the server is kept in memory: if the service restarts before the clock is synchronized, it is lost.

