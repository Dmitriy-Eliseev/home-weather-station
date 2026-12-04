[Русский](USER_GUIDE.md) · **English**

# User guide

## 1. Main screen

**Header.** The title, the range of data in the local database («Данные: 16.11.2026 – 23.11.2026» — "Data: 16.11.2026 – 23.11.2026"), the time and
method of the last update («Обновлено 23.11.2026 13:35:03 (по сети)» — "Updated … (over the network)" — or «(по почте)» — "(by e-mail)"), and the buttons:

* **⟳** — update the database now. On the local network it fetches new records from the server and verifies the content;
  on any other network (if there is Internet) it requests a fresh copy by e-mail.
* **⚙** — settings.

If the station has not sent measurements for a long time or the database has not been updated for a long time, a yellow banner is shown.
While an e-mail exchange is in progress, a banner with the progress and a «Остановить ожидание» ("Stop waiting") button is visible.

### The «Погода сейчас» ("Weather now") tab

* Four cards: outdoor temperature, atmospheric pressure, air humidity, indoor temperature. Values are shown with two
  decimal places.
* The time of the last measurement. If it is older than 5.5 minutes (the station measures every 2 minutes), the cards
  fade and a warning appears.
* **Forecast** for the next few hours based on the pressure trend over the last 3 hours (needs measurements covering at least
  2 hours and fresh data no older than 15 minutes): an icon, a title, an explanation, the pressure and its change.
* The data refreshes by itself every 30 seconds while the app is open on the local network.

### The «Статистика» ("Statistics") tab

* Periods: «С начала суток» ("Since midnight"), «1 час» ("1 hour"), «24 часа» ("24 hours"), «7 дней» ("7 days"), «31 день» ("31 days"), «Ввести период» ("Enter period")
  (pick the start and end in a calendar).
* For each quantity — the minimum, average and maximum, the number of measurements and the data period.
* The «Графики» ("Charts") button shows/hides 4 charts. Tapping a chart opens it full screen;
  you can drag a finger over a full-screen chart: a tooltip with the value and time appears.
  On long periods points are averaged (the averaging size is shown under the charts), and the shaded area
  shows the range from minimum to maximum. Gaps in the data are not joined by a line.

## 2. How the app updates the database

| Situation | What happens |
|---|---|
| The phone is on a network where the `weather-base` server responds | Direct update over HTTP: only new records are downloaded (seconds). |
| No server on the network, Internet is available, e-mail is configured | The app sends a `get-weather-db <ID>` message, waits for a reply with the database attached (usually 1–2 minutes), merges it with the local one, and deletes the messages. |
| No network or no Internet | The stored data is shown together with the «База данных устарела» ("Database is outdated") banner. |

When an update starts:

* **The ⟳ button** — always (including on a mobile network).
* **Automatic update while the app is open**: on the local network — every 30 seconds; by e-mail —
  no more often than once every N minutes (5 by default), counted from the end of the previous exchange. While the reply to a
  sent request has neither arrived nor timed out, no new automatic requests are sent.
* **Background update** (if enabled): about every 30 minutes by the Android system, only on Wi-Fi/Ethernet without
  the "metered network" flag and with a normal battery level. It works the same way: directly at home,
  by e-mail on other networks. Android decides the exact start time itself and may shift it (in practice —
  about once every 1–1.5 hours).
* **Mobile network**: automatic updates by e-mail are off there by default (the reply contains
  the whole database, which is noticeable traffic). Enable them with the switch in the settings; the ⟳ button always works.

If the e-mail reply does not arrive within the allotted time (10 minutes by default), the request is considered unneeded:
if the reply arrives later, the app deletes the message from the mailbox. If the database was updated over the network while waiting
for the e-mail reply, the wait is cancelled in the same way.

## 3. Settings (⚙)

### Server on the local network

| Parameter | Default | Description |
|---|---|---|
| Server address | `192.168.3.100` | An IP or a name (`.local`, `.lan`, etc.). Only local-network addresses are accepted: plain HTTP to other addresses is forbidden. |
| Port | `8753` | The port of the `weather-base` service. |
| Look for the server only on Wi-Fi/Ethernet | on | The server is not looked for on a mobile network. |
| Pressure units | «Как сообщает сервер» ("As reported by the server") | The units in which pressure is stored in the database (mmHg, hPa, Pa, or auto-detect). |
| **«Сбросить локальную базу»** ("Reset local database")| — | Clears the copy on the phone and downloads it again (with confirmation). |
| **«Проверить сервер»** ("Check server") | — | Requests `/v1/info` and shows the server version and the number of records. |

### Background update

| Parameter | Default | Description |
|---|---|---|
| Update in the background | on | Enables the periodic job (Wi-Fi/Ethernet without traffic restrictions, battery not low). |
| Interval, minutes | 30 | Minimum 15. Android may run it less often. |
| Database is considered outdated after, minutes | 60 | The threshold for the yellow «База данных устарела» ("Database is outdated") banner. |

