# Makefile - weather-station
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Веб-интерфейс погодной станции - установка и управление сервисом weather-station
#
#   sudo make install     - установить в /usr/local/bin/weather-station, включить и запустить сервис
#   sudo make uninstall   - остановить и удалить сервис и файлы
#   make help             - список целей

SERVICE   := weather-station
BINDIR    ?= /usr/local/bin
APP_DIR   := $(BINDIR)/$(SERVICE)
UNIT_DIR  ?= /etc/systemd/system
UNIT_FILE := $(UNIT_DIR)/$(SERVICE).service
PYTHON    ?= /usr/bin/python3

.PHONY: help check install uninstall start stop restart status logs

help:
	@echo "Цели:"
	@echo "  make check       - проверить синтаксис программы (ничего не пишет на диск)"
	@echo "  make install     - установить в $(APP_DIR), включить автозапуск и (пере)запустить сервис $(SERVICE)"
	@echo "  make uninstall   - остановить сервис и удалить установленные файлы"
	@echo "  make start | stop | restart | status | logs - управление сервисом"

check:
	@$(PYTHON) -c "import ast,sys; ast.parse(open('weather_station.py', encoding='utf-8').read())" && echo "weather_station.py: синтаксис в порядке"

install: check
	@test "$$(id -u)" -eq 0 || { echo "Для установки нужны права root: sudo make install"; exit 1; }
	@test -x "$(PYTHON)" || { echo "Не найден $(PYTHON). Задайте путь: make install PYTHON=/путь/к/python3"; exit 1; }
	install -d -m 755 $(APP_DIR)
	install -m 755 weather_station.py $(APP_DIR)/weather_station.py
	install -m 644 index.html $(APP_DIR)/index.html
	sed -e 's|@APP_DIR@|$(APP_DIR)|g' -e 's|@PYTHON@|$(PYTHON)|g' weather-station.service.in > $(UNIT_FILE)
	chmod 644 $(UNIT_FILE)
	systemctl daemon-reload
	systemctl enable $(SERVICE).service
	systemctl restart $(SERVICE).service
	@echo
	@echo "Готово. Сервис $(SERVICE) запущен: http://192.168.3.100:200"
	@echo "Состояние: systemctl status $(SERVICE)   Журнал: journalctl -u $(SERVICE)"

uninstall:
	@test "$$(id -u)" -eq 0 || { echo "Для удаления нужны права root: sudo make uninstall"; exit 1; }
	-systemctl disable --now $(SERVICE).service
	rm -f $(UNIT_FILE)
	rm -rf $(APP_DIR)
	systemctl daemon-reload
	@echo "Сервис $(SERVICE) удалён."

start stop restart:
	systemctl $@ $(SERVICE).service

status:
	-systemctl status $(SERVICE).service --no-pager

logs:
	journalctl -u $(SERVICE).service -n 100 --no-pager
