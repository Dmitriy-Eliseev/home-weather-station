/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_core.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

#include "ws_core.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/* ------------------------------------------------------------------ */
/* CRC                                                                 */
/* ------------------------------------------------------------------ */

uint32_t ws_crc32(const uint8_t *data, size_t len)
{
    /* Побитовая версия: пакет всего 28 байт, таблица и её инициализация не нужны */
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        c ^= data[i];
        for (int k = 0; k < 8; k++)
            c = (c & 1u) ? (c >> 1) ^ 0xEDB88320u : (c >> 1);
    }
    return ~c;
}

uint8_t ws_crc8_dallas(const uint8_t *data, size_t len)
{
    uint8_t crc = 0;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int k = 0; k < 8; k++)
            crc = (crc & 1u) ? (uint8_t)((crc >> 1) ^ 0x8C) : (uint8_t)(crc >> 1);
    }
    return crc;
}

uint8_t ws_crc8_htu21d(const uint8_t *data, size_t len)
{
    uint8_t crc = 0;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int k = 0; k < 8; k++)
            crc = (crc & 0x80u) ? (uint8_t)((crc << 1) ^ 0x31) : (uint8_t)(crc << 1);
    }
    return crc;
}

/* ------------------------------------------------------------------ */
/* Пакет                                                               */
/* ------------------------------------------------------------------ */

static void put_le32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint32_t get_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

void ws_packet_encode(const ws_reading_t *r, uint8_t out[WS_PACKET_SIZE])
{
    uint64_t t = (uint64_t)r->ts;
    for (int i = 0; i < 8; i++)
        out[i] = (uint8_t)(t >> (8 * i));

    for (int i = 0; i < WS_V_COUNT; i++) {
        uint32_t bits;
        memcpy(&bits, &r->v[i], sizeof bits);       /* IEEE-754 binary32, как у сервера */
        put_le32(out + 8 + 4 * i, bits);
    }
    put_le32(out + 28, ws_crc32(out, 28));
}

bool ws_packet_decode(const uint8_t in[WS_PACKET_SIZE], ws_reading_t *r)
{
    if (ws_crc32(in, 28) != get_le32(in + 28))
        return false;
    uint64_t t = 0;
    for (int i = 0; i < 8; i++)
        t |= (uint64_t)in[i] << (8 * i);
    r->ts = (int64_t)t;
    for (int i = 0; i < WS_V_COUNT; i++) {
        uint32_t bits = get_le32(in + 8 + 4 * i);
        memcpy(&r->v[i], &bits, sizeof bits);
    }
    return true;
}

/* ------------------------------------------------------------------ */
/* Усреднение, время, паузы                                            */
/* ------------------------------------------------------------------ */

bool ws_trimmed_mean(const float *x, size_t n, size_t min_valid, float *out)
{
    double sum = 0.0;
    double mn = 0.0, mx = 0.0;
    size_t valid = 0;

    for (size_t i = 0; i < n; i++) {
        if (!isfinite(x[i]))
            continue;
        double v = x[i];
        if (valid == 0) {
            mn = mx = v;
        } else {
            if (v < mn) mn = v;
            if (v > mx) mx = v;
        }
        sum += v;
        valid++;
    }

    size_t need = min_valid < 3 ? 3 : min_valid;
    if (valid < need)
        return false;

    *out = (float)((sum - mn - mx) / (double)(valid - 2));
    return true;
}

bool ws_time_valid(int64_t t, int64_t min_valid)
{
    return t >= min_valid;
}

uint32_t ws_backoff_ms(uint32_t attempt, uint32_t base_ms, uint32_t cap_ms)
{
    uint64_t v = base_ms;
    for (uint32_t i = 0; i < attempt && v < cap_ms; i++)
        v *= 2;
    return v > cap_ms ? cap_ms : (uint32_t)v;
}

bool ws_spike_accept(ws_spike_t *st, float v, float max_step, unsigned max_rejects)
{
    if (!st->have || fabsf(v - st->last) <= max_step || st->rejected >= max_rejects) {
        st->last = v;
        st->have = true;
        st->rejected = 0;
        return true;
    }
    st->rejected++;
    return false;
}

/* ------------------------------------------------------------------ */
/* DS18B20                                                             */
/* ------------------------------------------------------------------ */

