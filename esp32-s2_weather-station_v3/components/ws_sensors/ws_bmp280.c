/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_bmp280.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * BMP280: собственный минимальный драйвер вместо Bosch BME280 API.
 * Старая прошивка использовала драйвер BME280 с подправленным идентификатором микросхемы.
 * Здесь режим «принудительного» измерения (forced): датчик меряет один раз по запросу и засыпает,
 * поэтому почти не греется (в режиме normal с фильтром 16 он измерял непрерывно).
 * Усреднение делает прошивка, встроенный фильтр не нужен.
 */
#include "ws_bmp280.h"

#include "driver/i2c.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"
#include "ws_core.h"
#include "ws_i2c.h"
#include "ws_rlog.h"

#define BMP_PORT   I2C_NUM_0
#define BMP_ADDR   CONFIG_WS_BMP280_ADDR
#define BMP_HZ     100000

#define REG_CALIB  0x88
#define REG_ID     0xD0
#define REG_RESET  0xE0
#define REG_STATUS 0xF3
#define REG_CTRL   0xF4
#define REG_CONFIG 0xF5
#define REG_DATA   0xF7

/* osrs_t = x2, osrs_p = x16, режим forced */
#define CTRL_FORCED_T2_P16 ((2 << 5) | (5 << 2) | 1)

static const char *TAG = "bmp280";

static ws_bmp280_calib_t s_calib;
static bool s_ready;

static esp_err_t reg_read(uint8_t reg, uint8_t *buf, size_t len)
{
    return ws_i2c_write_read(BMP_PORT, BMP_ADDR, &reg, 1, buf, len);
}

static esp_err_t reg_write(uint8_t reg, uint8_t val)
{
    uint8_t b[2] = { reg, val };
    return ws_i2c_write(BMP_PORT, BMP_ADDR, b, 2);
}

esp_err_t ws_bmp280_init(void)
{
    static bool bus_ready;
    esp_err_t err;

    s_ready = false;
    if (!bus_ready) {
        err = ws_i2c_init(BMP_PORT, CONFIG_WS_GPIO_BMP_SDA, CONFIG_WS_GPIO_BMP_SCL, BMP_HZ);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "шина I2C%d не поднялась: %s", (int)BMP_PORT, esp_err_to_name(err));
            return err;
        }
        bus_ready = true;
    }

    uint8_t id = 0;
    err = reg_read(REG_ID, &id, 1);
    if (err != ESP_OK) {
        RLOGW_EVERY(1800, TAG, "BMP280 не отвечает по адресу 0x%02X: %s", BMP_ADDR, esp_err_to_name(err));
        return err;
    }
    if (id == 0x60) {
        RLOGW_EVERY(86400, TAG, "найден BME280 (id 0x60) вместо BMP280: влажность не используется, давление и температура те же");
    } else if (id != 0x56 && id != 0x57 && id != 0x58) {
        RLOGW_EVERY(1800, TAG, "BMP280: неожиданный идентификатор микросхемы 0x%02X", id);
        return ESP_ERR_NOT_SUPPORTED;
    }

    err = reg_write(REG_RESET, 0xB6);
    if (err != ESP_OK)
        return err;
    vTaskDelay(pdMS_TO_TICKS(30));

    uint8_t status = 0xFF;
    for (int i = 0; i < 10; i++) {                      /* дождаться конца копирования калибровки из NVM */
        if (reg_read(REG_STATUS, &status, 1) == ESP_OK && !(status & 0x01))
            break;
        vTaskDelay(pdMS_TO_TICKS(10));
    }

    uint8_t raw[24];
    err = reg_read(REG_CALIB, raw, sizeof raw);
    if (err != ESP_OK)
        return err;
    ws_bmp280_calib_parse(raw, &s_calib);
    if (!ws_bmp280_calib_plausible(&s_calib)) {
        RLOGW_EVERY(1800, TAG, "BMP280: калибровочные коэффициенты неправдоподобны (T1=%u P1=%u)", s_calib.T1, s_calib.P1);
        return ESP_ERR_INVALID_RESPONSE;
    }

    err = reg_write(REG_CONFIG, 0x00);                  /* фильтр выключен */
    if (err != ESP_OK)
        return err;

    s_ready = true;
    RLOGI(TAG, "BMP280 готов (id 0x%02X, адрес 0x%02X)", id, BMP_ADDR);
    return ESP_OK;
}

esp_err_t ws_bmp280_read(float *t_c, float *p_hpa)
{
    if (!s_ready)
        return ESP_ERR_INVALID_STATE;

    esp_err_t err = reg_write(REG_CTRL, CTRL_FORCED_T2_P16);
    if (err != ESP_OK)
        return err;

    /* Типично 43 мс, максимум около 45 мс; затем опрашиваем бит «измерение идёт» */
    vTaskDelay(pdMS_TO_TICKS(40));
    uint8_t status = 0xFF;
    for (int i = 0; i < 10; i++) {
        err = reg_read(REG_STATUS, &status, 1);
        if (err != ESP_OK)
            return err;
        if (!(status & 0x08))
            break;
        vTaskDelay(pdMS_TO_TICKS(10));
    }
    if (status & 0x08)
        return ESP_ERR_TIMEOUT;

    uint8_t d[6];
    err = reg_read(REG_DATA, d, sizeof d);
    if (err != ESP_OK)
        return err;

    int32_t adc_p = ((int32_t)d[0] << 12) | ((int32_t)d[1] << 4) | (d[2] >> 4);
    int32_t adc_t = ((int32_t)d[3] << 12) | ((int32_t)d[4] << 4) | (d[5] >> 4);
    if (adc_p == 0x80000 || adc_t == 0x80000)           /* значение «измерение пропущено» */
        return ESP_ERR_INVALID_RESPONSE;

    int32_t t_fine;
    float t = ws_bmp280_comp_t(&s_calib, adc_t, &t_fine) / 100.0f;
    uint32_t p_q8 = ws_bmp280_comp_p(&s_calib, adc_p, t_fine);
    float p = (float)p_q8 / 256.0f / 100.0f;            /* Па (Q24.8) -> гПа */

    if (t < -40.0f || t > 85.0f || p < 300.0f || p > 1100.0f)
        return ESP_ERR_INVALID_RESPONSE;

    *t_c = t;
    *p_hpa = p;
    return ESP_OK;
}
