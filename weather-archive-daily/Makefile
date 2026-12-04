# Makefile - weather-archive-daily
# Copyright (C) 2026 Dmitriy Eliseev
# SPDX-License-Identifier: MIT

# Makefile для weather-archive-daily
#
#   make install     - установить скрипт, службу и таймер systemd и включить таймер
#   make uninstall   - выключить таймер и удалить установленные файлы
#   make check       - проверить скрипт и юниты systemd
#   make test        - прогнать тесты (нужны python3 и bash)
#
# Таймер запускает службу каждый день в 23:59:55 по местному времени.
# Кроме того, после каждой загрузки (когда время синхронизировано по NTP) службу
# weather-archive-check проверяет архив за вчера и при необходимости создаёт его.
# Служба сначала строит текстовый отчёт (weather-reporter), затем графики (weather-plot).
# Программы weather-reporter и weather-plot должны быть установлены в $(BINDIR).
#
# Переменные: PREFIX (/usr/local), UNITDIR (/etc/systemd/system), DESTDIR (для сборки пакетов)

PREFIX     ?= /usr/local
BINDIR     ?= $(PREFIX)/bin
UNITDIR    ?= /etc/systemd/system
PYTHON     ?= python3
NAME       := weather-archive-daily
CHECK      := weather-archive-check
INSTALL    ?= install

SERVICE    := $(DESTDIR)$(UNITDIR)/$(NAME).service
TIMER      := $(DESTDIR)$(UNITDIR)/$(NAME).timer
CHECK_SERVICE := $(DESTDIR)$(UNITDIR)/$(CHECK).service

.PHONY: help check test install uninstall

help:
	@sed -n '6,16p' Makefile

check:
	bash -n $(NAME)
	bash -n $(CHECK)
	@echo "Синтаксис скрипта в порядке"

test:
	$(PYTHON) tests/test_archive.py ./$(NAME)
	$(PYTHON) tests/test_check.py ./$(CHECK)

install: check
	$(INSTALL) -D -m 0755 $(NAME) $(DESTDIR)$(BINDIR)/$(NAME)
	$(INSTALL) -D -m 0755 $(CHECK) $(DESTDIR)$(BINDIR)/$(CHECK)
	mkdir -p $(DESTDIR)$(UNITDIR)
	sed 's|@BINDIR@|$(BINDIR)|g' $(NAME).service > $(SERVICE)
	chmod 0644 $(SERVICE)
	$(INSTALL) -m 0644 $(NAME).timer $(TIMER)
	sed 's|@BINDIR@|$(BINDIR)|g' $(CHECK).service > $(CHECK_SERVICE)
	chmod 0644 $(CHECK_SERVICE)
ifeq ($(DESTDIR),)
	systemctl daemon-reload
	systemctl enable --now $(NAME).timer
	systemctl enable $(CHECK).service
	@echo
	@echo "Готово. Таймер включён: архив будет заполняться ежедневно в 23:59:55."
	@echo "  расписание:        systemctl list-timers $(NAME).timer"
	@echo "  запустить сейчас:  systemctl start $(NAME).service"
	@echo "  смотреть журнал:   journalctl -u $(NAME).service"
	@echo "  за другие сутки:   $(BINDIR)/$(NAME) ГГГГ-ММ-ДД"
	@echo "  проверка после загрузки включена: systemctl status $(CHECK).service"
	@echo "  проверить вручную: systemctl start $(CHECK).service; journalctl -u $(CHECK).service"
	@echo
	@echo "Старые таймеры нужно выключить, иначе архив будет заполняться дважды:"
	@echo "  systemctl disable --now weather-station-reporter.timer weather-station-plot-reporter.timer"
endif

uninstall:
ifeq ($(DESTDIR),)
	-systemctl disable --now $(NAME).timer
	-systemctl disable $(CHECK).service
endif
	rm -f $(DESTDIR)$(BINDIR)/$(NAME) $(DESTDIR)$(BINDIR)/$(CHECK) $(SERVICE) $(TIMER) $(CHECK_SERVICE)
ifeq ($(DESTDIR),)
	systemctl daemon-reload
endif
