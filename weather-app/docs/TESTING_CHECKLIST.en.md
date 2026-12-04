[Русский](TESTING_CHECKLIST.md) · **English**

# Pre-release checklist

## Server
- [ ] `make test` passes.
- [ ] `curl http://192.168.3.100:8753/healthz` → OK; `/v1/info` shows the expected number of rows.
- [ ] `make status`: the service is active and comes back up by itself after `make restart`.

## Installation and launch
- [ ] A clean install launches without crashes (Android 10 and Android 15).
- [ ] Updating over the previous version (`adb install -r`) keeps the settings and the database.
- [ ] Light and dark theme: text is readable, the chart grid is visible.

## Update over the network (at home)
- [ ] The first database load (after «Сбросить локальную базу» ("Reset local database")) completes; the number of records matches `/v1/info`.
- [ ] ⟳ fetches new records; «Обновлено … (по сети)» ("Updated … (over the network)").
- [ ] The «Погода сейчас» ("Weather now") cards update by themselves every 30 s.
- [ ] Turn Wi-Fi off: the data stays, and the «устарела» ("outdated") banner appears after the threshold.

## Update by e-mail
- [ ] «Проверить почту» ("Check mail") → IMAP and SMTP login succeeds.
- [ ] Mobile network: ⟳ fetches the database; «Обновлено … (по почте)» ("Updated … (by e-mail)"); the request and reply messages are deleted.
- [ ] Automatic update by e-mail does not start on the mobile network when the switch is off.
- [ ] Without opening the app for 10 minutes: no reply arrived → the request is cancelled, the ID is in the unneeded-ID list.
- [ ] Return to the home network while waiting for a reply: the wait is cancelled and the database is updated over the network.
- [ ] Someone else's Wi-Fi network (not yet tested): ⟳ and the background update work by e-mail.

## Background
- [ ] «Контроль активности → Нет ограничений» ("Activity control → No restrictions") is enabled (Xiaomi).
- [ ] `adb shell cmd jobscheduler run -f ru.weatherstation.app 1001` updates the database.
- [ ] Over several hours `lastUpdate` advances without opening the app.

## Interface
- [ ] Statistics: all periods, «Ввести период» ("Enter period"), charts toggle on/off.
- [ ] Full-screen chart: tooltip on touch, «Закрыть» ("Close").
- [ ] The forecast is shown with fresh data and hidden with stale data.
- [ ] Numbers use a comma and two decimal places.
- [ ] Pressure units can be switched.

## Security
- [ ] An external address cannot be entered in «Адрес сервера» ("Server address") (error).
- [ ] The password is not shown in the settings; after saving with an empty field the previous password still works.
