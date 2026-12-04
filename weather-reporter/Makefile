# Makefile - weather-reporter
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Makefile для weather-reporter
#
#   make            - собрать программу
#   make test       - собрать и прогнать тесты (нужен python3)
#   make install    - установить в /usr/local/bin/
#   make uninstall  - удалить установленную программу
#   make clean      - удалить собранные файлы
#
# Для сборки нужны: компилятор C и заголовки SQLite
#   sudo apt install build-essential libsqlite3-dev
#
# Переменные: INSTALL_DIR (/usr/local/bin), DESTDIR, CC, CFLAGS

CC          ?= cc
CFLAGS      ?= -O2
WARNINGS    := -Wall -Wextra -Wpedantic -Wshadow -Wstrict-prototypes
LDLIBS      += -lsqlite3
BIN         := weather-reporter
INSTALL_DIR ?= /usr/local/bin
INSTALL     ?= install
PYTHON      ?= python3
TARGET      := $(DESTDIR)$(INSTALL_DIR)/$(BIN)

.PHONY: all test install uninstall clean help

all: $(BIN)

$(BIN): $(BIN).c
	$(CC) -std=c11 $(CFLAGS) $(WARNINGS) $(CPPFLAGS) -o $@ $< $(LDFLAGS) $(LDLIBS)

test: $(BIN)
	$(PYTHON) tests/test_reporter.py ./$(BIN)

install: $(BIN)
	$(INSTALL) -D -m 0755 $(BIN) $(TARGET)
	@echo "Установлено: $(TARGET)"

uninstall:
	rm -f $(TARGET)

clean:
	rm -f $(BIN)

help:
	@sed -n '6,16p' Makefile