### Getting the database by e-mail

To update outside the home network you need a mailbox that the app reads and an address to which
it sends the request (the mailbox of the `weather-mail` service on the server).

| Parameter | Default | Description |
|---|---|---|
| Request address | — | Where to send `get-weather-db <ID>`. |
| Login | — | The full address of the app's mailbox. |
| App password | — | The password for mail clients (see below). Stored encrypted. Leaving the field empty when saving keeps the previous password. |
| Sender address | = login | If different from the login. |
| IMAP server / port / security | `imap.yandex.ru` / 993 / SSL/TLS | For reading the reply. |
| SMTP server / port / security | `smtp.yandex.ru` / 465 / SSL/TLS | For sending the request. The login and password are the same. |
| Inbox folder | `INBOX` | Where to look for the reply (Yandex's "Входящие" ("Inbox") is `INBOX`). |
| Server time zone | `Europe/Moscow` | The time zone in which the server writes the time in the reply message. |
| Automatic update by e-mail while the app is open, minutes | 5 | 1–1440; counted from the end of the previous exchange. |
| Automatic update by e-mail on the mobile network too | off | Allows automatic e-mail requests on the mobile network. |
| Mail polling interval while waiting, seconds | 15 | 5–600. |
| How many minutes to wait for the reply | 10 | 1–360 (the server ignores requests older than 6 hours). |
| **«Очистить список ненужных ID (сейчас: N)»** ("Clear the list of unneeded IDs (currently: N)") | — | Forgets the codes of cancelled requests; reply messages to them, if they arrive, stay in the mailbox. |
| **«Проверить почту»** ("Check mail") | — | Saves the settings and checks the IMAP and SMTP login. |

**Setting up Yandex Mail.**

1. Mail → ⚙ → "Все настройки" ("All settings") → "Почтовые программы" ("Mail clients"): enable "С сервера imap.yandex.ru по протоколу
   IMAP" ("From the imap.yandex.ru server via IMAP") and "Пароли приложений и OAuth-токены" ("App passwords and OAuth tokens").
2. id.yandex.ru → "Безопасность" ("Security") → "Пароли приложений" ("App passwords"): create a password of the "Почта" ("Mail") type; enter
   it in the app (16 lowercase Latin letters) instead of the regular password.
3. The login is the full mailbox address. Then «Проверить почту» ("Check mail"): «Вход в IMAP и SMTP выполнен
   успешно» ("IMAP and SMTP login successful") should appear.
4. If a rule is configured on the server so that messages from the service address land in the inbox, nothing else
   needs to be changed.

The app deletes only the station's messages: those with the subject "Weather-DB <ID>" (the reply) and "get-weather-db <ID>"
(the copy of the request in "Sent"), and only with the codes of its own requests. Other messages are not touched.

## 4. Possible problems

| Symptom | Cause and what to do |
|---|---|
| «NO [AUTHENTICATIONFAILED] LOGIN invalid credentials or IMAP is disabled» | IMAP/"App passwords" is not enabled in the Yandex Mail settings, the password is not an "app" password or is of the wrong type, or the login is not a full address. See the "Setting up Yandex Mail" section. |
| Waiting for the e-mail reply never ends although the message has arrived | Check the status line: "писем в ящике" ("messages in the mailbox") should grow, "найдено по коду" ("found by code") should be 1. If "найдено по коду: 0" and there are many other messages in the mailbox — specify the correct folder. If the message is found but "не распознано" ("not recognized") — send the developer a screenshot of the message. |
| «Сервер станции в этой сети не найден…» ("Station server not found on this network…") | You are not on the home network; e-mail is not filled in in the settings (or there is no Internet). |
| Nothing updates in the background | On Xiaomi, enable for the app: "Настройки → Приложения → Погодная станция → Контроль активности → Нет ограничений" ("Settings → Apps → Weather Station → Activity control → No restrictions") and autostart. Background work only happens on Wi-Fi/Ethernet without the "metered" flag (another phone's hotspot is usually marked metered) and with a normal battery level. |
| Charts are broken / empty | The station did not send data in this period, or the database on the phone is outdated: tap ⟳. |
| The app behaves strangely after an update | «Сбросить локальную базу» ("Reset local database") in the settings, then ⟳. |
| You need to delete all app data | Android Settings → Apps → Weather Station → "Очистить данные" ("Clear data"). |

Diagnostics (from a PC, with the phone connected over USB): the commands are described in
[BUILD_AND_RELEASE.en.md](BUILD_AND_RELEASE.en.md#6-debugging-via-adb).

## 5. What the app does not do

* It does not show the archive or export data to Excel (the station's web interface retains these functions).
* It does not modify data on the server.
* It does not limit the size of the local database automatically (with a record every 2 minutes it grows by roughly
  tens of MB per year).
* It does not support direct access to the station outside the local network (only by e-mail).
