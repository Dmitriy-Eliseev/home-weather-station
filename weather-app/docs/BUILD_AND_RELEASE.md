**Русский** · [English](BUILD_AND_RELEASE.en.md)

# Сборка и выпуск приложения

## 1. Требования

* Linux Mint (или другой Linux), JDK 17, Android SDK (платформа 36, build-tools, platform-tools).
* Gradle 9.6.0 (скачивается wrapper-ом), Android Gradle Plugin 9.4.0 (Kotlin встроен в AGP).
* Проект: `compileSdk 36`, `targetSdk 36`, `minSdk 28`, `versionCode 1`, `versionName "1.0.0"`.
* Путь к SDK задаётся в `weather-app/local.properties`: `sdk.dir=/путь/к/Android/Sdk`
  (файл создаётся вручную или Android Studio; в репозиторий не входит и не должен коммититься).

## 2. Первая сборка

```bash
cd weather-app
gradle wrapper --gradle-version 9.6.0      # создаёт ./gradlew
./gradlew assembleDebug                    # app/build/outputs/apk/debug/app-debug.apk
./gradlew installDebug                     # установка на подключённый телефон
```

На телефоне: «Для разработчиков» → «Отладка по USB». Проверка подключения: `adb devices`.

## 3. Работа без доступа к серверам Google

Gradle и плагины скачиваются при первой сборке. Если соединение с Google медленное:

* После одной успешной сборки зависимости остаются в `~/.gradle`; дальше собирайте так:
  ```bash
  ./gradlew --offline installDebug
  ```
* Для переноса на другой компьютер скопируйте каталог `~/.gradle` вместе с проектом.
* Не очищайте `~/.gradle/caches` и `~/.gradle/wrapper`, иначе придётся скачивать заново.

## 4. Release-сборка

```bash
./gradlew --offline assembleRelease        # app/build/outputs/apk/release/app-release.apk
```

Отличия от debug: включены сжатие и обфускация кода (R8/minify и shrink), меньше размер, нет отладочных
меток. По умолчанию release подписывается **отладочным ключом** (`~/.android/debug.keystore`), чтобы проект
собирался сразу после клонирования, без собственного хранилища ключей. Следствия:

* такой APK подходит для установки на свои телефоны; для распространения (в том числе в магазинах приложений)
  подпишите его собственным ключом;
* обновление поверх установленной версии возможно только если подпись та же (тем же debug-ключом).
  Если debug-ключ на другом ПК другой, придётся сначала удалить приложение (данные потеряются).
* Если понадобится собственный ключ: `keytool -genkeypair -v -keystore my.jks -alias weather -keyalg RSA -keysize 2048 -validity 10000`,
  затем добавьте `signingConfigs` в `app/build.gradle.kts` и не теряйте ключ и пароли. Хранилище ключей и пароли
  не коммитьте в репозиторий (`*.jks` и `*.keystore` уже в `.gitignore`).

Файл `app/build/outputs/mapping/release/mapping.txt` расшифровывает стек вызовов после обфускации;
сохраняйте его для каждой выпущенной версии.

## 5. Выпуск новой версии

1. Увеличить `versionCode` (целое число, всегда растёт) и при желании `versionName` в `app/build.gradle.kts`.
2. Пройти [TESTING_CHECKLIST.md](TESTING_CHECKLIST.md).
3. `./gradlew --offline assembleRelease`.
4. Установить: `adb install -r app/build/outputs/apk/release/app-release.apk`
   (`-r` сохраняет данные и настройки).
5. Сохранить `mapping.txt` и сам APK рядом с номером версии.

## 6. Отладка через `adb`

```bash
adb devices                                      # устройство видно?
adb logcat -c                                    # очистить журнал
adb logcat | grep -i weatherstation              # журнал приложения
adb logcat -d AndroidRuntime:E '*:S'             # причины аварий
adb shell dumpsys jobscheduler | grep -A12 ru.weatherstation.app   # состояние фонового задания
adb shell cmd jobscheduler run -f ru.weatherstation.app 1001       # запустить фоновое задание сейчас
adb shell pm clear ru.weatherstation.app         # стереть данные приложения
adb uninstall ru.weatherstation.app              # удалить приложение
```

## 7. Сервер `weather-base`

```bash
cd weather-base
make && make test              # сборка и тесты
sudo make install              # установка в /usr/local/bin, systemd-служба с watchdog
make status | make logs | make restart | make stop
sudo make uninstall
```

Переменные окружения службы: `WEATHER_DB` (путь к базе, по умолчанию `/weather_fs/weather_data.db`),
`WEATHER_BASE_PORT` (8753), `WEATHER_BASE_BIND`, `WEATHER_PRESSURE_UNIT` (`mmhg`), `WEATHER_BASE_RESCAN`.
Подробности — [`weather-base/README.md`](../../weather-base/README.md).

## 8. Частые проблемы сборки

| Проблема | Решение |
|---|---|
| `SDK location not found` | Создайте `local.properties` с `sdk.dir=…`. |
| Плагин AGP не найден / долгая загрузка | Повторите сборку; затем используйте `--offline`. |
| `Unsupported class file major version` | Используется не JDK 17: `java -version`, `JAVA_HOME`. |
| `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | Другая подпись: `adb uninstall ru.weatherstation.app`. |
| Телефон не виден в `adb devices` | Разрешите отладку на телефоне, смените кабель/порт USB. |
