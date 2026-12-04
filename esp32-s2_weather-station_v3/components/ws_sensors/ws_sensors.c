/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_sensors.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_sensors.h"

#include <math.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "sdkconfig.h"
#include "ws_bmp280.h"
#include "ws_ds18b20.h"
#include "ws_htu21d.h"
#include "ws_i2c.h"
#include "ws_rlog.h"

#define REINIT_PERIOD_US   (20LL * 1000000)   /* как часто пытаться заново найти пропавший датчик */
#define FAILS_BEFORE_RESET 5                  /* столько неудач подряд - считаем датчик потерянным */

static const char *TAG = "sensors";

typedef struct {
    const char *name;
    bool ready;
    unsigned fails;          /* неудач подряд */
    int64_t last_try_us;
    int64_t rl_last_us;      /* когда в последний раз отправлено сообщение «неисправен» */
} sensor_t;

static sensor_t s_ds  = { .name = "DS18B20" };
static sensor_t s_bmp = { .name = "BMP280" };
static sensor_t s_htu = { .name = "HTU21D" };
static ws_spike_t s_ds_spike;

/* За 2 с уличная температура не меняется на 2 градуса: такой скачок - помеха на линии */
#define DS_MAX_STEP_C   2.0f
#define DS_MAX_REJECTS  3

static void ok(sensor_t *s)
{
    if (s->fails >= FAILS_BEFORE_RESET)
        RLOGI(TAG, "%s снова работает (после %u неудач подряд)", s->name, s->fails);
    s->fails = 0;
}

static void fail(sensor_t *s, esp_err_t err)
{
    s->fails++;
    if (s->fails == 1 || s->fails % 30 == 0)
        ESP_LOGW(TAG, "%s: ошибка %s (подряд: %u)", s->name, esp_err_to_name(err), s->fails);
    if (s->fails == FAILS_BEFORE_RESET && ws_rlog_every(&s->rl_last_us, 1800))   /* на сервер - когда датчик признан потерянным, не чаще раза в 30 мин */
        ws_rlog('E', TAG, "%s неисправен: %u замеров подряд с ошибкой (последняя: %s)", s->name, s->fails, esp_err_to_name(err));
    if (s->fails == FAILS_BEFORE_RESET) {
        s->ready = false;
        s->last_try_us = 0;                               /* пусть переинициализация произойдёт сразу */
    }
}

static bool time_to_retry(sensor_t *s)
{
    int64_t now = esp_timer_get_time();
    if (s->last_try_us != 0 && now - s->last_try_us < REINIT_PERIOD_US)
        return false;
    s->last_try_us = now ? now : 1;
    return true;
}

esp_err_t ws_sensors_init(void)
{
    /* Шины I2C поднимаются внутри ws_*_init; их сбой ниже - не фатален, повторим позже. */
    s_bmp.ready = ws_bmp280_init() == ESP_OK;
    s_htu.ready = ws_htu21d_init() == ESP_OK;
    s_ds.ready  = ws_ds18b20_init(CONFIG_WS_GPIO_DS18B20, CONFIG_WS_DS18B20_BITS) == ESP_OK;
    s_bmp.last_try_us = s_htu.last_try_us = s_ds.last_try_us = esp_timer_get_time();
    return ESP_OK;
}

int ws_sensors_sample(float v[WS_V_COUNT])
{
    int good = 0;
    for (int i = 0; i < WS_V_COUNT; i++)
        v[i] = NAN;

    /* Потерянные датчики пробуем найти заново (I2C-шину перед этим «встряхиваем») */
    if (!s_bmp.ready && time_to_retry(&s_bmp)) {
        ws_i2c_recover(I2C_NUM_0);
        s_bmp.ready = ws_bmp280_init() == ESP_OK;
    }
    if (!s_htu.ready && time_to_retry(&s_htu)) {
        ws_i2c_recover(I2C_NUM_1);
        s_htu.ready = ws_htu21d_init() == ESP_OK;
    }
    if (!s_ds.ready && time_to_retry(&s_ds))
        s_ds.ready = ws_ds18b20_init(CONFIG_WS_GPIO_DS18B20, CONFIG_WS_DS18B20_BITS) == ESP_OK;

    /* DS18B20 преобразует сам, пока мы опрашиваем I2C-датчики */
    esp_err_t ds_err = s_ds.ready ? ws_ds18b20_start() : ESP_ERR_INVALID_STATE;
    if (ds_err != ESP_OK && s_ds.ready)
        fail(&s_ds, ds_err);

    if (s_bmp.ready) {
        float t, p;
        esp_err_t err = ws_bmp280_read(&t, &p);
        if (err == ESP_OK) {
            v[WS_V_T_BMP] = t;
            v[WS_V_PRESSURE] = p * WS_HPA_TO_MMHG;
            ok(&s_bmp); good++;
        } else {
            fail(&s_bmp, err);
        }
    }

    if (s_htu.ready) {
        float t, h;
        esp_err_t err = ws_htu21d_read(&t, &h);
        if (err == ESP_OK) {
            v[WS_V_T_HTU] = t;
            v[WS_V_HUMIDITY] = h;
            ok(&s_htu); good++;
        } else {
            fail(&s_htu, err);
        }
    }

    if (ds_err == ESP_OK) {
        float t;
        esp_err_t err = ws_ds18b20_finish(&t);
        if (err == ESP_OK && !ws_spike_accept(&s_ds_spike, t, DS_MAX_STEP_C, DS_MAX_REJECTS)) {
            RLOGW_EVERY(300, TAG, "DS18B20: скачок до %.2f °C отброшен как помеха (предыдущее %.2f)", t, s_ds_spike.last);
            err = ESP_ERR_INVALID_RESPONSE;
        }
        if (err == ESP_OK) {
            v[WS_V_T_OUT] = t;
            ok(&s_ds); good++;
        } else {
            fail(&s_ds, err);
        }
    }
    return good;
}
