/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_rlog.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * ws_rlog - служебные сообщения станции для weather-log.
 *
 * RLOGE / RLOGW / RLOGI делают обычную запись в консоль (ESP_LOGx) и одновременно ставят сообщение
 * в небольшую очередь. Отправляет очередь задача в ws_net - только при подключённом Wi-Fi, без проверки
 * доставки. Если сообщений накопилось больше, чем помещается в очередь, теряются самые старые.
 * Вызывать можно из любой задачи и из обработчиков событий (но не из прерываний).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_log.h"
#include "ws_core.h"

#ifdef __cplusplus
extern "C" {
#endif

void ws_rlog(char level, const char *tag, const char *fmt, ...) __attribute__((format(printf, 3, 4)));

/* Для отправителя */
bool     ws_rlog_peek(ws_rlog_msg_t *m);
void     ws_rlog_pop(void);
uint32_t ws_rlog_take_dropped(void);

/* true не чаще раза в sec секунд для данной переменной *last_us (для повторяющихся сообщений) */
bool ws_rlog_every(int64_t *last_us, int sec);

#ifdef __cplusplus
}
#endif

#define RLOGE(tag, fmt, ...) do { ESP_LOGE(tag, fmt, ##__VA_ARGS__); ws_rlog('E', tag, fmt, ##__VA_ARGS__); } while (0)
#define RLOGW(tag, fmt, ...) do { ESP_LOGW(tag, fmt, ##__VA_ARGS__); ws_rlog('W', tag, fmt, ##__VA_ARGS__); } while (0)
#define RLOGI(tag, fmt, ...) do { ESP_LOGI(tag, fmt, ##__VA_ARGS__); ws_rlog('I', tag, fmt, ##__VA_ARGS__); } while (0)

/* То же, но на сервер уходит не чаще раза в sec секунд для данного места в коде (в консоль - всегда) */
#define RLOGW_EVERY(sec, tag, fmt, ...) do { \
        static int64_t _rl_last; \
        ESP_LOGW(tag, fmt, ##__VA_ARGS__); \
        if (ws_rlog_every(&_rl_last, (sec))) ws_rlog('W', tag, fmt, ##__VA_ARGS__); \
    } while (0)