uint8_t ws_ds18b20_cfg_byte(uint8_t bits)
{
    if (bits <= 9)  return 0x1F;
    if (bits == 10) return 0x3F;
    if (bits == 11) return 0x5F;
    return 0x7F;
}

uint16_t ws_ds18b20_conv_ms(uint8_t bits)
{
    if (bits <= 9)  return 94;
    if (bits == 10) return 188;
    if (bits == 11) return 375;
    return 750;
}

bool ws_ds18b20_decode(const uint8_t sp[9], uint8_t bits, float *t_c)
{
    bool all0 = true, allf = true;
    for (int i = 0; i < 9; i++) {
        if (sp[i] != 0x00) all0 = false;
        if (sp[i] != 0xFF) allf = false;
    }
    if (all0 || allf)                       /* нет датчика / линия «залипла» */
        return false;
    if (ws_crc8_dallas(sp, 8) != sp[8])
        return false;

    int16_t raw = (int16_t)(((uint16_t)sp[1] << 8) | sp[0]);
    if (raw == 0x0550)                      /* ровно 85.0 °C - значение после включения/сброса датчика */
        return false;

    if (bits <= 9)       raw &= ~0x7;       /* младшие биты при малой разрядности не определены */
    else if (bits == 10) raw &= ~0x3;
    else if (bits == 11) raw &= ~0x1;

    float t = (float)raw / 16.0f;
    if (t < -55.0f || t > 125.0f)
        return false;
    *t_c = t;
    return true;
}

/* ------------------------------------------------------------------ */
/* BMP280 (формулы из даташита Bosch, 32-битная для T, 64-битная для P) */
/* ------------------------------------------------------------------ */

