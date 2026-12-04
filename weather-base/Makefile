# Makefile - weather-base
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# weather-base - сервер синхронизации базы погодной станции (порт 8753)
#
#   make                  - собрать
#   sudo make install     - установить в /usr/local/bin/weather-base, включить и запустить сервис
#   sudo make uninstall   - остановить и удалить сервис и файлы
#   make test             - автоматические тесты (нужен python3, ничего не устанавливает)
#   make help             - список целей
#
# Для сборки нужны компилятор и заголовки SQLite:
#   sudo apt install build-essential libsqlite3-dev

SERVICE   := weather-base
PROG      := weather-base
SRC       := weather_base.c
BINDIR    ?= /usr/local/bin
UNIT_DIR  ?= /etc/systemd/system
UNIT_FILE := $(UNIT_DIR)/$(SERVICE).service

CC        ?= cc
CFLAGS    ?= -O2
override CFLAGS += -std=gnu11 -Wall -Wextra -D_FORTIFY_SOURCE=2 -fstack-protector-strong
LDLIBS    := -lsqlite3

.PHONY: all help install uninstall start stop restart status logs test clean

all: $(PROG)

$(PROG): $(SRC)
	@test -f /usr/include/sqlite3.h -o -f /usr/local/include/sqlite3.h || \
		{ echo "Не найден sqlite3.h. Установите: sudo apt install build-essential libsqlite3-dev"; exit 1; }
	$(CC) $(CFLAGS) -o $@ $< $(LDLIBS)

help:
	@echo "Цели:"
	@echo "  make             - собрать $(PROG)"
	@echo "  make install     - установить в $(BINDIR)/$(PROG), включить автозапуск и (пере)запустить сервис $(SERVICE)"
	@echo "  make uninstall   - остановить сервис и удалить установленные файлы"
	@echo "  make test        - запустить тесты"
	@echo "  make start | stop | restart | status | logs - управление сервисом"

test: $(PROG)
	python3 -B tests/test_weather_base.py

install: $(PROG)
	@test "$$(id -u)" -eq 0 || { echo "Для установки нужны права root: sudo make install"; exit 1; }
	install -d -m 755 $(BINDIR)
	install -m 755 $(PROG) $(BINDIR)/$(PROG)
	sed -e 's|@BINDIR@|$(BINDIR)|g' weather-base.service.in > $(UNIT_FILE)
	chmod 644 $(UNIT_FILE)
	systemctl daemon-reload
	systemctl enable $(SERVICE).service
	systemctl restart $(SERVICE).service
	@echo
	@echo "Готово. Сервис $(SERVICE) запущен на порту 8753: curl http://192.168.3.100:8753/v1/info"
	@echo "Состояние: systemctl status $(SERVICE)   Журнал: journalctl -u $(SERVICE)"

uninstall:
	@test "$$(id -u)" -eq 0 || { echo "Для удаления нужны права root: sudo make uninstall"; exit 1; }
	-systemctl disable --now $(SERVICE).service
	rm -f $(UNIT_FILE)
	rm -f $(BINDIR)/$(PROG)
	systemctl daemon-reload
	@echo "Сервис $(SERVICE) удалён."

start stop restart:
	systemctl $@ $(SERVICE).service

status:
	-systemctl status $(SERVICE).service --no-pager

logs:
	journalctl -u $(SERVICE).service -n 100 --no-pager

clean:
	rm -f $(PROG)
