# CMakeLists.txt - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

idf_component_register(SRCS "ws_rlog.c"
                       INCLUDE_DIRS "include"
                       REQUIRES ws_core log
                       PRIV_REQUIRES esp_timer freertos)
