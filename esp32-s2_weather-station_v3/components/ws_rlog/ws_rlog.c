/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_rlog.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_rlog.h"

#include <stdarg.h>
#include <stdio.h>
#include <time.h>

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define RING_SLOTS 24

static ws_rlog_msg_t s_slots[RING_SLOTS];
static ws_rlog_ring_t s_ring;
static bool s_ready;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;

static void ensure_init(void)          /* вызывается под блокировкой */
{
    if (!s_ready) {
        ws_rlog_ring_init(&s_ring, s_slots, RING_SLOTS);
        s_ready = true;
    }
}

void ws_rlog(char level, const char *tag, const char *fmt, ...)
{
    char text[WS_RLOG_TEXT];
    va_list ap;

    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);

    int64_t now = (int64_t)time(NULL);
    int64_t ts = ws_time_valid(now, CONFIG_WS_MIN_VALID_TIME) ? now : 0;

    ws_rlog_msg_t m;
    ws_rlog_msg_set(&m, ts, (uint32_t)(esp_timer_get_time() / 1000000), level, tag, text);

    portENTER_CRITICAL(&s_mux);
    ensure_init();
    ws_rlog_ring_push(&s_ring, &m);
    portEXIT_CRITICAL(&s_mux);
}

bool ws_rlog_peek(ws_rlog_msg_t *m)
{
    portENTER_CRITICAL(&s_mux);
    ensure_init();
    bool ok = ws_rlog_ring_peek(&s_ring, m);
    portEXIT_CRITICAL(&s_mux);
    return ok;
}

void ws_rlog_pop(void)
{
    portENTER_CRITICAL(&s_mux);
    ensure_init();
    ws_rlog_ring_pop(&s_ring);
    portEXIT_CRITICAL(&s_mux);
}

uint32_t ws_rlog_take_dropped(void)
{
    portENTER_CRITICAL(&s_mux);
    ensure_init();
    uint32_t d = ws_rlog_ring_take_dropped(&s_ring);
    portEXIT_CRITICAL(&s_mux);
    return d;
}

bool ws_rlog_every(int64_t *last_us, int sec)
{
    int64_t now = esp_timer_get_time();
    if (*last_us != 0 && now - *last_us < (int64_t)sec * 1000000)
        return false;
    *last_us = now ? now : 1;
    return true;
}
