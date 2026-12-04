/*
 * Program:   weather-app
 * File:      Prefs.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.content.SharedPreferences

/** Все настройки и небольшие данные состояния приложения. */
class Prefs(context: Context) {
    private val sp: SharedPreferences =
        context.applicationContext.getSharedPreferences("settings", Context.MODE_PRIVATE)

    private fun str(key: String, def: String): String = sp.getString(key, def) ?: def
    private fun putStr(key: String, v: String) { sp.edit().putString(key, v).apply() }
    private fun int(key: String, def: Int): Int = sp.getInt(key, def)
    private fun putInt(key: String, v: Int) { sp.edit().putInt(key, v).apply() }
    private fun bool(key: String, def: Boolean): Boolean = sp.getBoolean(key, def)
    private fun putBool(key: String, v: Boolean) { sp.edit().putBoolean(key, v).apply() }
    private fun long(key: String, def: Long): Long = sp.getLong(key, def)
    private fun putLong(key: String, v: Long) { sp.edit().putLong(key, v).apply() }

    // ---- Сервер в локальной сети ----
    var serverHost: String
        get() = str("server_host", "192.168.3.100")
        set(v) = putStr("server_host", v)
    var serverPort: Int
        get() = int("server_port", 8753)
        set(v) = putInt("server_port", v)
    /** Искать сервер только когда устройство подключено к Wi-Fi/Ethernet (экономит энергию). */
    var lanOnlyWifi: Boolean
        get() = bool("lan_only_wifi", true)
        set(v) = putBool("lan_only_wifi", v)

    // ---- Фоновое обновление ----
    var bgEnabled: Boolean
        get() = bool("bg_enabled", true)
        set(v) = putBool("bg_enabled", v)
    var bgIntervalMin: Int
        get() = int("bg_interval_min", 30)
        set(v) = putInt("bg_interval_min", v)
    /** Через сколько минут после последнего обновления база считается устаревшей. */
    var staleMin: Int
        get() = int("stale_min", 60)
        set(v) = putInt("stale_min", v)

    // ---- Почта ----
    /** Адрес, на который отправляется запрос "get-weather-db <ID>". */
    var mailTo: String
        get() = str("mail_to", "")
        set(v) = putStr("mail_to", v)
    var imapHost: String
        get() = str("imap_host", "imap.yandex.ru")
        set(v) = putStr("imap_host", v)
    var imapPort: Int
        get() = int("imap_port", 993)
        set(v) = putInt("imap_port", v)
    /** "ssl" - сразу TLS, "starttls" - переход на TLS командой STARTTLS. */
    var imapSecurity: String
        get() = str("imap_security", "ssl")
        set(v) = putStr("imap_security", v)
    var smtpHost: String
        get() = str("smtp_host", "smtp.yandex.ru")
        set(v) = putStr("smtp_host", v)
    var smtpPort: Int
        get() = int("smtp_port", 465)
        set(v) = putInt("smtp_port", v)
    var smtpSecurity: String
        get() = str("smtp_security", "ssl")
        set(v) = putStr("smtp_security", v)
    var mailUser: String
        get() = str("mail_user", "")
        set(v) = putStr("mail_user", v)
    /** Пароль хранится в зашифрованном виде (ключ в Android Keystore). */
    var mailPassword: String
        get() = Secrets.decrypt(str("mail_password_enc", ""))
        set(v) = putStr("mail_password_enc", if (v.isEmpty()) "" else Secrets.encrypt(v))
    var mailFrom: String
        get() = str("mail_from", "")
        set(v) = putStr("mail_from", v)
    /** Как часто проверять ящик в ожидании ответа, секунд. */
    var mailPollSec: Int
        get() = int("mail_poll_sec", 15)
        set(v) = putInt("mail_poll_sec", v)
    /** Сколько минут ждать ответ; потом запрос считается ненужным. */
    var mailTimeoutMin: Int
        get() = int("mail_timeout_min", 10)
        set(v) = putInt("mail_timeout_min", v)
    /** Как часто обновлять по почте, пока приложение открыто (минут; отсчёт от конца прошлого обмена). */
    var mailRealtimeMin: Int
        get() = int("mail_realtime_min", 5)
        set(v) = putInt("mail_realtime_min", v)
    /** Разрешить автоматические обновления по почте в мобильной/платной сети (ответ содержит всю базу). */
    var mailAutoMobile: Boolean
        get() = bool("mail_auto_mobile", false)
        set(v) = putBool("mail_auto_mobile", v)
    /** Когда (мс) закончился последний обмен по почте (успешно или нет). */
    var lastMailEndMs: Long
        get() = long("last_mail_end_ms", 0L)
        set(v) = putLong("last_mail_end_ms", v)
    var mailFolder: String
        get() = str("mail_folder", "INBOX")
        set(v) = putStr("mail_folder", v)
    /** Часовой пояс сервера: в письме время указано без пояса. */
    var serverTz: String
        get() = str("server_tz", "Europe/Moscow")
        set(v) = putStr("server_tz", v)

    fun fromAddress(): String = mailFrom.ifBlank { mailUser }

    // ---- Единицы давления в базе (сообщает weather-base) ----
    var serverPressureUnit: String
        get() = str("pressure_unit", "mmhg")
        set(v) = putStr("pressure_unit", v)
    /** "server" (как сообщает сервер), "mmhg", "hpa", "pa" или "auto". */
    var pressureChoice: String
        get() = str("pressure_choice", "server")
        set(v) = putStr("pressure_choice", v)
    /** Единицы, в которых давление хранится в базе (с учётом выбора пользователя). */
    val pressureUnit: String
        get() = if (pressureChoice == "server") serverPressureUnit else pressureChoice

    // ---- Состояние ----
    /** Когда база последний раз обновлена (Unix-время, с); 0 - никогда. */
    var lastUpdate: Long
        get() = long("last_update", 0L)
        set(v) = putLong("last_update", v)
    /** "lan" или "mail". */
    var lastSource: String
        get() = str("last_source", "")
        set(v) = putStr("last_source", v)
    /** Когда (мс) последний раз выполнялась полная сверка содержимого с сервером. */
    var lastVerifyMs: Long
        get() = long("last_verify_ms", 0L)
        set(v) = putLong("last_verify_ms", v)
    /** Код ожидаемого ответа на почтовый запрос и время его отправки (мс). */
    var pendingId: String
        get() = str("pending_id", "")
        set(v) = putStr("pending_id", v)
    var pendingSentMs: Long
        get() = long("pending_sent_ms", 0L)
        set(v) = putLong("pending_sent_ms", v)
    /** ID запросов, ответ на которые уже не нужен: "ID:время_мс,ID:время_мс". */
    var staleIds: String
        get() = str("stale_ids", "")
        set(v) = putStr("stale_ids", v)
}
