/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_htu21d.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include "esp_err.h"

esp_err_t ws_htu21d_init(void);
esp_err_t ws_htu21d_read(float *t_c, float *rh);
