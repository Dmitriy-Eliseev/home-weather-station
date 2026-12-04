/*
 * Program:   esp32-s2_weather-station_v3
 * File:      ws_ds18b20.c
 * Created:   2026-11-13
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

/*
 * DS18B20 по 1-Wire, программная реализация.
 * Отличия от старого драйвера:
 *  - критическая секция (запрет прерываний) только на сами тайминговые окна (до ~60 мкс),
 *    а не на весь сброс (около 1 мс) - Wi-Fi не страдает;
 *  - одно преобразование на замер, ожидание через vTaskDelay, а не busy-wait;
 *  - читается весь scratchpad и проверяется CRC8, значение 85 °C (после сброса) отбраковывается;
 *  - регистр конфигурации проверяется при каждом чтении и восстанавливается после сбоя питания датчика.
 */
#include "ws_ds18b20.h"

#include "driver/gpio.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "ws_core.h"
#include "ws_rlog.h"

#define CMD_SKIP_ROM   0xCC
#define CMD_READ_ROM   0x33
#define CMD_CONVERT    0x44
#define CMD_READ_SP    0xBE
#define CMD_WRITE_SP   0x4E

static const char *TAG = "ds18b20";

static int s_pin = -1;
static uint8_t s_bits = 12;
static int64_t s_start_us;
static bool s_started;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;

static inline void bus_low(void)     { gpio_set_level(s_pin, 0); }
static inline void bus_release(void) { gpio_set_level(s_pin, 1); }   /* открытый сток: 1 = отпустить линию */

static bool bus_reset(void)
{
    bus_low();
    esp_rom_delay_us(480);
    bus_release();
    portENTER_CRITICAL(&s_mux);
    esp_rom_delay_us(70);
    int level = gpio_get_level(s_pin);
    portEXIT_CRITICAL(&s_mux);
    esp_rom_delay_us(410);
    return level == 0;                                   /* датчик подтянул линию вниз - присутствует */
}

static void write_bit(int bit)
{
    portENTER_CRITICAL(&s_mux);
    bus_low();
    esp_rom_delay_us(bit ? 6 : 60);
    bus_release();
    portEXIT_CRITICAL(&s_mux);
    esp_rom_delay_us(bit ? 64 : 10);
}

static int read_bit(void)
{
    portENTER_CRITICAL(&s_mux);
    bus_low();
    esp_rom_delay_us(3);
    bus_release();
    esp_rom_delay_us(9);
    int level = gpio_get_level(s_pin);
    portEXIT_CRITICAL(&s_mux);
    esp_rom_delay_us(55);
    return level;
}

static void write_byte(uint8_t b)
{
    for (int i = 0; i < 8; i++)
        write_bit((b >> i) & 1);
}

static uint8_t read_byte(void)
{
    uint8_t b = 0;
    for (int i = 0; i < 8; i++)
        b |= (uint8_t)(read_bit() << i);
    return b;
}

static esp_err_t read_scratchpad(uint8_t sp[9])
{
    if (!bus_reset())
        return ESP_ERR_NOT_FOUND;
    write_byte(CMD_SKIP_ROM);
    write_byte(CMD_READ_SP);
    for (int i = 0; i < 9; i++)
        sp[i] = read_byte();
    bus_reset();                                         /* прервать выдачу, если что-то осталось */
    return ESP_OK;
}

static esp_err_t write_config(void)
{
    uint8_t sp[9];
    esp_err_t err = read_scratchpad(sp);
    if (err != ESP_OK)
        return err;
    if (ws_crc8_dallas(sp, 8) != sp[8])
        return ESP_ERR_INVALID_CRC;

    if (!bus_reset())
        return ESP_ERR_NOT_FOUND;
    write_byte(CMD_SKIP_ROM);
    write_byte(CMD_WRITE_SP);
    write_byte(sp[2]);                                   /* пороги тревоги оставляем как были */
    write_byte(sp[3]);
    write_byte(ws_ds18b20_cfg_byte(s_bits));
    bus_reset();                                         /* в EEPROM не пишем: хватает scratchpad, ресурс EEPROM ограничен */
    return ESP_OK;
}

