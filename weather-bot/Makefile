# Makefile - weather-bot
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# weather-bot — Makefile
#
#   make help             список целей
#   sudo make deps        поставить зависимости (apt)
#   make test             тесты (только стандартная библиотека Python)
#   sudo make install     установить в /usr/local/bin + создать конфиги, если их нет
#   sudo make install-service   установить systemd-юнит

PROGRAM     := weather-bot
SRC         := weather_bot.py
INSTALL_DIR ?= /usr/local/bin
CONF_FILE   ?= /etc/weather-bot.conf
WHITELIST   ?= /etc/telegram-whitelist.conf
UNIT_DIR    ?= /etc/systemd/system
PYTHON      ?= python3
DESTDIR     ?=

.PHONY: help deps check test install install-service uninstall clean

help:
	@echo "Цели:"
	@echo "  deps             apt install python3-aiohttp python3-aiohttp-socks (нужен root)"
	@echo "  check            проверить синтаксис $(SRC)"
	@echo "  test             запустить тесты"
	@echo "  install          установить $(PROGRAM) в $(INSTALL_DIR);"
	@echo "                   создать $(CONF_FILE) и $(WHITELIST), если их ещё нет"
	@echo "  install-service  установить юнит $(UNIT_DIR)/$(PROGRAM).service (не включает его)"
	@echo "  uninstall        удалить программу и юнит (конфиги остаются)"
	@echo "  clean            удалить служебные файлы сборки"
	@echo "Переменные: INSTALL_DIR, CONF_FILE, WHITELIST, UNIT_DIR, DESTDIR"

deps:
	apt-get install -y python3-aiohttp python3-aiohttp-socks

check:
	@$(PYTHON) -c "import ast,sys; ast.parse(open('$(SRC)', encoding='utf-8').read())" && echo "Синтаксис $(SRC): OK"

test: check
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s tests -v

install: check
	install -d -m 755 $(DESTDIR)$(INSTALL_DIR)
	install -m 755 $(SRC) $(DESTDIR)$(INSTALL_DIR)/$(PROGRAM)
	install -d -m 755 $(DESTDIR)$(dir $(CONF_FILE))
	@if [ -e "$(DESTDIR)$(CONF_FILE)" ]; then \
	    echo "$(CONF_FILE) уже существует — не трогаю"; \
	else \
	    install -m 600 weather-bot.conf.example $(DESTDIR)$(CONF_FILE); \
	    echo "Создан $(CONF_FILE): впишите токен бота"; \
	fi
	@if [ -e "$(DESTDIR)$(WHITELIST)" ]; then \
	    echo "$(WHITELIST) уже существует — не трогаю"; \
	else \
	    install -m 644 telegram-whitelist.conf.example $(DESTDIR)$(WHITELIST); \
	    echo "Создан $(WHITELIST): впишите числовые Telegram ID"; \
	fi
	@echo "Установлено: $(INSTALL_DIR)/$(PROGRAM). Проверка настроек: $(PROGRAM) --check-config"

install-service:
	install -d -m 755 $(DESTDIR)$(UNIT_DIR)
	sed 's|@BINARY@|$(INSTALL_DIR)/$(PROGRAM)|; s|@CONF@|$(CONF_FILE)|' weather-bot.service.in \
	    > $(DESTDIR)$(UNIT_DIR)/$(PROGRAM).service
	chmod 644 $(DESTDIR)$(UNIT_DIR)/$(PROGRAM).service
	@if [ -z "$(DESTDIR)" ]; then systemctl daemon-reload; fi
	@echo "Юнит установлен. Запуск: systemctl enable --now $(PROGRAM)"

uninstall:
	rm -f $(DESTDIR)$(INSTALL_DIR)/$(PROGRAM)
	rm -f $(DESTDIR)$(UNIT_DIR)/$(PROGRAM).service
	@if [ -z "$(DESTDIR)" ] && command -v systemctl >/dev/null 2>&1; then systemctl daemon-reload; fi
	@echo "Удалено. Файлы $(CONF_FILE) и $(WHITELIST) оставлены."

clean:
	rm -rf __pycache__ tests/__pycache__
