/*
 * Program:   esp32-s2_weather-station_v3
 * File:      main.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * esp32-s2_weather-station_v3
 *
 * Измерительная станция: DS18B20 + BMP280 + HTU21D -> weather-server по TCP.
 * Каждые WS_CYCLE_PERIOD_S секунд: WS_SAMPLES замеров через WS_SAMPLE_INTERVAL_MS, среднее без минимума и максимума,
 * отправка. Подробности - в README.md.
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "sdkconfig.h"
#include "ws_core.h"
#include "ws_net.h"
#include "ws_rlog.h"
#include "ws_sensors.h"

#define VERSION "3.0"

#define N CONFIG_WS_SAMPLES

static const char *TAG = "main";

static float s_buf[WS_V_COUNT][N];

/* Причина последнего собственного перезапуска переживает программный сброс (в памяти RTC), чтобы
 * после загрузки сообщить её на сервер. После отключения питания значение недействительно (проверяется метка). */
#define RESTART_MAGIC 0x57534D31u
static RTC_NOINIT_ATTR uint32_t s_restart_magic;
static RTC_NOINIT_ATTR char s_restart_reason[80];

static void fatal_restart(const char *why)
{
    snprintf(s_restart_reason, sizeof s_restart_reason, "%s", why);
    s_restart_magic = RESTART_MAGIC;
    RLOGE(TAG, "критическая ошибка: %s - перезапуск через 5 с", why);
    vTaskDelay(pdMS_TO_TICKS(5000));              /* за это время задача отправки успевает передать сообщение */
    esp_restart();
}

static const char *reset_reason_text(esp_reset_reason_t r)
{
    switch (r) {
    case ESP_RST_POWERON:   return "включение питания";
    case ESP_RST_EXT:       return "внешний сброс (кнопка RESET)";
    case ESP_RST_SW:        return "программный перезапуск";
    case ESP_RST_PANIC:     return "сбой программы (паника)";
    case ESP_RST_INT_WDT:   return "сторожевой таймер прерываний";
    case ESP_RST_TASK_WDT:  return "сторожевой таймер задачи (зависание)";
    case ESP_RST_WDT:       return "сторожевой таймер";
    case ESP_RST_DEEPSLEEP: return "выход из глубокого сна";
    case ESP_RST_BROWNOUT:  return "просадка питания (brownout)";
    default:                return "другая причина";
    }
}

static void report_boot(void)
{
    esp_reset_reason_t r = esp_reset_reason();
    if (r == ESP_RST_SW && s_restart_magic == RESTART_MAGIC) {
        s_restart_reason[sizeof s_restart_reason - 1] = '\0';
        RLOGW(TAG, "запуск v" VERSION ": программный перезапуск, причина: %s", s_restart_reason);
    } else if (r == ESP_RST_POWERON) {
        RLOGI(TAG, "запуск v" VERSION ": включение питания");
    } else {
        RLOGW(TAG, "запуск v" VERSION ": %s (код %d)", reset_reason_text(r), (int)r);
    }
    s_restart_magic = 0;
}

static void led_init(int pin)
{
    gpio_reset_pin(pin);
    gpio_set_direction(pin, GPIO_MODE_OUTPUT);
    gpio_set_level(pin, 0);
}

