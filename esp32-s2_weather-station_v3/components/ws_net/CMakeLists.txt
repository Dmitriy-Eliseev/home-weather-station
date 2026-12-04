# CMakeLists.txt - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

idf_component_register(SRCS "ws_net.c"
                       INCLUDE_DIRS "include"
                       REQUIRES ws_core ws_rlog
                       PRIV_REQUIRES esp_wifi esp_netif esp_event lwip esp_timer esp_system driver freertos log)
