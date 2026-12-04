/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_ds18b20.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include <stdint.h>
#include "esp_err.h"

/* Датчик один на линии, питание трёхпроводное (паразитное питание не поддерживается). */
esp_err_t ws_ds18b20_init(int gpio, uint8_t bits);
esp_err_t ws_ds18b20_start(void);               /* запуск преобразования, не блокирует */
esp_err_t ws_ds18b20_finish(float *t_c);        /* дождаться результата и прочитать */
