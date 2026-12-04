[Русский](README.md) · **English**

# weather-app — Android app for the weather station

An Android 9+ (minSdk 28) app written in Kotlin **with no third-party libraries**: it keeps a copy of the station
database on the phone, shows current weather, statistics and charts, and updates the database directly over the
local network (via [weather-base](../weather-base)) or, when away from home, by e-mail (via [weather-mail](../weather-mail)).

```
 Station (ESP32-S2) ──► server (Orange Pi, SQLite database "Sensors data")
                              │
        local network         │  HTTP, port 8753  ──► weather-base ──┐
                              │                                      ├──► Android app
        any other network     │  e-mail (IMAP/SMTP) ──► weather-mail ┘     (local copy of the database)
```

## Documentation

| File | Purpose |
|---|---|
| [docs/USER_GUIDE.en.md](docs/USER_GUIDE.en.md) | How to use the app, all settings, common problems |
| [docs/APP_ARCHITECTURE.en.md](docs/APP_ARCHITECTURE.en.md) | App internals: modules, update algorithms, threads, security |
| [docs/BUILD_AND_RELEASE.en.md](docs/BUILD_AND_RELEASE.en.md) | PC setup, debug/release builds, working without Internet access, debugging via `adb` |
| [docs/TESTING_CHECKLIST.en.md](docs/TESTING_CHECKLIST.en.md) | What to check before releasing a new version |
| [../weather-base/README.en.md](../weather-base/README.en.md) | Installing and configuring the server service |
| [../weather-base/PROTOCOL.en.md](../weather-base/PROTOCOL.en.md) | The protocol the app uses to talk to the server |

The `assets/` directory contains the app icon in SVG (square and round).

## Key features

* Only network access is required; there are no third-party libraries.
* For the user, updating the database is a single mechanism: if the current network has the server, the database
  is fetched directly (instantly); otherwise, if there is Internet access, it is fetched by e-mail (a minute or
  two). Updates are triggered by the ⟳ button, a background job, and automatic refresh while the app is open.
* Gentle on flash memory: only new or changed records are written to the local database.
* The e-mail password is stored encrypted (Android Keystore), TLS connections verify the server name,
  and plain HTTP is allowed only for local-network addresses.

## Status

* App version 1.0.0 (`versionCode 1`), server protocol version 1.
* Tested on real devices: Redmi 8 (Android 10, MIUI 12.5) and Redmi Note 13 (Android 15, HyperOS 2).
* Not tested: background updates by e-mail on someone else's Wi-Fi network (only tested at home), operation
  after several days in the background, battery and data usage over a long period.
* The app has no automated tests; the [checklist](docs/TESTING_CHECKLIST.en.md) is used before a release.
* The release build is signed with the debug key by default; for distribution use your own key
  (see [docs/BUILD_AND_RELEASE.en.md](docs/BUILD_AND_RELEASE.en.md#4-release-build)).

## Build (Linux Mint, SDK already installed)
    cd weather-app
    gradle wrapper --gradle-version 9.6.0     # once
    ./gradlew assembleDebug                   # APK: app/build/outputs/apk/debug/app-debug.apk
    ./gradlew installDebug                    # install on the smartphone over USB (enable USB debugging)
For release: `./gradlew assembleRelease` (signed with the debug key; if Gradle complains about the `signingConfig`
line in app/build.gradle.kts, remove it and sign the APK with your own key).

## First launch
1. Settings → «Проверить сервер» ("Check server"): the default is 192.168.3.100:8753 (weather-base).
2. To request the database by e-mail: the address to send the request to, the login, and the APP PASSWORD
   (Yandex: id.yandex.ru → Security → App passwords; enable IMAP in the mail settings),
   then «Проверить почту» ("Check mail"). The request is sent via SMTP and the reply is received via IMAP — with the same login and password.
3. Background update: JobScheduler, every 30 min (no more often than every 15), Wi-Fi only and with a normal battery level.

## How the update works
Only new records are appended (by ID); once a day, or on the ⟳ button, the blocks are verified by
CRC32 and only the differing ones are fixed — this spares the flash memory. If there is no server on the network but there is Internet,
the database is updated by e-mail (request `get-weather-db <ID>`, reply with an attachment) - by the same ⟳, in the background, and
automatically while the app is open (interval in the settings, 5 min by default). The request and
reply messages are deleted after processing.

## License

[MIT](../LICENSE), Copyright (C) 2026 Dmitriy Eliseev. Information about dependencies is in
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.en.md).
