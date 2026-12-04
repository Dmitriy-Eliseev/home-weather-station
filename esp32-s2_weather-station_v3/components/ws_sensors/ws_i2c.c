/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_i2c.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_i2c.h"

#include "driver/gpio.h"
#include "freertos/FreeRTOS.h"
#include "esp_log.h"
#include "esp_rom_sys.h"

#define I2C_TIMEOUT_MS 100

static const char *TAG = "ws_i2c";

static struct { int sda, scl; uint32_t hz; bool used; } s_bus[I2C_NUM_MAX];

static esp_err_t install(i2c_port_t port)
{
    i2c_config_t conf = {
        .mode = I2C_MODE_MASTER,
        .sda_io_num = s_bus[port].sda,
        .scl_io_num = s_bus[port].scl,
        .sda_pullup_en = GPIO_PULLUP_ENABLE,     /* запасной подтягивающий резистор; основной - внешний 4.7 кОм */
        .scl_pullup_en = GPIO_PULLUP_ENABLE,
        .master.clk_speed = s_bus[port].hz,
    };
    esp_err_t err = i2c_param_config(port, &conf);
    if (err != ESP_OK)
        return err;
    return i2c_driver_install(port, I2C_MODE_MASTER, 0, 0, 0);
}

esp_err_t ws_i2c_init(i2c_port_t port, int sda, int scl, uint32_t hz)
{
    if (port < 0 || port >= I2C_NUM_MAX)
        return ESP_ERR_INVALID_ARG;
    s_bus[port].sda = sda;
    s_bus[port].scl = scl;
    s_bus[port].hz = hz;
    s_bus[port].used = true;
    return install(port);
}

esp_err_t ws_i2c_write(i2c_port_t port, uint8_t addr, const uint8_t *data, size_t len)
{
    return i2c_master_write_to_device(port, addr, data, len, pdMS_TO_TICKS(I2C_TIMEOUT_MS));
}

esp_err_t ws_i2c_read(i2c_port_t port, uint8_t addr, uint8_t *data, size_t len)
{
    return i2c_master_read_from_device(port, addr, data, len, pdMS_TO_TICKS(I2C_TIMEOUT_MS));
}

esp_err_t ws_i2c_write_read(i2c_port_t port, uint8_t addr, const uint8_t *wdata, size_t wlen,
                            uint8_t *rdata, size_t rlen)
{
    return i2c_master_write_read_device(port, addr, wdata, wlen, rdata, rlen, pdMS_TO_TICKS(I2C_TIMEOUT_MS));
}

void ws_i2c_recover(i2c_port_t port)
{
    if (port < 0 || port >= I2C_NUM_MAX || !s_bus[port].used)
        return;

    ESP_LOGW(TAG, "I2C%d: восстановление шины", (int)port);
    i2c_driver_delete(port);

    const int sda = s_bus[port].sda, scl = s_bus[port].scl;
    gpio_config_t io = {
        .pin_bit_mask = (1ULL << sda) | (1ULL << scl),
        .mode = GPIO_MODE_INPUT_OUTPUT_OD,
        .pull_up_en = GPIO_PULLUP_ENABLE,
    };
    gpio_config(&io);
    gpio_set_level(sda, 1);
    gpio_set_level(scl, 1);
    esp_rom_delay_us(10);

    /* Датчик, прерванный на середине байта, отпустит SDA после дополнительных тактов */
    for (int i = 0; i < 9 && gpio_get_level(sda) == 0; i++) {
        gpio_set_level(scl, 0); esp_rom_delay_us(10);
        gpio_set_level(scl, 1); esp_rom_delay_us(10);
    }
    /* Условие STOP: SDA 0 -> 1 при высоком SCL */
    gpio_set_level(sda, 0); esp_rom_delay_us(10);
    gpio_set_level(scl, 1); esp_rom_delay_us(10);
    gpio_set_level(sda, 1); esp_rom_delay_us(10);

    esp_err_t err = install(port);
    if (err != ESP_OK)
        ESP_LOGE(TAG, "I2C%d: не удалось поднять драйвер заново: %s", (int)port, esp_err_to_name(err));
}
