# Makefile - weather-log
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# weather-log - приёмник служебных сообщений погодной станции
#
#   make                  - собрать программу (нужны gcc и make)
#   sudo make install     - установить в /usr/local/bin, включить и запустить сервис weather-log
#   sudo make uninstall   - остановить сервис и удалить установленные файлы
#   make help             - список целей

SERVICE   := weather-log
BIN       := weather-log
BINDIR    ?= /usr/local/bin
UNIT_DIR  ?= /etc/systemd/system
UNIT_FILE := $(UNIT_DIR)/$(SERVICE).service
CONF_FILE ?= /etc/weather-log.conf

CC      ?= gcc
CFLAGS  ?= -O2
override CFLAGS += -std=gnu11 -Wall -Wextra

.PHONY: all help install uninstall start stop restart status logs clean

all: $(BIN)

$(BIN): weather-log.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $<

help:
	@echo "Цели:"
	@echo "  make             - собрать $(BIN)"
	@echo "  make install     - установить в $(BINDIR), включить автозапуск и (пере)запустить сервис $(SERVICE)"
	@echo "  make uninstall   - остановить сервис и удалить установленные файлы (файл настроек и журнал остаются)"
	@echo "  make start | stop | restart | status | logs - управление сервисом"
	@echo "  make clean       - удалить собранные файлы"

install: $(BIN)
	@test "$$(id -u)" -eq 0 || { echo "Для установки нужны права root: sudo make install"; exit 1; }
	install -d -m 755 $(BINDIR)
	install -m 755 $(BIN) $(BINDIR)/$(BIN)
	@if [ -e $(CONF_FILE) ]; then echo "Файл настроек $(CONF_FILE) уже есть - не изменяется"; \
	else install -m 644 weather-log.conf.example $(CONF_FILE); echo "Создан файл настроек $(CONF_FILE)"; fi
	sed -e 's|@BINDIR@|$(BINDIR)|g' $(SERVICE).service.in > $(UNIT_FILE)
	chmod 644 $(UNIT_FILE)
	systemctl daemon-reload
	systemctl enable $(SERVICE).service
	systemctl restart $(SERVICE).service
	@echo
	@echo "Готово. Сервис $(SERVICE) запущен и принимает сообщения станции на порту 8752."
	@echo "Состояние: systemctl status $(SERVICE)   Журнал программы: journalctl -u $(SERVICE) -f"
	@echo "Сообщения станции: см. log_file в $(CONF_FILE) (по умолчанию /weather_fs/weather-station.log)"

uninstall:
	@test "$$(id -u)" -eq 0 || { echo "Для удаления нужны права root: sudo make uninstall"; exit 1; }
	-systemctl disable --now $(SERVICE).service
	rm -f $(UNIT_FILE)
	rm -f $(BINDIR)/$(BIN)
	systemctl daemon-reload
	@echo "Сервис $(SERVICE) удалён. Файл настроек $(CONF_FILE) и журнал сообщений не тронуты."

start stop restart:
	systemctl $@ $(SERVICE).service

status:
	-systemctl status $(SERVICE).service --no-pager

logs:
	journalctl -u $(SERVICE).service -n 100 --no-pager

clean:
	rm -f $(BIN)
