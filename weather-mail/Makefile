# Makefile - weather-mail
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Makefile для weather-mail
#
#   make install     - установить программу, юнит systemd и (если их ещё нет) конфиги
#   make uninstall   - удалить программу и службу (конфиги остаются)
#   make purge       - то же + удалить конфиги
#   make check       - проверить синтаксис программы
#   make test        - запустить тесты (команда get-weather-db)
#
# Переменные: PREFIX (/usr/local), SYSCONFDIR (/etc), UNITDIR, DESTDIR (для сборки пакетов)

PREFIX     ?= /usr/local
BINDIR     ?= $(PREFIX)/bin
SYSCONFDIR ?= /etc
UNITDIR    ?= /etc/systemd/system
PYTHON     ?= python3
SERVICE    := weather-mail
INSTALL    ?= install

CONF       := $(DESTDIR)$(SYSCONFDIR)/weather-mail.conf
WHITELIST  := $(DESTDIR)$(SYSCONFDIR)/email-whitelist.conf
UNIT       := $(DESTDIR)$(UNITDIR)/$(SERVICE).service

.PHONY: help check test install uninstall purge

help:
	@echo "make install   - установить weather-mail (нужны права root)"
	@echo "make uninstall - удалить программу и службу, конфиги сохранить"
	@echo "make purge     - удалить всё, включая конфиги"
	@echo "make check     - проверить синтаксис"
	@echo "make test      - запустить тесты"

check:
	@$(PYTHON) -c "import ast; ast.parse(open('weather-mail.py', encoding='utf-8').read(), 'weather-mail.py')" \
		&& echo "Синтаксис в порядке"

test: check
	$(PYTHON) tests/test_get_weather_db.py ./weather-mail.py

install: check
	$(INSTALL) -D -m 0755 weather-mail.py $(DESTDIR)$(BINDIR)/weather-mail
	mkdir -p $(dir $(UNIT))
	sed 's|@BINDIR@|$(BINDIR)|g' weather-mail.service > $(UNIT)
	chmod 0644 $(UNIT)
	@if [ -e "$(CONF)" ]; then \
		echo "$(CONF) уже существует - не перезаписываю"; \
	else \
		$(INSTALL) -D -m 0600 weather-mail.conf.example $(CONF); \
		echo "Создан $(CONF) - заполните настройки почты"; \
	fi
	@if [ -e "$(WHITELIST)" ]; then \
		echo "$(WHITELIST) уже существует - не перезаписываю"; \
	else \
		$(INSTALL) -D -m 0600 email-whitelist.conf.example $(WHITELIST); \
		echo "Создан $(WHITELIST) - впишите разрешённые адреса"; \
	fi
ifeq ($(DESTDIR),)
	systemctl daemon-reload
	systemctl enable $(SERVICE).service
	-systemctl try-restart $(SERVICE).service
	@echo
	@echo "Готово. Дальше:"
	@echo "  1. отредактируйте $(SYSCONFDIR)/weather-mail.conf и $(SYSCONFDIR)/email-whitelist.conf"
	@echo "  2. проверьте настройки:  $(BINDIR)/weather-mail --check-config"
	@echo "     и вход в почту:       $(BINDIR)/weather-mail --test-mail"
	@echo "  3. запустите службу:     systemctl start $(SERVICE)"
	@echo "  4. смотрите журнал:      journalctl -u $(SERVICE) -f"
endif

uninstall:
ifeq ($(DESTDIR),)
	-systemctl disable --now $(SERVICE).service
endif
	rm -f $(DESTDIR)$(BINDIR)/weather-mail $(UNIT)
ifeq ($(DESTDIR),)
	systemctl daemon-reload
endif
	@echo "Конфиги $(SYSCONFDIR)/weather-mail.conf и $(SYSCONFDIR)/email-whitelist.conf сохранены"

purge: uninstall
	rm -f $(CONF) $(WHITELIST)
