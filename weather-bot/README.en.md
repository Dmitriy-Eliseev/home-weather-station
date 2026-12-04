[Русский](README.md) · **English**

# weather-bot — Telegram bot for the weather station

The bot shows current weather, statistics and charts for a period, and data from the archive.
It works only with users on a whitelist, connects to Telegram directly, and picks a proxy
by itself when Telegram is blocked. It does not calculate statistics: it calls `weather-reporter` and `weather-plot`.

This is a short guide. The full description (all parameters, program design, logging and diagnostics,
security) is in [DOCUMENTATION.en.md](DOCUMENTATION.en.md).

## Installation

```
sudo make deps              # apt: python3-aiohttp python3-aiohttp-socks
make test                   # optional: tests, only python3 is needed
sudo make install           # /usr/local/bin/weather-bot + configs, if they do not exist yet
sudo nano /etc/weather-bot.conf            # enter the token from @BotFather
sudo nano /etc/telegram-whitelist.conf     # enter numeric Telegram IDs
weather-bot --check-config                 # check paths, programs, database and whitelist
sudo make install-service                  # systemd unit (does not enable it)
sudo systemctl enable --now weather-bot
```

`make install` does not overwrite an existing `/etc/weather-bot.conf` or `/etc/telegram-whitelist.conf`.
`make uninstall` removes the program and the unit and leaves the configs in place. Logs: `journalctl -u weather-bot -f`.

If the `python3-aiohttp-socks` package is not available in apt, install it with `pip install --break-system-packages aiohttp aiohttp-socks`.

## Files

| Path | Purpose |
|---|---|
| `/usr/local/bin/weather-bot` | the program |
| `/etc/weather-bot.conf` | settings (token, paths, proxies); permissions 600 |
| `/etc/telegram-whitelist.conf` | whitelist: numeric IDs, one per line, `#` starts a comment |
| `/tmp/weather-bot` | temporary files (reports and charts while they are being sent, proxy cache) |
| `/etc/systemd/system/weather-bot.service` | unit (optional) |

The whitelist is reloaded automatically when the file changes. Messages from other users are ignored without a reply,
but their ID is written to the log once: `journalctl -u weather-bot | grep "вне белого списка"` ("outside the whitelist").
If the whitelist file is missing or empty, the bot does not respond to anyone.

## Menu

* **/start** — greeting and main menu: «Погода сейчас» ("Weather now"), «Статистика» ("Statistics"), «Архив» ("Archive").
* **Weather now** — the latest values of the four sensors with the measurement time (read from the database, read-only).
  If there have been no records for longer than `stale_minutes` (10 by default), the bot warns that the station may have gone offline.
* **Statistics** — six ready-made periods and «Ввести период» ("Enter period") (start date, then end date,
  from 00:00:00 to 23:59:59). The bot sends the `weather-reporter` report, followed by the buttons «Графики» ("Charts") and «Главное меню» ("Main menu").
  «Графики» runs `weather-plot` for the same period and sends the PNGs as documents (without quality loss).
* **Archive** — «Вчера» ("Yesterday"), «Позавчера» ("The day before yesterday"), «Ввести дату» ("Enter date"): a text report and charts from
  `/weather_station_archive` and `/weather_station_plot_archive`. Whatever exists is sent;
  if there is nothing, the bot replies «В архиве нет данных за указанный день» ("There is no data in the archive for the specified day").
* **Automatic return to the main menu.** When the user has received a result, the main menu
  comes back by itself: after charts, after data from the archive, and after «Погода сейчас».
  The statistics report leaves the «Графики» and «Главное меню» buttons, because the user has to decide whether charts are needed.
  If there is no data (empty period, empty archive), the bot stays in the current menu so that another period or day can be chosen right away.
* The texts of the `weather-reporter` reports (statistics and archive text) are sent in a monospaced font
  (a `<pre>` block) so that columns and indentation do not drift. Other bot messages are plain.
  Long lines in such a block are not wrapped but scroll sideways.
* Dates are entered as `ДД.ММ.ГГГГ` (DD.MM.YYYY); `ГГГГ-ММ-ДД` (YYYY-MM-DD) and `ДД/ММ/ГГГГ` (DD/MM/YYYY) are also accepted.

Additions to your description: the «Главное меню» button in the archive and statistics menus, the «Отмена» ("Cancel") button
when entering a date, the `/help` command, and the warning about stale data.

