# CMakeLists.txt - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

cmake_minimum_required(VERSION 3.16)

# Секреты (пароль Wi-Fi) лежат в sdkconfig.secrets - он не попадает в репозиторий (.gitignore)
set(SDKCONFIG_DEFAULTS "sdkconfig.defaults")
if(EXISTS "${CMAKE_CURRENT_LIST_DIR}/sdkconfig.secrets")
    list(APPEND SDKCONFIG_DEFAULTS "sdkconfig.secrets")
endif()

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(esp32-s2_weather-station_v3)
