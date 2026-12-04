/*
 * Program:   esp32-s2_weather-station_v3
 * File:      test_core.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/* Хост-тесты чистой логики прошивки. Сборка и запуск: make -C test */
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <zlib.h>

#include "ws_core.h"

static int fails, checks;

#define CHECK(cond) do { checks++; if (!(cond)) { fails++; printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); } } while (0)
#define NEAR(a, b, eps) CHECK(fabs((double)(a) - (double)(b)) <= (eps))

static void test_crc32(void)
{
    uint8_t buf[28];
    for (int round = 0; round < 1000; round++) {
        for (int i = 0; i < 28; i++) buf[i] = (uint8_t)((i * 31 + round * 7 + (round >> 3)) ^ (round * 13));
        CHECK(ws_crc32(buf, 28) == (uint32_t)crc32(0L, buf, 28));
    }
    CHECK(ws_crc32((const uint8_t *)"123456789", 9) == 0xCBF43926u);   /* стандартный контрольный вектор */
}

static void test_packet(void)
{
    ws_reading_t r = { .ts = 1790000000LL, .v = { -12.34f, 745.67f, 55.5f, 22.25f, 23.0f } };
    uint8_t p[WS_PACKET_SIZE];
    ws_packet_encode(&r, p);

    /* Ручная проверка формата: int64 LE */
    CHECK(p[0] == (1790000000LL & 0xFF) && p[4] == ((1790000000LL >> 32) & 0xFF) && p[7] == 0);
    /* CRC - как у zlib, как проверяет сервер */
    uint32_t c; memcpy(&c, p + 28, 4);
    CHECK(c == (uint32_t)crc32(0L, p, 28));
    /* float в позициях 8, 12, 16, 20, 24 */
    float f; memcpy(&f, p + 12, 4); CHECK(f == 745.67f);

    ws_reading_t d; CHECK(ws_packet_decode(p, &d));
    CHECK(d.ts == r.ts);
    for (int i = 0; i < WS_V_COUNT; i++) CHECK(d.v[i] == r.v[i]);

    p[10] ^= 1; CHECK(!ws_packet_decode(p, &d));      /* порча данных ловится */

    /* NAN проходит сквозь пакет */
    r.v[2] = NAN; ws_packet_encode(&r, p);
    CHECK(ws_packet_decode(p, &d) && isnan(d.v[2]));
}

static void test_mean(void)
{
    float out = 0;
    float a[5] = { 1, 2, 3, 4, 100 };
    CHECK(ws_trimmed_mean(a, 5, 3, &out)); NEAR(out, 3.0, 1e-6);            /* (2+3+4)/3 */

    float b[30]; for (int i = 0; i < 30; i++) b[i] = 20.0f;
    b[3] = -127.0f; b[9] = 85.0f;
    CHECK(ws_trimmed_mean(b, 30, 10, &out)); NEAR(out, 20.0, 1e-5);          /* выбросы отброшены */

    float c[30]; for (int i = 0; i < 30; i++) c[i] = (i % 2) ? NAN : (float)i;
    CHECK(ws_trimmed_mean(c, 30, 10, &out));                                 /* 15 валидных */
    CHECK(!ws_trimmed_mean(c, 30, 16, &out));                                /* а нужно 16 */

    float d[30]; for (int i = 0; i < 30; i++) d[i] = NAN;
    CHECK(!ws_trimmed_mean(d, 30, 1, &out));                                 /* все NAN */
    d[0] = 1; d[1] = 2;
    CHECK(!ws_trimmed_mean(d, 30, 1, &out));                                 /* всего 2 - меньше 3 */
    d[2] = 3; CHECK(ws_trimmed_mean(d, 30, 1, &out)); NEAR(out, 2.0, 1e-6);
    float e[4] = { INFINITY, 1, 2, 3 };
    CHECK(ws_trimmed_mean(e, 4, 3, &out)); NEAR(out, 2.0, 1e-6);             /* бесконечность пропущена */
    CHECK(!ws_trimmed_mean(e, 0, 3, &out));
}

