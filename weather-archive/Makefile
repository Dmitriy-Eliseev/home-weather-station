# Makefile - weather-archive
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

APP_NAME    := weather-archive
BIN_DIR     ?= /usr/local/bin
SCRIPT      := $(BIN_DIR)/$(APP_NAME).py
UNIT_DIR    ?= /etc/systemd/system
PYTHON      ?= /usr/bin/python3
SERVICE     := $(APP_NAME).service

.PHONY: help install uninstall restart start stop status logs check

help:
	@echo "Использование (от root или через sudo):"
	@echo "  make install    - установить и запустить службу"
	@echo "  make uninstall  - остановить и удалить службу"
	@echo "  make restart    - перезапустить службу"
	@echo "  make start|stop - запустить / остановить службу"
	@echo "  make status     - показать состояние службы"
	@echo "  make logs       - показать журнал (journalctl -f)"
	@echo "  make check      - проверить синтаксис server.py"

check:
	$(PYTHON) -m py_compile server.py
	@rm -rf __pycache__
	@echo "server.py: синтаксис в порядке"

install: check
	@if [ "$$(id -u)" != "0" ]; then echo "Запустите через sudo: sudo make install"; exit 1; fi
	install -D -m 0755 server.py $(SCRIPT)
	sed -e 's|^ExecStart=.*|ExecStart=$(PYTHON) $(SCRIPT)|' \
	    -e 's|^WorkingDirectory=.*|WorkingDirectory=/|' \
	    $(SERVICE) > $(UNIT_DIR)/$(SERVICE)
	chmod 0644 $(UNIT_DIR)/$(SERVICE)
	systemctl daemon-reload
	systemctl enable $(SERVICE)
	systemctl restart $(SERVICE)
	@echo "Готово. Сайт: http://192.168.3.100:201"
	@echo "Состояние: make status"

uninstall:
	@if [ "$$(id -u)" != "0" ]; then echo "Запустите через sudo: sudo make uninstall"; exit 1; fi
	-systemctl disable --now $(SERVICE)
	rm -f $(UNIT_DIR)/$(SERVICE)
	rm -f $(SCRIPT)
	systemctl daemon-reload
	@echo "Служба удалена"

start stop restart:
	systemctl $@ $(SERVICE)

status:
	-systemctl status $(SERVICE) --no-pager

logs:
	journalctl -u $(SERVICE) -f
