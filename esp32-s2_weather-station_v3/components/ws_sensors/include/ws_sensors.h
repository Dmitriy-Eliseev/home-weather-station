/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_sensors.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * ws_sensors - три датчика станции за одним интерфейсом.
 *
 *   DS18B20 (1-Wire)  - температура на улице
 *   BMP280  (I2C0)    - давление и температура
 *   HTU21D  (I2C1)    - влажность и температура
 *
 * Все функции вызываются из одной задачи (измерительной).
 */
#pragma once

#include "esp_err.h"
#include "ws_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Подготовка шин. Ошибка - только если не удалось занять шины I2C (аппаратная/программная неисправность).
 * Отсутствие датчика ошибкой НЕ считается: он будет искаться заново по ходу работы. */
esp_err_t ws_sensors_init(void);

/* Один замер всех датчиков. v[] - в порядке WS_V_*, давление в мм рт. ст.;
 * NAN - датчик не ответил или значение неправдоподобно. Возвращает число успешно прочитанных датчиков (0..3). */
int ws_sensors_sample(float v[WS_V_COUNT]);

#ifdef __cplusplus
}
#endif
