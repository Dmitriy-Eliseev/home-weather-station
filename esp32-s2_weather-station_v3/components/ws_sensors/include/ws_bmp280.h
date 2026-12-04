/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_bmp280.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include "esp_err.h"

esp_err_t ws_bmp280_init(void);                              /* ESP_OK - датчик найден и настроен */
esp_err_t ws_bmp280_read(float *t_c, float *p_hpa);          /* одиночное измерение (forced mode) */
