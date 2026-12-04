[Русский](BUILD_AND_RELEASE.md) · **English**

# Building and releasing the app

## 1. Requirements

* Linux Mint (or another Linux), JDK 17, Android SDK (platform 36, build-tools, platform-tools).
* Gradle 9.6.0 (downloaded by the wrapper), Android Gradle Plugin 9.4.0 (Kotlin is built into AGP).
* The project: `compileSdk 36`, `targetSdk 36`, `minSdk 28`, `versionCode 1`, `versionName "1.0.0"`.
* The SDK path is set in `weather-app/local.properties`: `sdk.dir=/path/to/Android/Sdk`
  (the file is created manually or by Android Studio; it is not part of the repository and must not be committed).

## 2. First build

```bash
cd weather-app
gradle wrapper --gradle-version 9.6.0      # creates ./gradlew
./gradlew assembleDebug                    # app/build/outputs/apk/debug/app-debug.apk
./gradlew installDebug                     # install on the connected phone
```

On the phone: "Для разработчиков" ("Developer options") → "Отладка по USB" ("USB debugging"). Check the connection: `adb devices`.

## 3. Working without access to Google servers

Gradle and plugins are downloaded on the first build. If the connection to Google is slow:

* After one successful build the dependencies stay in `~/.gradle`; from then on build like this:
  ```bash
  ./gradlew --offline installDebug
  ```
* To move to another computer, copy the `~/.gradle` directory together with the project.
* Do not clear `~/.gradle/caches` and `~/.gradle/wrapper`, or everything will have to be downloaded again.

## 4. Release build

```bash
./gradlew --offline assembleRelease        # app/build/outputs/apk/release/app-release.apk
```

Differences from debug: code shrinking and obfuscation are enabled (R8/minify and shrink), the size is smaller, and there are no debug
markers. By default release is signed with the **debug key** (`~/.android/debug.keystore`) so that the project
builds right after cloning, without your own keystore. Consequences:

* such an APK is fine for installing on your own phones; for distribution (including app stores)
  sign it with your own key;
* updating over an installed version is possible only if the signature is the same (the same debug key).
  If the debug key on another PC is different, you will have to uninstall the app first (the data will be lost).
* If you need your own key: `keytool -genkeypair -v -keystore my.jks -alias weather -keyalg RSA -keysize 2048 -validity 10000`,
  then add `signingConfigs` to `app/build.gradle.kts` and do not lose the key and passwords. Do not commit the keystore and passwords
  to the repository (`*.jks` and `*.keystore` are already in `.gitignore`).

The file `app/build/outputs/mapping/release/mapping.txt` deobfuscates stack traces;
keep it for every released version.

## 5. Releasing a new version

1. Increase `versionCode` (an integer, always growing) and optionally `versionName` in `app/build.gradle.kts`.
2. Go through [TESTING_CHECKLIST.en.md](TESTING_CHECKLIST.en.md).
3. `./gradlew --offline assembleRelease`.
4. Install: `adb install -r app/build/outputs/apk/release/app-release.apk`
   (`-r` keeps data and settings).
5. Save `mapping.txt` and the APK itself alongside the version number.

## 6. Debugging via `adb`

```bash
adb devices                                      # is the device visible?
adb logcat -c                                    # clear the log
adb logcat | grep -i weatherstation              # the app's log
adb logcat -d AndroidRuntime:E '*:S'             # crash causes
adb shell dumpsys jobscheduler | grep -A12 ru.weatherstation.app   # state of the background job
adb shell cmd jobscheduler run -f ru.weatherstation.app 1001       # run the background job now
adb shell pm clear ru.weatherstation.app         # erase the app data
adb uninstall ru.weatherstation.app              # uninstall the app
```

## 7. The `weather-base` server

```bash
cd weather-base
make && make test              # build and tests
sudo make install              # install to /usr/local/bin, systemd service with watchdog
make status | make logs | make restart | make stop
sudo make uninstall
```

Service environment variables: `WEATHER_DB` (path to the database, `/weather_fs/weather_data.db` by default),
`WEATHER_BASE_PORT` (8753), `WEATHER_BASE_BIND`, `WEATHER_PRESSURE_UNIT` (`mmhg`), `WEATHER_BASE_RESCAN`.
Details — [`weather-base/README.en.md`](../../weather-base/README.en.md).

## 8. Common build problems

| Problem | Solution |
|---|---|
| `SDK location not found` | Create `local.properties` with `sdk.dir=…`. |
| AGP plugin not found / slow download | Repeat the build; then use `--offline`. |
| `Unsupported class file major version` | The JDK in use is not 17: check `java -version`, `JAVA_HOME`. |
| `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | A different signature: `adb uninstall ru.weatherstation.app`. |
| The phone is not visible in `adb devices` | Allow debugging on the phone, change the USB cable/port. |
