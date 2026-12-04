/*
 * Program:   weather-app
 * File:      MailRequest.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import java.io.File
import java.io.IOException
import java.security.SecureRandom
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone

/**
 * Получение копии базы по почте: письмо "get-weather-db <ID>" -> ответ
 * "<ID> ДД.ММ.ГГГГ ЧЧ:ММ:СС" с вложенной базой. Письма, связанные с запросом,
 * удаляются из ящика после полной обработки.
 */
class MailRequest(
    private val context: Context,
    private val prefs: Prefs,
    /** Общая блокировка записи в локальную базу. */
    private val dbLock: Any,
    private val progress: (String) -> Unit,
    private val cancelled: () -> Boolean,
    /** Вызывается, когда ответ не получен за отведённое время: запрос больше не ожидается. */
    private val abandon: (String) -> Unit,
) {
    private val timeoutMs: Long get() = prefs.mailTimeoutMin.coerceIn(1, 360) * 60_000L
    private val pollMs: Int get() = prefs.mailPollSec.coerceIn(5, 600) * 1000

    class Outcome(val ok: Boolean, val message: String, val updated: Long = 0L)

    private class Found(
        val uids: List<Long>,
        val error: String?,
        val stamp: Long,
        val uid: Long,
        val attachment: MimePart?,
    )

    fun run(): Outcome {
        val problem = checkSettings(prefs)
        if (problem != null) return Outcome(false, problem)

        var id = prefs.pendingId
        var sentMs = prefs.pendingSentMs
        if (id.isEmpty() || System.currentTimeMillis() - sentMs > timeoutMs) {
            id = newId()
            progress("Отправка запроса по почте…")
            // ID запоминаем до отправки: если связь оборвётся уже после передачи письма,
            // ответ на него всё равно будет опознан (а при сбое - удалён как ненужный)
            sentMs = System.currentTimeMillis()
            prefs.pendingId = id
            prefs.pendingSentMs = sentMs
            val smtp = SmtpClient(
                prefs.smtpHost, prefs.smtpPort, prefs.smtpSecurity, prefs.mailUser, prefs.mailPassword
            )
            try {
                smtp.sendText(prefs.fromAddress(), prefs.mailTo, "get-weather-db $id", "get-weather-db $id")
            } catch (e: Exception) {
                if (smtp.dataSent) abandon(id) else clearPending()
                return Outcome(false, "Не удалось отправить письмо: " + (e.message ?: e.javaClass.simpleName))
            }
        } else {
            progress("Проверка ответа на ранее отправленный запрос…")
        }
        return waitForReply(id, sentMs)
    }

    private fun connectImap(): ImapClient {
        val imap = ImapClient(prefs.imapHost, prefs.imapPort, prefs.imapSecurity)
        try {
            imap.connect(prefs.mailUser, prefs.mailPassword)
        } catch (e: Exception) {
            imap.close()
            throw e
        }
        return imap
    }

    private fun waitForReply(id: String, sentMs: Long): Outcome {
        // После перезапуска приложения даём минимум полминуты на проверку.
        val deadline = sentMs + timeoutMs
        var imap: ImapClient? = null
        var lastError = ""
        polls = 0
        try {
            while (true) {
                if (prefs.pendingId != id) return superseded()
                if (cancelled()) {
                    return Outcome(false, "Ожидание остановлено. Ответ будет проверен при следующем обновлении.")
                }
                try {
                    // каждое четвёртое обращение - на новом соединении: так сервер заведомо
                    // видит свежие письма, даже если старый сеанс «залип» (бывает в мобильных сетях)
                    if (polls > 0 && polls % 4 == 0 && imap != null) {
                        imap.close()
                        imap = null
                    }
                    var conn = imap
                    if (conn == null) {
                        progress("Подключение к почте…")
                        conn = connectImap()
                        imap = conn
                    }
                    polls++
                    val found = lookup(conn, id)
                    if (found != null) return finish(conn, id, found)
                    lastError = ""
                    lastErr = ""
                } catch (e: MailAuthException) {
                    return Outcome(false, e.message ?: "Ошибка входа в почту")
                } catch (e: IOException) {
                    lastError = e.message ?: e.javaClass.simpleName
                    lastErr = lastError
                    imap?.close()
                    imap = null
                }
                if (System.currentTimeMillis() >= deadline) {
                    val tail = if (lastError.isNotEmpty()) " Последняя ошибка: $lastError." else ""
                    abandon(id)
                    return Outcome(
                        false,
                        "Ответ не получен за ${prefs.mailTimeoutMin} мин, запрос отменён. " +
                            "Если ответ придёт позже, письмо будет удалено из ящика.$tail"
                    )
                }
                var waited = 0
                while (waited < pollMs) {
                    if (cancelled() || System.currentTimeMillis() >= deadline) break
                    val sec = (System.currentTimeMillis() - sentMs) / 1000L
                    progress("Ожидание ответа от сервера станции… $sec с" + diag())
                    if (prefs.pendingId != id) return superseded()
                    try {
                        Thread.sleep(1000L)
                    } catch (e: InterruptedException) {
                        return Outcome(false, "Ожидание прервано.")
                    }
                    waited += 1000
                }
            }
        } finally {
            imap?.close()
        }
    }

    // Сведения для строки состояния: помогают понять, видит ли приложение ящик и письма.
    private var polls = 0
    private var mailboxCount = -1
    private var matchCount = 0
    private var unreadable = ""
    private var searchError = ""
    private var lastErr = ""

    private fun diag(): String {
        if (polls == 0) return ""
        val sb = StringBuilder(" (проверок: ").append(polls)
        if (mailboxCount >= 0) sb.append(", писем в ящике: ").append(mailboxCount)
        sb.append(", найдено по коду: ").append(matchCount)
        if (unreadable.isNotEmpty()) sb.append(", не распознано: «").append(unreadable).append("»")
        if (searchError.isNotEmpty()) sb.append(", поиск: ").append(searchError.take(60))
        if (lastErr.isNotEmpty()) sb.append(", ошибка: ").append(lastErr.take(80))
        return sb.append(")").toString()
    }

    /** Ищет в ящике ответ на запрос [id]. null - ответа ещё нет. */
    private fun lookup(imap: ImapClient, id: String): Found? {
        imap.noop()
        mailboxCount = imap.select(prefs.mailFolder)
        searchError = ""
        val uids = imap.findMail(id, mailboxCount) { searchError = it }
        matchCount = uids.size
        unreadable = ""
        if (uids.isEmpty()) return null
        for (uid in uids) {
            val parts = imap.parts(uid)
            val textPart = parts.firstOrNull { it.type == "TEXT" && it.subtype == "PLAIN" }
                ?: parts.firstOrNull { it.type == "TEXT" }
            val text = if (textPart != null) {
                Mime.decodeText(imap.fetchBytes(uid, textPart.number), textPart.encoding, textPart.params["charset"])
            } else {
                ""
            }
            // ищем строку ответа среди всех строк письма (а не только в первой)
            val lines = text.lineSequence().map { it.trim() }.filter { it.isNotEmpty() }.toList()
            val first = lines.firstOrNull { it.startsWith(id) }
            if (first == null) {
                unreadable = (lines.firstOrNull() ?: "пустое письмо").take(40)
                continue
            }
            if (first.substring(id.length).trimStart().startsWith("ОШИБКА")) {
                val msg = first.substring(id.length).trim()
                return Found(uids, msg, 0L, uid, null)
            }
            val m = REPLY_LINE.matchEntire(first)
            if (m == null) {
                unreadable = first.take(40)
                continue
            }
            if (m.groupValues[1] != id) continue
            val attachment = parts.firstOrNull { it.isAttachment && it.type != "TEXT" }
                ?: parts.firstOrNull { it.fileName?.endsWith(".db", ignoreCase = true) == true }
                ?: parts.firstOrNull { it.type != "TEXT" && it.type != "MULTIPART" }
            return Found(uids, null, parseStamp(m.groupValues[2]), uid, attachment)
        }
        return null
    }

    private fun parseStamp(s: String): Long {
        return try {
            val fmt = SimpleDateFormat("dd.MM.yyyy HH:mm:ss", Locale.US)
            fmt.timeZone = TimeZone.getTimeZone(prefs.serverTz)
            fmt.isLenient = false
            val d = fmt.parse(s)
            if (d != null) d.time / 1000L else System.currentTimeMillis() / 1000L
        } catch (e: Exception) {
            System.currentTimeMillis() / 1000L
        }
    }

    private fun finish(imap: ImapClient, id: String, found: Found): Outcome {
        if (found.error != null) {
            cleanup(imap, id, found.uids)
            clearPending()
            return Outcome(false, "Сервер станции сообщил об ошибке: " + found.error)
        }
        val part = found.attachment
        if (part == null) {
            cleanup(imap, id, found.uids)
            clearPending()
            return Outcome(false, "В ответе нет вложения с базой данных.")
        }
        if (prefs.pendingId != id) {
            cleanup(imap, id, found.uids)
            return superseded()
        }
        val file = File(context.cacheDir, "reply_$id.db")
        try {
            progress("Загрузка базы данных…")
            imap.fetchToFile(found.uid, part.number, part.encoding, file)
            progress("Проверка полученной базы…")
            try {
                Sync.validateFile(file.path)
            } catch (e: IOException) {
                cleanup(imap, id, found.uids)
                clearPending()
                return Outcome(false, e.message ?: "Полученная база данных некорректна")
            }
            progress("Обновление локальной базы…")
            if (prefs.pendingId != id) {
                cleanup(imap, id, found.uids)
                return superseded()
            }
            val changed = try {
                synchronized(dbLock) { Sync.mergeFile(context, file.path) }
            } catch (e: Exception) {
                cleanup(imap, id, found.uids)
                clearPending()
                return Outcome(false, "Не удалось слить полученную базу: " + (e.message ?: e.javaClass.simpleName))
            }
            if (found.stamp > prefs.lastUpdate) {
                prefs.lastUpdate = found.stamp
                prefs.lastSource = "mail"
            }
            cleanup(imap, id, found.uids)
            clearPending()
            return Outcome(true, "База обновлена по почте (изменено блоков: $changed)", found.stamp)
        } finally {
            file.delete()
        }
    }

    private fun superseded(): Outcome =
        Outcome(true, "База уже обновлена по сети, ответ по почте не требуется. Он будет удалён из ящика, когда придёт.")

    private fun clearPending() {
        prefs.pendingId = ""
        prefs.pendingSentMs = 0L
    }

    /** Удаляет письма запроса и ответа. Сбои здесь не критичны. */
    private fun cleanup(imap: ImapClient, id: String, uids: List<Long>) {
        try {
            imap.deleteUids(uids)
        } catch (e: Exception) {
            // письмо останется в ящике
        }
        try {
            val sent = imap.findFolderByFlag("\\Sent")
            if (sent != null) {
                val n = imap.select(sent)
                imap.deleteUids(imap.findMail(id, n))
            }
        } catch (e: Exception) {
            // копия запроса останется в «Отправленных»
        }
    }

    companion object {
        private val REPLY_LINE = Regex("^(\\S+)\\s+(\\d{2}\\.\\d{2}\\.\\d{4}\\s+\\d{2}:\\d{2}:\\d{2})$")
        private const val ID_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"

        fun newId(): String {
            val rnd = SecureRandom()
            val sb = StringBuilder()
            repeat(6) { sb.append(ID_CHARS[rnd.nextInt(ID_CHARS.length)]) }
            return sb.toString()
        }

        /** Текст проблемы с настройками или null, если всё заполнено. */
        fun checkSettings(p: Prefs): String? {
            if (p.mailTo.isBlank()) return "В настройках не указан адрес, на который отправляется запрос."
            if (p.mailUser.isBlank() || p.mailPassword.isEmpty()) return "В настройках не указаны логин и пароль почты."
            if (p.imapHost.isBlank() || p.smtpHost.isBlank()) return "В настройках не указаны серверы IMAP и SMTP."
            if (p.fromAddress().isBlank()) return "В настройках не указан адрес отправителя."
            return null
        }

        /**
         * Удаляет из ящика письма (ответы и копии запросов в «Отправленных») по ID запросов,
         * ответ на которые уже не нужен.
         */
        fun purge(p: Prefs, ids: List<String>) {
            if (ids.isEmpty()) return
            val imap = ImapClient(p.imapHost, p.imapPort, p.imapSecurity)
            try {
                imap.connect(p.mailUser, p.mailPassword)
                val inbox = imap.select(p.mailFolder)
                for (id in ids) {
                    val uids = imap.findMail(id, inbox)
                    if (uids.isNotEmpty()) imap.deleteUids(uids)
                }
                val sent = imap.findFolderByFlag("\\Sent")
                if (sent != null) {
                    val n = imap.select(sent)
                    for (id in ids) {
                        val uids = imap.findMail(id, n)
                        if (uids.isNotEmpty()) imap.deleteUids(uids)
                    }
                }
            } finally {
                imap.close()
            }
        }

        /** Проверка входа по IMAP и SMTP из настроек. Возвращает null при успехе или текст ошибки. */
        fun testLogin(p: Prefs): String? {
            val problem = checkSettings(p)
            if (problem != null) return problem
            try {
                val imap = ImapClient(p.imapHost, p.imapPort, p.imapSecurity)
                try {
                    imap.connect(p.mailUser, p.mailPassword)
                } finally {
                    imap.close()
                }
            } catch (e: Exception) {
                return "IMAP: " + (e.message ?: e.javaClass.simpleName)
            }
            try {
                SmtpClient(p.smtpHost, p.smtpPort, p.smtpSecurity, p.mailUser, p.mailPassword).testLogin()
            } catch (e: Exception) {
                return "SMTP: " + (e.message ?: e.javaClass.simpleName)
            }
            return null
        }
    }
}
