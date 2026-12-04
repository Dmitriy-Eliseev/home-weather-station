# Makefile - weather-server
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# weather-server - приёмник данных погодной станции
#
#   make                  - собрать программу (нужны gcc, make и libsqlite3-dev)
#   sudo make install     - установить в /usr/local/bin, включить и запустить сервис weather-server
#   sudo make uninstall   - остановить сервис и удалить установленные файлы (файл настроек остаётся)
#   make help             - список целей

SERVICE   := weather-server
BIN       := weather-server
BINDIR    ?= /usr/local/bin
UNIT_DIR  ?= /etc/systemd/system
UNIT_FILE := $(UNIT_DIR)/$(SERVICE).service
# Путь к файлу настроек зашит в программе (DEFAULT_CONF_FILE)
CONF_FILE := /etc/weather-server.conf

CC      ?= gcc
CFLAGS  ?= -O2
override CFLAGS  += -std=gnu11 -Wall -Wextra
LDLIBS  += -lsqlite3 -lm

.PHONY: all help install uninstall start stop restart status logs check clean

all: $(BIN)

$(BIN): weather-server.c
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ $< $(LDLIBS)

help:
	@echo "Цели:"
	@echo "  make             - собрать $(BIN)"
	@echo "  make install     - установить в $(BINDIR), включить автозапуск и (пере)запустить сервис $(SERVICE)"
	@echo "  make uninstall   - остановить сервис и удалить установленные файлы"
	@echo "  make check       - проверить файл настроек $(CONF_FILE)"
	@echo "  make start | stop | restart | status | logs - управление сервисом"
	@echo "  make clean       - удалить собранные файлы"

install: $(BIN)
	@test "$$(id -u)" -eq 0 || { echo "Для установки нужны права root: sudo make install"; exit 1; }
	install -d -m 755 $(BINDIR)
	install -m 755 $(BIN) $(BINDIR)/$(BIN)
	sed -e 's|@BINDIR@|$(BINDIR)|g' $(SERVICE).service.in > $(UNIT_FILE)
	chmod 644 $(UNIT_FILE)
	@if [ -e $(CONF_FILE) ]; then echo "Файл настроек $(CONF_FILE) уже есть - не изменён."; \
	else install -m 644 weather-server.conf.example $(CONF_FILE); echo "Создан файл настроек $(CONF_FILE)."; fi
	-$(BINDIR)/$(BIN) -T -f $(CONF_FILE) >/dev/null
	systemctl daemon-reload
	systemctl enable $(SERVICE).service
	systemctl restart $(SERVICE).service
	@echo
	@echo "Готово. Сервис $(SERVICE) запущен и принимает данные станции (порт и остальные параметры - в файле настроек)."
	@echo "Состояние: systemctl status $(SERVICE)   Журнал: journalctl -u $(SERVICE) -f"
	@echo "Настройки: $(CONF_FILE) (после изменения: sudo systemctl restart $(SERVICE))"
	@echo "Если прежняя программа-сервер включена в автозапуск, отключите её (systemctl disable ...),"
	@echo "иначе после перезагрузки они будут бороться за порт 8751."

uninstall:
	@test "$$(id -u)" -eq 0 || { echo "Для удаления нужны права root: sudo make uninstall"; exit 1; }
	-systemctl disable --now $(SERVICE).service
	rm -f $(UNIT_FILE)
	rm -f $(BINDIR)/$(BIN)
	systemctl daemon-reload
	@echo "Сервис $(SERVICE) удалён. Файл настроек $(CONF_FILE) оставлен (удалите вручную, если не нужен)."

start stop restart:
	systemctl $@ $(SERVICE).service

status:
	-systemctl status $(SERVICE).service --no-pager

logs:
	journalctl -u $(SERVICE).service -n 100 --no-pager

check: $(BIN)
	./$(BIN) -T -f $(CONF_FILE)

clean:
	rm -f $(BIN)
