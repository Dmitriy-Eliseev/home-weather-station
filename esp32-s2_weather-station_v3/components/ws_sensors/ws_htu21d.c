/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_htu21d.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_htu21d.h"

#include "driver/i2c.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "ws_core.h"
#include "ws_i2c.h"
#include "ws_rlog.h"

#define HTU_PORT I2C_NUM_1
#define HTU_ADDR 0x40
#define HTU_HZ   100000

#define CMD_SOFT_RESET 0xFE
#define CMD_READ_USER  0xE7
#define CMD_WRITE_USER 0xE6
#define CMD_TRIG_T     0xF3   /* без удержания шины (no hold master) */
#define CMD_TRIG_RH    0xF5

static const char *TAG = "htu21d";
static bool s_ready;

static void delay_ms(uint32_t ms)
{
    vTaskDelay(pdMS_TO_TICKS(ms) + 1);                  /* +1 тик: не меньше заказанного */
}

esp_err_t ws_htu21d_init(void)
{
    static bool bus_ready;
    esp_err_t err;

    s_ready = false;
    if (!bus_ready) {
        err = ws_i2c_init(HTU_PORT, CONFIG_WS_GPIO_HTU_SDA, CONFIG_WS_GPIO_HTU_SCL, HTU_HZ);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "шина I2C%d не поднялась: %s", (int)HTU_PORT, esp_err_to_name(err));
            return err;
        }
        bus_ready = true;
    }

    uint8_t cmd = CMD_SOFT_RESET;
    err = ws_i2c_write(HTU_PORT, HTU_ADDR, &cmd, 1);
    if (err != ESP_OK) {
        RLOGW_EVERY(1800, TAG, "HTU21D не отвечает по адресу 0x%02X: %s", HTU_ADDR, esp_err_to_name(err));
        return err;
    }
    delay_ms(20);                                       /* после сброса до 15 мс */

    uint8_t user = 0;
    cmd = CMD_READ_USER;
    err = ws_i2c_write_read(HTU_PORT, HTU_ADDR, &cmd, 1, &user, 1);
    if (err != ESP_OK)
        return err;
    if ((user & 0x3A) != 0x02) {                        /* после сброса: 0x02 (RH 12 бит, T 14 бит, без нагревателя) */
        RLOGW(TAG, "HTU21D: регистр пользователя 0x%02X нетипичен (нагреватель или разрядность), записываю 0x02", user);
        uint8_t w[2] = { CMD_WRITE_USER, (uint8_t)((user & ~0x3A) | 0x02) };
        err = ws_i2c_write(HTU_PORT, HTU_ADDR, w, 2);
        if (err != ESP_OK)
            return err;
    }

    s_ready = true;
    RLOGI(TAG, "HTU21D готов (адрес 0x%02X)", HTU_ADDR);
    return ESP_OK;
}

static esp_err_t measure(uint8_t cmd, bool humidity, uint16_t *raw)
{
    esp_err_t err = ws_i2c_write(HTU_PORT, HTU_ADDR, &cmd, 1);
    if (err != ESP_OK)
        return err;

    delay_ms(humidity ? 20 : 55);                       /* максимум по даташиту: RH 12 бит 16 мс, T 14 бит 50 мс */
    uint8_t b[3];
    for (int i = 0; i < 6; i++) {                       /* пока идёт измерение, датчик не отвечает (NACK) */
        err = ws_i2c_read(HTU_PORT, HTU_ADDR, b, sizeof b);
        if (err == ESP_OK)
            return ws_htu21d_decode(b, humidity, raw) ? ESP_OK : ESP_ERR_INVALID_CRC;
        delay_ms(10);
    }
    return err;
}

esp_err_t ws_htu21d_read(float *t_c, float *rh)
{
    if (!s_ready)
        return ESP_ERR_INVALID_STATE;

    uint16_t raw_t, raw_h;
    esp_err_t err = measure(CMD_TRIG_T, false, &raw_t);
    if (err != ESP_OK)
        return err;
    err = measure(CMD_TRIG_RH, true, &raw_h);
    if (err != ESP_OK)
        return err;

    float t = ws_htu21d_temp_c(raw_t);
    float h = ws_htu21d_rh(raw_h);
#if CONFIG_WS_HTU21D_RH_TEMP_COMP
    h = ws_htu21d_rh_temp_comp(h, t);
#endif
    if (t < -40.0f || t > 85.0f || h < -10.0f || h > 110.0f)
        return ESP_ERR_INVALID_RESPONSE;
    if (h < 0.0f)   h = 0.0f;                           /* физически влажность в пределах 0..100 % */
    if (h > 100.0f) h = 100.0f;

    *t_c = t;
    *rh = h;
    return ESP_OK;
}