static void test_time_backoff(void)
{
    CHECK(!ws_time_valid(0, 1767225600));
    CHECK(!ws_time_valid(86400, 1767225600));
    CHECK(ws_time_valid(1790000000, 1767225600));
    CHECK(ws_time_valid(1767225600, 1767225600));

    CHECK(ws_backoff_ms(0, 1000, 30000) == 1000);
    CHECK(ws_backoff_ms(1, 1000, 30000) == 2000);
    CHECK(ws_backoff_ms(4, 1000, 30000) == 16000);
    CHECK(ws_backoff_ms(5, 1000, 30000) == 30000);
    CHECK(ws_backoff_ms(1000000, 1000, 30000) == 30000);
    CHECK(ws_backoff_ms(3, 0, 30000) == 0);
}

static void test_crc8(void)
{
    /* HTU21D, примеры из даташита: 0xDC -> 0x79, 0x683A -> 0x7C, 0x4E85 -> 0x6B */
    uint8_t a[] = { 0xDC }; CHECK(ws_crc8_htu21d(a, 1) == 0x79);
    uint8_t b[] = { 0x68, 0x3A }; CHECK(ws_crc8_htu21d(b, 2) == 0x7C);
    uint8_t c[] = { 0x4E, 0x85 }; CHECK(ws_crc8_htu21d(c, 2) == 0x6B);
    /* Dallas: 02 1C B8 01 00 00 00 -> A2 (пример из AN27), ROM 28 FF 4B 46 33 16 03 -> проверим цикл */
    uint8_t d[] = { 0x02, 0x1C, 0xB8, 0x01, 0x00, 0x00, 0x00 };
    CHECK(ws_crc8_dallas(d, 7) == 0xA2);
    uint8_t e[] = { 0x28, 0xFF, 0x4B, 0x46, 0x33, 0x16, 0x03, 0 };
    e[7] = ws_crc8_dallas(e, 7);
    CHECK(ws_crc8_dallas(e, 8) == 0);                  /* CRC от данных вместе с CRC = 0 */
}

static void make_sp(uint8_t sp[9], uint8_t lsb, uint8_t msb, uint8_t cfg)
{
    sp[0] = lsb; sp[1] = msb; sp[2] = 0x4B; sp[3] = 0x46; sp[4] = cfg; sp[5] = 0xFF; sp[6] = 0x0C; sp[7] = 0x10;
    sp[8] = ws_crc8_dallas(sp, 8);
}

static void test_ds18b20(void)
{
    uint8_t sp[9]; float t = 0;
    /* Примеры из даташита (12 бит): 0x07D0 = +125, 0x0191 = +25.0625, 0xFF5E = -10.125, 0xFC90 = -55 */
    make_sp(sp, 0xD0, 0x07, 0x7F); CHECK(ws_ds18b20_decode(sp, 12, &t)); NEAR(t, 125.0, 1e-6);
    make_sp(sp, 0x91, 0x01, 0x7F); CHECK(ws_ds18b20_decode(sp, 12, &t)); NEAR(t, 25.0625, 1e-6);
    make_sp(sp, 0x5E, 0xFF, 0x7F); CHECK(ws_ds18b20_decode(sp, 12, &t)); NEAR(t, -10.125, 1e-6);
    make_sp(sp, 0x90, 0xFC, 0x7F); CHECK(ws_ds18b20_decode(sp, 12, &t)); NEAR(t, -55.0, 1e-6);
    /* 11 бит: младший бит не определён и игнорируется: 0x0191 -> 0x0190 = 25.0 */
    make_sp(sp, 0x91, 0x01, 0x5F); CHECK(ws_ds18b20_decode(sp, 11, &t)); NEAR(t, 25.0, 1e-6);
    /* 85 °C после сброса отбраковывается */
    make_sp(sp, 0x50, 0x05, 0x7F); CHECK(!ws_ds18b20_decode(sp, 12, &t));
    /* Ошибка CRC */
    make_sp(sp, 0x91, 0x01, 0x7F); sp[0] ^= 0x04; CHECK(!ws_ds18b20_decode(sp, 12, &t));
    /* Линия «0» и «1» (датчика нет / короткое замыкание) */
    memset(sp, 0, 9); CHECK(!ws_ds18b20_decode(sp, 12, &t));
    memset(sp, 0xFF, 9); CHECK(!ws_ds18b20_decode(sp, 12, &t));

    CHECK(ws_ds18b20_cfg_byte(9) == 0x1F && ws_ds18b20_cfg_byte(10) == 0x3F &&
          ws_ds18b20_cfg_byte(11) == 0x5F && ws_ds18b20_cfg_byte(12) == 0x7F);
    CHECK(ws_ds18b20_conv_ms(9) == 94 && ws_ds18b20_conv_ms(12) == 750);
}

