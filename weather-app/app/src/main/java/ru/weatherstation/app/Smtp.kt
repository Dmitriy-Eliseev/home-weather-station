/*
 * Program:   weather-app
 * File:      Smtp.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import java.io.IOException
import java.security.SecureRandom
import java.text.SimpleDateFormat
import java.util.Base64
import java.util.Date
import java.util.Locale

/** Ошибка входа в почту (неверный логин/пароль): повторять бессмысленно. */
class MailAuthException(message: String) : IOException(message)

/** Минимальный SMTP-клиент: подключение, вход, отправка одного текстового письма. */
class SmtpClient(
    private val host: String,
    private val port: Int,
    private val security: String,
    private val user: String,
    private val password: String,
) {
    private class Reply(val code: Int, val text: String)

    private var io: LineIo? = null

    private fun readReply(): Reply {
        val c = io ?: throw IOException("Нет соединения")
        val sb = StringBuilder()
        while (true) {
            val line = c.readLine()
            if (sb.isNotEmpty()) sb.append('\n')
            sb.append(line)
            if (line.length < 3) throw IOException("Неожиданный ответ SMTP: $line")
            val code = line.substring(0, 3).toIntOrNull() ?: throw IOException("Неожиданный ответ SMTP: $line")
            if (line.length == 3 || line[3] != '-') return Reply(code, sb.toString())
        }
    }

    private fun send(cmd: String): Reply {
        (io ?: throw IOException("Нет соединения")).write(cmd + "\r\n")
        return readReply()
    }

    private fun expect(r: Reply, vararg codes: Int) {
        if (r.code !in codes) throw IOException("Ответ SMTP: " + r.text.replace('\n', ' '))
    }

    private fun b64(s: String): String = Base64.getEncoder().encodeToString(s.toByteArray(Charsets.UTF_8))

    /** Подключается и входит в учётную запись. */
    private fun open() {
        val sock = Tls.open(host, port, security == "ssl", 15000)
        val c = LineIo(sock)
        io = c
        expect(readReply(), 220)
        var ehlo = send("EHLO localhost")
        expect(ehlo, 250)
        if (security == "starttls") {
            expect(send("STARTTLS"), 220)
            c.switchTo(Tls.upgrade(sock, host, port, 15000))
            ehlo = send("EHLO localhost")
            expect(ehlo, 250)
        }
        val plain = send("AUTH PLAIN " + b64("\u0000" + user + "\u0000" + password))
        if (plain.code == 235) return
        if (plain.code == 502 || plain.code == 504) {
            expect(send("AUTH LOGIN"), 334)
            expect(send(b64(user)), 334)
            val fin = send(b64(password))
            if (fin.code == 235) return
            throw MailAuthException("Ошибка входа в почту (SMTP): " + fin.text.replace('\n', ' '))
        }
        throw MailAuthException("Ошибка входа в почту (SMTP): " + plain.text.replace('\n', ' '))
    }

    private fun close() {
        try {
            io?.write("QUIT\r\n")
        } catch (e: IOException) {
            // не важно
        }
        io?.close()
        io = null
    }

    /** Проверка настроек: подключение и вход без отправки письма. */
    fun testLogin() {
        try {
            open()
        } finally {
            close()
        }
    }

    /** true, если письмо уже начали передавать серверу (дальше результат отправки неизвестен). */
    @Volatile
    var dataSent = false
        private set

    fun sendText(from: String, to: String, subject: String, body: String) {
        dataSent = false
        try {
            open()
            expect(send("MAIL FROM:<$from>"), 250)
            expect(send("RCPT TO:<$to>"), 250, 251)
            expect(send("DATA"), 354)
            val domain = from.substringAfter('@', "localhost")
            val rnd = SecureRandom()
            val msgId = "<" + java.lang.Long.toHexString(System.currentTimeMillis()) +
                java.lang.Long.toHexString(rnd.nextLong() and Long.MAX_VALUE) + "@" + domain + ">"
            val fmt = SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss Z", Locale.US)
            val msg = StringBuilder()
            msg.append("Date: ").append(fmt.format(Date())).append("\r\n")
            msg.append("From: <").append(from).append(">\r\n")
            msg.append("To: <").append(to).append(">\r\n")
            msg.append("Subject: ").append(subject).append("\r\n")
            msg.append("Message-ID: ").append(msgId).append("\r\n")
            msg.append("MIME-Version: 1.0\r\n")
            msg.append("Content-Type: text/plain; charset=utf-8\r\n")
            msg.append("Content-Transfer-Encoding: 7bit\r\n")
            msg.append("\r\n")
            for (line in body.lines()) {
                if (line.startsWith(".")) msg.append('.')       // «dot stuffing»
                msg.append(line).append("\r\n")
            }
            msg.append(".\r\n")
            val c = io ?: throw IOException("Нет соединения")
            dataSent = true
            c.setTimeout(60_000)         // после DATA сервер может отвечать долго
            c.write(msg.toString())
            expect(readReply(), 250)
        } finally {
            close()
        }
    }
}