static uint16_t u16le(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
static int16_t  s16le(const uint8_t *p) { return (int16_t)u16le(p); }

void ws_bmp280_calib_parse(const uint8_t b[24], ws_bmp280_calib_t *c)
{
    c->T1 = u16le(b + 0);  c->T2 = s16le(b + 2);  c->T3 = s16le(b + 4);
    c->P1 = u16le(b + 6);  c->P2 = s16le(b + 8);  c->P3 = s16le(b + 10);
    c->P4 = s16le(b + 12); c->P5 = s16le(b + 14); c->P6 = s16le(b + 16);
    c->P7 = s16le(b + 18); c->P8 = s16le(b + 20); c->P9 = s16le(b + 22);
}

bool ws_bmp280_calib_plausible(const ws_bmp280_calib_t *c)
{
    return c->T1 != 0 && c->T1 != 0xFFFF && c->P1 != 0 && c->P1 != 0xFFFF;
}

int32_t ws_bmp280_comp_t(const ws_bmp280_calib_t *c, int32_t adc_t, int32_t *t_fine)
{
    int32_t var1 = (((adc_t >> 3) - ((int32_t)c->T1 << 1)) * (int32_t)c->T2) >> 11;
    int32_t d    = (adc_t >> 4) - (int32_t)c->T1;
    int32_t var2 = (((d * d) >> 12) * (int32_t)c->T3) >> 14;
    *t_fine = var1 + var2;
    return (*t_fine * 5 + 128) >> 8;
}

uint32_t ws_bmp280_comp_p(const ws_bmp280_calib_t *c, int32_t adc_p, int32_t t_fine)
{
    int64_t var1 = (int64_t)t_fine - 128000;
    int64_t var2 = var1 * var1 * (int64_t)c->P6;
    var2 += (var1 * (int64_t)c->P5) * 131072;            /* << 17, умножением: сдвиг отрицательного - UB */
    var2 += (int64_t)c->P4 * 34359738368LL;               /* << 35 */
    var1 = ((var1 * var1 * (int64_t)c->P3) >> 8) + ((var1 * (int64_t)c->P2) * 4096);
    var1 = (((((int64_t)1) << 47) + var1) * (int64_t)c->P1) >> 33;
    if (var1 == 0)
        return 0;
    int64_t p = 1048576 - adc_p;
    p = (((p * 2147483648LL) - var2) * 3125) / var1;     /* p << 31 */
    var1 = ((int64_t)c->P9 * (p >> 13) * (p >> 13)) >> 25;
    var2 = ((int64_t)c->P8 * p) >> 19;
    p = ((p + var1 + var2) >> 8) + (int64_t)c->P7 * 16;
    return (uint32_t)p;
}

/* ------------------------------------------------------------------ */
/* HTU21D                                                              */
/* ------------------------------------------------------------------ */

bool ws_htu21d_decode(const uint8_t b[3], bool humidity, uint16_t *raw)
{
    if (ws_crc8_htu21d(b, 2) != b[2])
        return false;
    bool is_humidity = (b[1] & 0x02) != 0;     /* бит 1 статуса: 0 = температура, 1 = влажность */
    if (is_humidity != humidity)
        return false;
    *raw = (uint16_t)(((uint16_t)b[0] << 8) | (b[1] & 0xFC));
    return true;
}

float ws_htu21d_temp_c(uint16_t raw)
{
    return -46.85f + 175.72f * (float)raw / 65536.0f;
}

float ws_htu21d_rh(uint16_t raw)
{
    return -6.0f + 125.0f * (float)raw / 65536.0f;
}

float ws_htu21d_rh_temp_comp(float rh, float t_c)
{
    return rh + (25.0f - t_c) * -0.15f;
}

/* ------------------------------------------------------------------ */
/* Служебные сообщения                                                 */
/* ------------------------------------------------------------------ */

/* Длина строки не больше max байт, обрезанной так, чтобы не разорвать символ UTF-8 */
static size_t utf8_fit(const char *s, size_t max)
{
    size_t n = strlen(s);
    if (n <= max)
        return n;
    while (max > 0 && ((unsigned char)s[max] & 0xC0) == 0x80)   /* s[max] - продолжение символа: отступаем к его началу */
        max--;
    return max;
}

void ws_rlog_msg_set(ws_rlog_msg_t *m, int64_t ts, uint32_t up_s, char level, const char *tag, const char *text)
{
    memset(m, 0, sizeof *m);
    m->ts = ts;
    m->up_s = up_s;
    m->level = (level == 'E' || level == 'W' || level == 'I') ? level : 'I';

    size_t k = 0;
    for (const char *p = tag ? tag : ""; *p && k < WS_RLOG_TAG - 1; p++) {
        char ch = *p;
        int ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-';
        m->tag[k++] = ok ? ch : '_';
    }
    if (k == 0)
        m->tag[k++] = '-';
    m->tag[k] = '\0';

    if (!text)
        text = "";
    size_t n = utf8_fit(text, WS_RLOG_TEXT - 1);
    for (size_t i = 0; i < n; i++) {
        unsigned char ch = (unsigned char)text[i];
        m->text[i] = (ch < 0x20 || ch == 0x7F) ? ' ' : (char)ch;   /* табуляция и перевод строки - разделители протокола */
    }
    m->text[n] = '\0';
}

size_t ws_rlog_format(const ws_rlog_msg_t *m, char *out, size_t cap)
{
    if (cap < 2)
        return 0;
    int n = snprintf(out, cap, "%lld\t%u\t%c\t%s\t%s\n", (long long)m->ts, (unsigned)m->up_s, m->level, m->tag, m->text);
    if (n < 0)
        return 0;
    if ((size_t)n >= cap) {                 /* не поместилось (cap слишком мал): конец строки всё равно должен быть */
        out[cap - 2] = '\n';
        out[cap - 1] = '\0';
        return cap - 1;
    }
    return (size_t)n;
}

void ws_rlog_ring_init(ws_rlog_ring_t *r, ws_rlog_msg_t *slots, size_t cap)
{
    r->slots = slots;
    r->cap = cap;
    r->head = r->count = 0;
    r->dropped = 0;
}

void ws_rlog_ring_push(ws_rlog_ring_t *r, const ws_rlog_msg_t *m)
{
    if (r->count == r->cap) {               /* переполнение: теряем самое старое */
        r->head = (r->head + 1) % r->cap;
        r->count--;
        r->dropped++;
    }
    r->slots[(r->head + r->count) % r->cap] = *m;
    r->count++;
}

bool ws_rlog_ring_peek(const ws_rlog_ring_t *r, ws_rlog_msg_t *m)
{
    if (r->count == 0)
        return false;
    *m = r->slots[r->head];
    return true;
}

void ws_rlog_ring_pop(ws_rlog_ring_t *r)
{
    if (r->count == 0)
        return;
    r->head = (r->head + 1) % r->cap;
    r->count--;
}

uint32_t ws_rlog_ring_take_dropped(ws_rlog_ring_t *r)
{
    uint32_t d = r->dropped;
    r->dropped = 0;
    return d;
}