static void test_bmp280(void)
{
    /* Пример из даташита Bosch BMP280: коэффициенты, adc_T = 519888, adc_P = 415148 -> 25.08 °C и 100653.27 Па */
    ws_bmp280_calib_t c = { .T1 = 27504, .T2 = 26435, .T3 = -1000,
                            .P1 = 36477, .P2 = -10685, .P3 = 3024, .P4 = 2855, .P5 = 140,
                            .P6 = -7, .P7 = 15500, .P8 = -14600, .P9 = 6000 };
    int32_t tf;
    int32_t t = ws_bmp280_comp_t(&c, 519888, &tf);
    CHECK(t == 2508);
    uint32_t p = ws_bmp280_comp_p(&c, 415148, tf);
    NEAR(p / 256.0, 100653.27, 0.05);   /* даташит: 100653.27 Па; расхождение 0.012 Па - в пределах округления примера */

    /* Разбор регистров: те же коэффициенты в little-endian */
    uint8_t raw[24] = {
        27504 & 0xFF, 27504 >> 8, 26435 & 0xFF, 26435 >> 8, (uint8_t)(-1000 & 0xFF), (uint8_t)((-1000 >> 8) & 0xFF),
        36477 & 0xFF, 36477 >> 8, (uint8_t)(-10685 & 0xFF), (uint8_t)((-10685 >> 8) & 0xFF), 3024 & 0xFF, 3024 >> 8,
        2855 & 0xFF, 2855 >> 8, 140, 0, (uint8_t)(-7 & 0xFF), (uint8_t)((-7 >> 8) & 0xFF), 15500 & 0xFF, 15500 >> 8,
        (uint8_t)(-14600 & 0xFF), (uint8_t)((-14600 >> 8) & 0xFF), 6000 & 0xFF, 6000 >> 8 };
    ws_bmp280_calib_t d; ws_bmp280_calib_parse(raw, &d);
    CHECK(memcmp(&c, &d, sizeof c) == 0);
    CHECK(ws_bmp280_calib_plausible(&d));
    memset(raw, 0, sizeof raw); ws_bmp280_calib_parse(raw, &d); CHECK(!ws_bmp280_calib_plausible(&d));
    memset(raw, 0xFF, sizeof raw); ws_bmp280_calib_parse(raw, &d); CHECK(!ws_bmp280_calib_plausible(&d));

    /* Пустые коэффициенты не приводят к делению на ноль */
    ws_bmp280_calib_t z; memset(&z, 0, sizeof z);
    CHECK(ws_bmp280_comp_p(&z, 415148, 100000) == 0);
}

static void test_htu21d(void)
{
    uint16_t raw;
    /* Температура: 0x683A -> (0x6838) = 24.69 °C по формуле даташита; бит статуса = 0 */
    uint8_t t[3] = { 0x68, 0x3A & 0xFD, 0 }; /* младшие биты: бит1 = 0 (температура) */
    t[1] = 0x38; t[2] = ws_crc8_htu21d(t, 2);
    CHECK(ws_htu21d_decode(t, false, &raw)); CHECK(raw == 0x6838);
    NEAR(ws_htu21d_temp_c(raw), -46.85 + 175.72 * 0x6838 / 65536.0, 1e-3);
    CHECK(!ws_htu21d_decode(t, true, &raw));            /* ответ температуры принят за влажность - отказ */
    /* Влажность: 0x4E85 -> бит 1 = 1 */
    uint8_t h[3] = { 0x4E, 0x82, 0 }; h[2] = ws_crc8_htu21d(h, 2);
    CHECK(ws_htu21d_decode(h, true, &raw)); CHECK(raw == 0x4E80);
    NEAR(ws_htu21d_rh(raw), -6.0 + 125.0 * 0x4E80 / 65536.0, 1e-3);
    /* Ошибка CRC */
    h[2] ^= 0x10; CHECK(!ws_htu21d_decode(h, true, &raw));

    NEAR(ws_htu21d_rh_temp_comp(50.0f, 25.0f), 50.0, 1e-6);
    NEAR(ws_htu21d_rh_temp_comp(50.0f, 5.0f), 47.0, 1e-5);
}

