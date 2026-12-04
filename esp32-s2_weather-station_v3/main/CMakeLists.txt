# CMakeLists.txt - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

idf_component_register(SRCS "main.c"
                       INCLUDE_DIRS "."
                       REQUIRES ws_core ws_sensors ws_net ws_rlog
                       PRIV_REQUIRES nvs_flash esp_event esp_system esp_timer driver freertos log)