static void measure_task(void *arg)
{
    esp_task_wdt_add(NULL);

    const TickType_t period = pdMS_TO_TICKS(CONFIG_WS_CYCLE_PERIOD_S * 1000);
    const TickType_t interval = pdMS_TO_TICKS(CONFIG_WS_SAMPLE_INTERVAL_MS);
    TickType_t cycle_start = xTaskGetTickCount();

    for (;;) {
        TickType_t wake = xTaskGetTickCount();
        int good_total = 0;

        for (int i = 0; i < N; i++) {
            float v[WS_V_COUNT];
            gpio_set_level(CONFIG_WS_GPIO_LED_DATA, 1);
            good_total += ws_sensors_sample(v);
            gpio_set_level(CONFIG_WS_GPIO_LED_DATA, 0);
            for (int k = 0; k < WS_V_COUNT; k++)
                s_buf[k][i] = v[k];
            ESP_LOGD(TAG, "замер %d/%d: %.2f %.2f %.2f %.2f %.2f", i + 1, N, v[0], v[1], v[2], v[3], v[4]);

            esp_task_wdt_reset();
            if (i < N - 1)
                vTaskDelayUntil(&wake, interval);
        }

        /* Конец окна усреднения - момент, к которому относятся данные */
        int64_t end_us = esp_timer_get_time();
        ws_reading_t r = { .ts = 0 };                 /* метку времени проставит отправитель */
        for (int k = 0; k < WS_V_COUNT; k++) {
            if (!ws_trimmed_mean(s_buf[k], N, CONFIG_WS_MIN_VALID_SAMPLES, &r.v[k]))
                r.v[k] = NAN;
        }
        ESP_LOGI(TAG, "среднее: T_out=%.2f P=%.2f мм рт.ст. RH=%.2f T_bmp=%.2f T_htu=%.2f (годных замеров %d из %d)",
                 r.v[WS_V_T_OUT], r.v[WS_V_PRESSURE], r.v[WS_V_HUMIDITY], r.v[WS_V_T_BMP], r.v[WS_V_T_HTU],
                 good_total, 3 * N);
        {
            /* Некорректные данные: какие значения не удалось получить в этом окне */
            static const char *const names[WS_V_COUNT] = { "DS18B20(темп.)", "BMP280(давл.)", "HTU21D(влажн.)", "BMP280(темп.)", "HTU21D(темп.)" };
            char missing[96] = "";
            for (int k = 0; k < WS_V_COUNT; k++)
                if (isnan(r.v[k]))
                    snprintf(missing + strlen(missing), sizeof missing - strlen(missing), "%s%s", missing[0] ? ", " : "", names[k]);
            if (missing[0])
                RLOGW_EVERY(900, TAG, "в окне усреднения нет годных значений: %s (годных замеров %d из %d)", missing, good_total, 3 * N);
        }
        ws_net_submit(&r, end_us);

        /* Спим до начала следующего периода, кормя сторожевой таймер */
        for (;;) {
            TickType_t elapsed = xTaskGetTickCount() - cycle_start;
            if (elapsed >= period)
                break;
            TickType_t left = period - elapsed;
            vTaskDelay(left > pdMS_TO_TICKS(5000) ? pdMS_TO_TICKS(5000) : left);
            esp_task_wdt_reset();
        }
        cycle_start += period;
        if ((TickType_t)(xTaskGetTickCount() - cycle_start) > period)   /* сильно отстали (не должно случаться) */
            cycle_start = xTaskGetTickCount();
    }
}

void app_main(void)
{
    ESP_LOGI(TAG, "Weather station v%s (esp32-s2_weather-station_v3), причина запуска: %d", VERSION, (int)esp_reset_reason());
    report_boot();

    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        err = nvs_flash_init();
    }
    if (err != ESP_OK)
        fatal_restart("nvs_flash_init");
    if (esp_event_loop_create_default() != ESP_OK)
        fatal_restart("esp_event_loop_create_default");

    led_init(CONFIG_WS_GPIO_LED_DATA);
    led_init(CONFIG_WS_GPIO_LED_TRX);

    if (ws_sensors_init() != ESP_OK)
        fatal_restart("ws_sensors_init");
    if (xTaskCreate(measure_task, "measure", 4096, NULL, 5, NULL) != pdPASS)
        fatal_restart("создание задачи измерений");

    bool net_ok = true;
    err = ws_net_start();
    if (err == ESP_ERR_INVALID_ARG)
        net_ok = false;                               /* не задан SSID: работаем без сети и без перезагрузок по её поводу */
    else if (err != ESP_OK)
        fatal_restart("ws_net_start");

    esp_task_wdt_add(NULL);
    unsigned tick = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10000));
        esp_task_wdt_reset();
        tick++;
        if (!net_ok)
            continue;

        ws_net_housekeeping();

        uint32_t heap = esp_get_free_heap_size();
        if (heap < 16000)
            fatal_restart("мало свободной памяти");

        uint32_t offline = ws_net_offline_s();
        if (CONFIG_WS_MAX_WIFI_OFFLINE_S && offline > CONFIG_WS_MAX_WIFI_OFFLINE_S)
            fatal_restart("Wi-Fi недоступен слишком долго");
        uint32_t since = ws_net_since_send_s();
        if (CONFIG_WS_MAX_NO_SEND_S && since > CONFIG_WS_MAX_NO_SEND_S)
            fatal_restart("давно не уходят данные");

        if (tick % 360 == 0) {                        /* раз в час - сводка на сервер */
            ws_net_stats_t st;
            ws_net_get_stats(&st);
            RLOGI("status", "работает %u ч, Wi-Fi %d дБм, пакетов отправлено %u, потеряно %u, соединений %u, свободно %u байт (мин. %u)",
                  (unsigned)(esp_timer_get_time() / 3600000000LL), ws_net_rssi(), (unsigned)st.sent, (unsigned)st.dropped,
                  (unsigned)st.connects, (unsigned)heap, (unsigned)esp_get_minimum_free_heap_size());
        }
        if (tick % 6 == 0)
            ESP_LOGI(TAG, "статус: Wi-Fi %s, время %s, без отправки %u с, свободно %u байт (мин. %u)",
                     ws_net_wifi_connected() ? "есть" : "нет", ws_net_time_valid() ? "верно" : "не синхронизировано",
                     (unsigned)since, (unsigned)heap, (unsigned)esp_get_minimum_free_heap_size());
    }
}
