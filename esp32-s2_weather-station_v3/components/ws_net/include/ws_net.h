/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_net.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * ws_net - сеть станции: Wi-Fi с повторными подключениями, SNTP, отправка пакетов в weather-server.
 */
#pragma once

#include <stdint.h>
#include "esp_err.h"
#include "ws_core.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Запускает Wi-Fi, SNTP и задачу отправки. Требует nvs_flash_init() и esp_event_loop_create_default() до вызова
 * (esp_netif_init/создание STA делает сам). ESP_ERR_INVALID_ARG - не задан SSID (станция работает без сети). */
esp_err_t ws_net_start(void);

/* Передать результат окна усреднения. end_us = esp_timer_get_time() на момент окончания окна;
 * метка времени вычисляется при отправке (по настоящим часам минус возраст), поэтому
 * результат, полученный до синхронизации времени, не теряется. Предыдущий неотправленный результат заменяется. */
void ws_net_submit(const ws_reading_t *r, int64_t end_us);

/* Вызывать примерно раз в 10 секунд: следит за синхронизацией времени */
void ws_net_housekeeping(void);

bool     ws_net_wifi_connected(void);
uint32_t ws_net_offline_s(void);      /* сколько секунд нет Wi-Fi (0 - есть или сеть не запускалась) */
uint32_t ws_net_since_send_s(void);   /* сколько секунд прошло с последней успешной отправки (или с запуска) */
bool     ws_net_time_valid(void);

typedef struct {
    uint32_t sent;       /* пакетов данных отправлено */
    uint32_t dropped;    /* пакетов данных потеряно (устарели или заменены новыми) */
    uint32_t connects;   /* установлено соединений с сервером данных */
} ws_net_stats_t;

void ws_net_get_stats(ws_net_stats_t *st);
int  ws_net_rssi(void);   /* уровень сигнала Wi-Fi, дБм (0 - нет связи) */

#ifdef __cplusplus
}
#endif
