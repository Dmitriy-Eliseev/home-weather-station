# CMakeLists.txt - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

idf_component_register(SRCS "ws_i2c.c" "ws_bmp280.c" "ws_htu21d.c" "ws_ds18b20.c" "ws_sensors.c"
                       INCLUDE_DIRS "include"
                       REQUIRES ws_core ws_rlog
                       PRIV_REQUIRES driver esp_timer esp_rom log freertos)