static void test_spike(void)
{
    ws_spike_t st = { 0 };
    CHECK(ws_spike_accept(&st, 10.0f, 2.0f, 3));       /* первое значение принимается */
    CHECK(ws_spike_accept(&st, 10.5f, 2.0f, 3));
    CHECK(!ws_spike_accept(&st, 15.5f, 2.0f, 3));      /* скачок на 5 градусов */
    CHECK(ws_spike_accept(&st, 10.6f, 2.0f, 3));       /* вернулось - счётчик сброшен */
    CHECK(!ws_spike_accept(&st, 20.0f, 2.0f, 3));
    CHECK(!ws_spike_accept(&st, 20.0f, 2.0f, 3));
    CHECK(!ws_spike_accept(&st, 20.0f, 2.0f, 3));
    CHECK(ws_spike_accept(&st, 20.0f, 2.0f, 3));       /* держится - это настоящее изменение */
    CHECK(ws_spike_accept(&st, 20.5f, 2.0f, 3));
}

static void test_rlog(void)
{
    ws_rlog_msg_t m; char line[400];

    ws_rlog_msg_set(&m, 1790000000, 123, 'W', "wifi/x y", "строка\tс\nуправляющими\x1b[0m");
    CHECK(strcmp(m.tag, "wifi_x_y") == 0 && m.level == 'W');
    for (const char *p = m.text; *p; p++) CHECK((unsigned char)*p >= 0x20 || (unsigned char)*p >= 0x80);
    size_t n = ws_rlog_format(&m, line, sizeof line);
    CHECK(n == strlen(line) && line[n - 1] == '\n');
    CHECK(strncmp(line, "1790000000\t123\tW\twifi_x_y\t", 26) == 0);
    int tabs = 0, nls = 0; for (size_t i = 0; i < n; i++) { tabs += line[i] == '\t'; nls += line[i] == '\n'; }
    CHECK(tabs == 4 && nls == 1);                    /* ровно 5 полей и один конец строки */

    ws_rlog_msg_set(&m, 0, 0, 'Z', NULL, NULL);     /* некорректные аргументы */
    CHECK(m.level == 'I' && strcmp(m.tag, "-") == 0 && m.text[0] == 0);

    /* Обрезка по границе символа UTF-8: 150 русских букв = 300 байт > 199 */
    char longtxt[400] = ""; for (int i = 0; i < 150; i++) strcat(longtxt, "ж");
    ws_rlog_msg_set(&m, 0, 0, 'I', "t", longtxt);
    size_t L = strlen(m.text);
    CHECK(L <= WS_RLOG_TEXT - 1 && L % 2 == 0);       /* целое число двухбайтовых букв */
    for (size_t i = 0; i < L; i += 2) CHECK((unsigned char)m.text[i] == 0xD0 && (unsigned char)m.text[i + 1] == 0xB6);

    /* Кольцо */
    ws_rlog_msg_t slots[3]; ws_rlog_ring_t r; ws_rlog_ring_init(&r, slots, 3);
    CHECK(!ws_rlog_ring_peek(&r, &m));
    for (int i = 1; i <= 5; i++) { char t[8]; snprintf(t, sizeof t, "m%d", i); ws_rlog_msg_set(&m, i, 0, 'I', "t", t); ws_rlog_ring_push(&r, &m); }
    CHECK(r.count == 3 && ws_rlog_ring_take_dropped(&r) == 2 && ws_rlog_ring_take_dropped(&r) == 0);
    CHECK(ws_rlog_ring_peek(&r, &m) && strcmp(m.text, "m3") == 0);   /* самые старые m1, m2 потеряны */
    ws_rlog_ring_pop(&r); CHECK(ws_rlog_ring_peek(&r, &m) && strcmp(m.text, "m4") == 0);
    ws_rlog_ring_pop(&r); ws_rlog_ring_pop(&r); CHECK(!ws_rlog_ring_peek(&r, &m)); ws_rlog_ring_pop(&r);
    ws_rlog_msg_set(&m, 9, 0, 'I', "t", "m9"); ws_rlog_ring_push(&r, &m);
    CHECK(ws_rlog_ring_peek(&r, &m) && strcmp(m.text, "m9") == 0);   /* после опустошения работает снова */
}

int main(void)
{
    test_crc32(); test_packet(); test_mean(); test_time_backoff();
    test_crc8(); test_ds18b20(); test_bmp280(); test_htu21d(); test_spike(); test_rlog();
    printf("%d проверок, %d ошибок\n", checks, fails);
    return fails ? 1 : 0;
}