esp_err_t ws_ds18b20_init(int gpio, uint8_t bits)
{
    s_started = false;
    s_pin = gpio;
    s_bits = bits;

    gpio_config_t io = {
        .pin_bit_mask = 1ULL << gpio,
        .mode = GPIO_MODE_INPUT_OUTPUT_OD,
        .pull_up_en = GPIO_PULLUP_ENABLE,                /* слабая подтяжка про запас; нужен внешний резистор 4.7 кОм к 3.3 В */
    };
    esp_err_t err = gpio_config(&io);
    if (err != ESP_OK)
        return err;
    bus_release();

    if (!bus_reset()) {
        RLOGW_EVERY(1800, TAG, "DS18B20 не отвечает на GPIO%d (нет питания датчика, подтяжки 4.7 кОм или обрыв)", gpio);
        return ESP_ERR_NOT_FOUND;
    }

    /* Один датчик на линии: читаем его ROM, проверяем CRC и семейство (0x28 = DS18B20) */
    uint8_t rom[8];
    write_byte(CMD_READ_ROM);
    for (int i = 0; i < 8; i++)
        rom[i] = read_byte();
    if (ws_crc8_dallas(rom, 7) != rom[7]) {
        RLOGW_EVERY(1800, TAG, "DS18B20: ROM не прошёл CRC (на линии несколько датчиков или помехи)");
        return ESP_ERR_INVALID_CRC;
    }
    if (rom[0] != 0x28) {
        RLOGW_EVERY(1800, TAG, "DS18B20: семейство датчика 0x%02X, ожидался 0x28", rom[0]);
        return ESP_ERR_NOT_SUPPORTED;
    }

    err = write_config();
    if (err != ESP_OK)
        return err;

    RLOGI(TAG, "DS18B20 готов: ROM %02X%02X%02X%02X%02X%02X%02X%02X, %u бит",
             rom[0], rom[1], rom[2], rom[3], rom[4], rom[5], rom[6], rom[7], (unsigned)bits);
    return ESP_OK;
}

esp_err_t ws_ds18b20_start(void)
{
    s_started = false;
    if (s_pin < 0)
        return ESP_ERR_INVALID_STATE;
    if (!bus_reset())
        return ESP_ERR_NOT_FOUND;
    write_byte(CMD_SKIP_ROM);
    write_byte(CMD_CONVERT);
    s_start_us = esp_timer_get_time();
    s_started = true;
    return ESP_OK;
}

esp_err_t ws_ds18b20_finish(float *t_c)
{
    if (!s_started)
        return ESP_ERR_INVALID_STATE;
    s_started = false;

    /* Пока преобразование идёт, датчик отвечает на чтение бита нулём, по готовности - единицей */
    const int64_t deadline = s_start_us + ((int64_t)ws_ds18b20_conv_ms(s_bits) + 150) * 1000;
    while (!read_bit()) {
        if (esp_timer_get_time() > deadline)
            return ESP_ERR_TIMEOUT;
        vTaskDelay(1);
    }

    /* Настоящее преобразование занимает почти всё расчётное время. Если датчик «готов» слишком рано,
     * он не принял команду запуска и отдаёт старое значение - такой замер отбрасываем. */
    if (esp_timer_get_time() - s_start_us < (int64_t)ws_ds18b20_conv_ms(s_bits) * 1000 * 8 / 10) {
        RLOGW_EVERY(600, TAG, "DS18B20: преобразование не выполнялось (датчик «готов» слишком рано), замер отброшен");
        return ESP_ERR_INVALID_RESPONSE;
    }

    uint8_t sp[9];
    esp_err_t err = read_scratchpad(sp);
    if (err != ESP_OK)
        return err;

    if (ws_crc8_dallas(sp, 8) == sp[8] && sp[4] != ws_ds18b20_cfg_byte(s_bits)) {
        RLOGW_EVERY(600, TAG, "DS18B20: регистр конфигурации сбросился (0x%02X), вероятно просело питание датчика; восстановлено", sp[4]);
        write_config();
        return ESP_ERR_INVALID_STATE;                    /* этот замер потерян, следующий будет в нужной разрядности */
    }

    return ws_ds18b20_decode(sp, s_bits, t_c) ? ESP_OK : ESP_ERR_INVALID_RESPONSE;
}
