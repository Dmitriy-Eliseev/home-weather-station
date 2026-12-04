/*
 * Program:   weather-app
 * File:      Tls.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import java.io.BufferedInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import javax.net.ssl.SSLSocket
import javax.net.ssl.SSLSocketFactory

/** Установка соединений с проверкой сертификата и имени сервера. */
object Tls {
    fun open(host: String, port: Int, implicitTls: Boolean, timeoutMs: Int): Socket {
        val plain = Socket()
        try {
            plain.connect(InetSocketAddress(host, port), timeoutMs)
            plain.soTimeout = timeoutMs
            return if (implicitTls) upgrade(plain, host, port, timeoutMs) else plain
        } catch (e: IOException) {
            try {
                plain.close()
            } catch (e2: IOException) {
                // уже закрыт
            }
            throw e
        }
    }

    /** Включает TLS поверх уже установленного соединения (и для STARTTLS). */
    fun upgrade(plain: Socket, host: String, port: Int, timeoutMs: Int): SSLSocket {
        val factory = SSLSocketFactory.getDefault() as SSLSocketFactory
        val s = factory.createSocket(plain, host, port, true) as SSLSocket
        val p = s.sslParameters
        p.endpointIdentificationAlgorithm = "HTTPS"      // проверка имени хоста в сертификате
        s.sslParameters = p
        s.soTimeout = timeoutMs
        s.startHandshake()
        return s
    }
}

/** Построчный обмен с сервером (IMAP/SMTP). */
class LineIo(private var sock: Socket) {
    var input: InputStream = BufferedInputStream(sock.getInputStream(), 16 * 1024)
        private set
    private var output: OutputStream = sock.getOutputStream()

    /** Переключение на другой сокет (после STARTTLS). */
    fun switchTo(newSock: Socket) {
        sock = newSock
        input = BufferedInputStream(newSock.getInputStream(), 16 * 1024)
        output = newSock.getOutputStream()
    }

    fun setTimeout(ms: Int) {
        try {
            sock.soTimeout = ms
        } catch (e: Exception) {
            // сокет уже закрыт
        }
    }

    /** Одна строка без завершающего CRLF. */
    fun readLine(): String {
        val sb = StringBuilder()
        while (true) {
            val b = input.read()
            if (b < 0) throw IOException("Соединение закрыто сервером")
            if (b == '\n'.code) break
            if (b != '\r'.code) sb.append(b.toChar())
            if (sb.length > 1_000_000) throw IOException("Слишком длинная строка в ответе сервера")
        }
        return sb.toString()
    }

    fun write(s: String) {
        output.write(s.toByteArray(Charsets.ISO_8859_1))
        output.flush()
    }

    fun close() {
        try {
            sock.close()
        } catch (e: IOException) {
            // игнорируем
        }
    }
}
