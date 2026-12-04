/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_core.h
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * ws_core - чистая логика прошивки (без ESP-IDF): формат пакета, CRC, усреднение,
 * пересчёт сырых показаний датчиков, расчёт пауз. Всё это проверяется
 * хост-тестами (test/), поэтому здесь нет ни одного вызова FreeRTOS/IDF.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ------------------------------------------------------------------ */
/* Пакет для weather-server (формат не менять: его разбирает сервер)   */
/* ------------------------------------------------------------------ */

#define WS_PACKET_SIZE 32

/* Порядок значений в пакете */
enum {
    WS_V_T_OUT = 0,   /* DS18B20: температура на улице, °C            */
    WS_V_PRESSURE,    /* BMP280: давление, мм рт. ст.                 */
    WS_V_HUMIDITY,    /* HTU21D: влажность, %                         */
    WS_V_T_BMP,       /* BMP280: температура, °C                      */
    WS_V_T_HTU,       /* HTU21D: температура, °C                      */
    WS_V_COUNT
};

typedef struct {
    int64_t ts;                 /* Unix time, конец окна усреднения */
    float   v[WS_V_COUNT];      /* NAN = датчик не дал значения      */
} ws_reading_t;

#define WS_HPA_TO_MMHG 0.75006156f

/* CRC32 (полином 0xEDB88320, как zlib crc32() и esp_crc32_le(0, ...)) */
uint32_t ws_crc32(const uint8_t *data, size_t len);

/* 32 байта little-endian: int64 ts, 5 x float, uint32 CRC32 по первым 28 байтам */
void ws_packet_encode(const ws_reading_t *r, uint8_t out[WS_PACKET_SIZE]);
/* Обратная операция (нужна тестам); false - CRC не сошлась */
bool ws_packet_decode(const uint8_t in[WS_PACKET_SIZE], ws_reading_t *r);

/* ------------------------------------------------------------------ */
/* Усреднение                                                          */
/* ------------------------------------------------------------------ */

/*
 * Среднее без одного минимального и одного максимального значения.
 * NAN и бесконечности пропускаются. Если подходящих значений меньше
 * max(min_valid, 3) - возвращает false (значение считается ненадёжным).
 */
bool ws_trimmed_mean(const float *x, size_t n, size_t min_valid, float *out);

/* ------------------------------------------------------------------ */
/* Время и паузы                                                       */
/* ------------------------------------------------------------------ */

/* Время считается настоящим, если оно не раньше min_valid (а не 1970 год после включения) */
bool ws_time_valid(int64_t t, int64_t min_valid);

/* Пауза перед попыткой номер attempt (0, 1, 2...): base, 2*base, 4*base ... не больше cap */
uint32_t ws_backoff_ms(uint32_t attempt, uint32_t base_ms, uint32_t cap_ms);

/* Фильтр скачков: температура за один шаг (2 с) не может измениться на max_step градусов.
 * state хранит последнее принятое значение и число подряд отклонённых. Возвращает true - значение принять.
 * После max_rejects отклонений подряд новое значение принимается (значит, изменилось по-настоящему). */
typedef struct { float last; unsigned rejected; bool have; } ws_spike_t;
bool ws_spike_accept(ws_spike_t *st, float v, float max_step, unsigned max_rejects);

/* ------------------------------------------------------------------ */
/* Пересчёт показаний датчиков                                         */
/* ------------------------------------------------------------------ */

uint8_t ws_crc8_dallas(const uint8_t *data, size_t len);  /* DS18B20 (1-Wire), poly 0x31 отражённый */
uint8_t ws_crc8_htu21d(const uint8_t *data, size_t len);  /* HTU21D, poly 0x131, init 0 */

/* DS18B20 */
uint8_t  ws_ds18b20_cfg_byte(uint8_t bits);        /* байт конфигурации для 9..12 бит */
uint16_t ws_ds18b20_conv_ms(uint8_t bits);         /* максимальное время преобразования */
/* Разбор 9 байт scratchpad: проверка CRC, отбраковка 85 °C (значение после сброса) и мусора */
bool     ws_ds18b20_decode(const uint8_t sp[9], uint8_t bits, float *t_c);

/* BMP280: калибровочные коэффициенты (регистры 0x88..0x9F, 24 байта) и компенсация по даташиту Bosch */
typedef struct {
    uint16_t T1; int16_t T2, T3;
    uint16_t P1; int16_t P2, P3, P4, P5, P6, P7, P8, P9;
} ws_bmp280_calib_t;

void     ws_bmp280_calib_parse(const uint8_t b[24], ws_bmp280_calib_t *c);
bool     ws_bmp280_calib_plausible(const ws_bmp280_calib_t *c);   /* отсечь «пустую» и «залипшую» память */
int32_t  ws_bmp280_comp_t(const ws_bmp280_calib_t *c, int32_t adc_t, int32_t *t_fine);  /* 0.01 °C */
uint32_t ws_bmp280_comp_p(const ws_bmp280_calib_t *c, int32_t adc_p, int32_t t_fine);   /* Па в формате Q24.8; 0 = ошибка */

/* HTU21D */
/* b[0..2] = MSB, LSB, CRC. Проверяет CRC и бит статуса (0 = температура, 1 = влажность). */
bool  ws_htu21d_decode(const uint8_t b[3], bool humidity, uint16_t *raw);
float ws_htu21d_temp_c(uint16_t raw);
float ws_htu21d_rh(uint16_t raw);
/* Поправка влажности на температуру по даташиту (коэффициент -0.15 %RH/°C от 25 °C) */
float ws_htu21d_rh_temp_comp(float rh, float t_c);

/* ------------------------------------------------------------------ */
/* Служебные сообщения для weather-log (порт 8752)                     */
/* ------------------------------------------------------------------ */

#define WS_RLOG_TEXT 200
#define WS_RLOG_TAG  12

typedef struct {
    int64_t  ts;                    /* время станции в момент события (0 - времени ещё нет) */
    uint32_t up_s;                  /* секунд с запуска */
    char     level;                 /* 'E', 'W', 'I' */
    char     tag[WS_RLOG_TAG];
    char     text[WS_RLOG_TEXT];
} ws_rlog_msg_t;

/* Заполняет сообщение: управляющие символы в тексте заменяются пробелами, метка приводится к [A-Za-z0-9_-],
 * слишком длинный текст обрезается по границе символа UTF-8 */
void   ws_rlog_msg_set(ws_rlog_msg_t *m, int64_t ts, uint32_t up_s, char level, const char *tag, const char *text);
/* Строка для отправки: "<ts>\t<uptime>\t<уровень>\t<метка>\t<текст>\n". Возвращает длину (без \0) */
size_t ws_rlog_format(const ws_rlog_msg_t *m, char *out, size_t cap);

/* Кольцевая очередь сообщений: при переполнении теряется самое старое, потери считаются */
typedef struct {
    ws_rlog_msg_t *slots;
    size_t cap, head, count;
    uint32_t dropped;
} ws_rlog_ring_t;

void     ws_rlog_ring_init(ws_rlog_ring_t *r, ws_rlog_msg_t *slots, size_t cap);
void     ws_rlog_ring_push(ws_rlog_ring_t *r, const ws_rlog_msg_t *m);
bool     ws_rlog_ring_peek(const ws_rlog_ring_t *r, ws_rlog_msg_t *m);
void     ws_rlog_ring_pop(ws_rlog_ring_t *r);
uint32_t ws_rlog_ring_take_dropped(ws_rlog_ring_t *r);   /* сколько потеряно с прошлого вызова */

#ifdef __cplusplus
}
#endif
