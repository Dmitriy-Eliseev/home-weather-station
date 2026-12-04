# Makefile - esp32-s2_weather-station_v3
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Хост-тесты чистой логики (нужны gcc и zlib: libz-dev)
CC ?= gcc
CFLAGS ?= -O1 -g
override CFLAGS += -std=c11 -Wall -Wextra -Wpedantic -fsanitize=address,undefined -I../components/ws_core/include

test: test_core
	./test_core

test_core: test_core.c ../components/ws_core/ws_core.c
	$(CC) $(CFLAGS) -o $@ $^ -lz -lm

clean:
	rm -f test_core
.PHONY: test clean
