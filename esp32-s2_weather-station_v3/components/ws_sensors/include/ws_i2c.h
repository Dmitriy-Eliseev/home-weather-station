/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_i2c.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#pragma once

#include "driver/i2c.h"
#include "esp_err.h"

esp_err_t ws_i2c_init(i2c_port_t port, int sda, int scl, uint32_t hz);
esp_err_t ws_i2c_write(i2c_port_t port, uint8_t addr, const uint8_t *data, size_t len);
esp_err_t ws_i2c_read(i2c_port_t port, uint8_t addr, uint8_t *data, size_t len);
/* Запись и чтение с повторным START (без STOP между ними) */
esp_err_t ws_i2c_write_read(i2c_port_t port, uint8_t addr, const uint8_t *wdata, size_t wlen,
                            uint8_t *rdata, size_t rlen);
/* Выводит шину из «зависания» (датчик удерживает SDA после сбоя): 9 импульсов SCL и STOP */
void ws_i2c_recover(i2c_port_t port);