## How resilience to blocking works

1. Telegram is requested directly first. After two failures in a row, the bot switches to proxies.
2. The bot downloads public lists of free proxies (SOCKS5, SOCKS4, HTTP), checks the candidates
   with a request to `api.telegram.org`, and keeps up to `pool_target` working ones in the pool, choosing the fastest.
3. A failed proxy is excluded for `ban_seconds`, the bot takes the next one and replenishes the pool in the background.
4. Every `direct_probe_interval` seconds (once a minute while the pool is empty) direct access is checked;
   when it has come back, the bot switches back.
5. Your own proxies from `static_proxies` (for example, SOCKS5 on a VPS abroad) are used first
   and are more reliable than free ones.

Security: the connection to Telegram is encrypted with TLS with certificate verification, so a proxy cannot see
the token and cannot forge responses. It sees only that you are connecting to `api.telegram.org`
and how much data you transfer. The token is replaced with `***` in the logs.

Limitations: free proxies are unstable, and a pause of a few seconds is possible when the proxy changes
(the first selection takes up to a couple of minutes). If a request got through but the response was lost, a retry may duplicate the message.
Messages older than `max_update_age` (600 s) that accumulated while Telegram was unreachable are skipped.

## How to tell that the bot has connected to Telegram

The line «weather-bot запущен» ("weather-bot started") and the `active` status in systemd do not prove a connection.
Look at the log: `journalctl -u weather-bot -f`. The bot logs only state changes:

* `подключение к Telegram установлено: напрямую` ("connection to Telegram established: directly") (or `через прокси (в пуле: N)` ("via proxy (in pool: N)")) followed by `бот: @имя` ("bot: @name") — the connection is up;
* `пока не удалось подключиться к Telegram, повторяю попытки` ("could not connect to Telegram yet, retrying") — no connection yet (the bot is looking for proxies);
* `прямой доступ к Telegram не работает, перехожу на прокси` ("direct access to Telegram does not work, switching to proxies") — blocking detected, proxy selection is in progress;
* `связь с Telegram потеряна` ("connection to Telegram lost") and then `связь с Telegram восстановлена` ("connection to Telegram restored") — the connection dropped and came back.

The quickest check from a phone: send `/start` to the bot, and a greeting will arrive.
The token can be checked separately: `curl https://api.telegram.org/bot<токен>/getMe` (`<токен>` is the token; from a blocked network
the request may fail). If Telegram rejects the token, the bot writes `Telegram отклонил токен бота` ("Telegram rejected the bot token") and exits with an error.

## Restart on hang (watchdog)

The unit runs with `Type=notify` and `WatchdogSec=120`: the bot tells systemd "started" and then every minute
"alive". `Restart=always` restarts the bot after a crash, and the watchdog restarts it after a hang.
The "alive" signal is sent only while the Telegram polling loop or the proxy search shows signs of life.
If the event loop hangs or the polling loop is stuck for more than 10 minutes, the signals stop
and 2 minutes later systemd restarts the bot (the log will contain the entry `нет признаков жизни` ("no signs of life")).
A long Telegram block does not count as a hang: while the bot searches for proxies and retries requests,
signs of life keep coming. When started manually (without systemd), the watchdog is disabled. Status: `systemctl status weather-bot`.

## Saving resources

* Storage: the bot writes nothing to disk except `/tmp/weather-bot`. Make sure `/tmp` is tmpfs
  (`findmnt /tmp`); if not, the temporary files will wear out the flash drive. Logs go only to journald.
* Memory: about 40–60 MB, up to 100 MB while selecting proxies. The unit sets `MemoryMax=256M`.
  No more than two `weather-reporter`/`weather-plot` processes run at the same time.

## Notes

* The «С начала рабочего дня» ("Since the start of the working day") mode reads `workday_start` from `/etc/weather-mail.conf` (the programs do this themselves),
  so the unit runs as root. If you run it as another user, that user must have access to this file.
* A «Ввести период» period that ends today or later is passed as "from the start until now"
  (the `from` mode): the data is the same, but coverage is calculated against real time.
* Charts are built at the moment «Графики» is pressed, so for relative periods («Последний 1 час» ("Last 1 hour") and the like)
  the interval may shift by the time between the report and the button press.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev.
