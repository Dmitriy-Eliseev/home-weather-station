# Makefile - weather-plot
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Makefile для weather-plot
#
#   make            - собрать программу
#   make test       - собрать и прогнать тесты (нужен python3)
#   make install    - установить в /usr/local/bin/
#   make uninstall  - удалить установленные файлы
#   make clean      - удалить собранные файлы
#
# Для сборки нужны: компилятор C, SQLite и cairo с заголовками
#   sudo apt install build-essential libsqlite3-dev libcairo2-dev
# Для работы нужен шрифт DejaVu Sans (пакет fonts-dejavu-core).
#
# Переменные: INSTALL_DIR (/usr/local/bin), DESTDIR, CC, CFLAGS

CC          ?= cc
CFLAGS      ?= -O2
WARNINGS    := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes
PKGCONFIG   ?= pkg-config
CAIRO_CFLAGS := $(shell $(PKGCONFIG) --cflags cairo)
CAIRO_LIBS   := $(shell $(PKGCONFIG) --libs cairo)
LDLIBS      += $(CAIRO_LIBS) -lsqlite3 -lm
BIN         := weather-plot
INSTALL_DIR ?= /usr/local/bin
INSTALL     ?= install
PYTHON      ?= python3
TARGET      := $(DESTDIR)$(INSTALL_DIR)/$(BIN)

.PHONY: all test install uninstall clean help check-cairo

all: $(BIN)

check-cairo:
	@$(PKGCONFIG) --exists cairo || { echo "Не найден cairo: sudo apt install libcairo2-dev"; exit 1; }

$(BIN): $(BIN).c | check-cairo
	$(CC) -std=c11 $(CFLAGS) $(WARNINGS) $(CPPFLAGS) $(CAIRO_CFLAGS) -o $@ $< $(LDFLAGS) $(LDLIBS)

test: $(BIN)
	$(PYTHON) tests/test_plot.py ./$(BIN)

install: $(BIN)
	$(INSTALL) -D -m 0755 $(BIN) $(TARGET)
	@echo "Установлено: $(TARGET)"

uninstall:
	rm -f $(TARGET)

clean:
	rm -f $(BIN)

help:
	@sed -n '6,18p' Makefile
