/*
 * Program:   weather-app
 * File:      Imap.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.util.Base64

/** Минимальный IMAP-клиент: вход, поиск письма по тексту, чтение частей, удаление. */
class ImapClient(
    private val host: String,
    private val port: Int,
    private val security: String,
) {
    class Response(val lines: List<String>, val status: String)

    private var io: LineIo? = null
    private var tagCounter = 0

    /** Поток, отдающий ровно [left] байт литерала и не читающий дальше. */
    private class LimitedInput(private val src: InputStream, private var left: Long) : InputStream() {
        override fun read(): Int {
            if (left <= 0L) return -1
            val b = src.read()
            if (b < 0) throw IOException("Соединение закрыто сервером")
            left--
            return b
        }

        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (left <= 0L) return -1
            val want = if (len.toLong() < left) len else left.toInt()
            val n = src.read(b, off, want)
            if (n < 0) throw IOException("Соединение закрыто сервером")
            left -= n.toLong()
            return n
        }

        /** Дочитывает и отбрасывает остаток литерала. */
        fun drain() {
            val buf = ByteArray(8192)
            while (left > 0L) {
                val want = if (buf.size.toLong() < left) buf.size else left.toInt()
                val n = src.read(buf, 0, want)
                if (n < 0) throw IOException("Соединение закрыто сервером")
                left -= n.toLong()
            }
        }
    }

    private fun quote(s: String): String = "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\""

    fun connect(user: String, password: String) {
        val sock = Tls.open(host, port, security == "ssl", CONNECT_TIMEOUT_MS)
        sock.soTimeout = READ_TIMEOUT_MS
        val c = LineIo(sock)
        io = c
        val greeting = c.readLine()
        if (!greeting.startsWith("* OK") && !greeting.startsWith("* PREAUTH")) {
            throw IOException("Сервер IMAP ответил: $greeting")
        }
        if (security == "starttls") {
            command("STARTTLS")
            val tls = Tls.upgrade(sock, host, port, READ_TIMEOUT_MS)
            c.switchTo(tls)
        }
        try {
            command("LOGIN " + quote(user) + " " + quote(password))
        } catch (e: IOException) {
            throw MailAuthException("Не удалось войти в почту (IMAP): " + (e.message ?: ""))
        }
    }

    /**
     * Отправляет команду и читает ответ до её завершения. Литералы ({N}) попадают в
     * [literal] потоком (так читаются большие вложения); без обработчика они встраиваются
     * в строку ответа в кавычках.
     */
    fun command(cmd: String, literal: ((InputStream, Long) -> Unit)? = null): Response {
        val c = io ?: throw IOException("Нет соединения")
        val tag = "W" + (++tagCounter)
        c.write("$tag $cmd\r\n")
        val lines = ArrayList<String>()
        while (true) {
            val line = readLogical(c, literal)
            if (line.startsWith("$tag ")) {
                val status = line.substring(tag.length + 1)
                if (!status.startsWith("OK", ignoreCase = true)) throw IOException(status)
                return Response(lines, status)
            }
            lines.add(line)
        }
    }

    private fun readLogical(c: LineIo, handler: ((InputStream, Long) -> Unit)?): String {
        val sb = StringBuilder()
        while (true) {
            val part = c.readLine()
            val m = LITERAL.find(part)
            if (m == null) {
                sb.append(part)
                return sb.toString()
            }
            sb.append(part, 0, part.length - m.value.length)
            val n = m.groupValues[1].toLong()
            if (handler != null) {
                val lim = LimitedInput(c.input, n)
                handler(lim, n)
                lim.drain()
                sb.append("\"\"")
            } else {
                if (n > MAX_INLINE_LITERAL) throw IOException("Слишком большой ответ IMAP")
                val buf = ByteArray(n.toInt())
                var off = 0
                while (off < buf.size) {
                    val r = c.input.read(buf, off, buf.size - off)
                    if (r < 0) throw IOException("Соединение закрыто сервером")
                    off += r
                }
                sb.append('"')
                    .append(String(buf, Charsets.ISO_8859_1).replace("\\", "\\\\").replace("\"", "\\\""))
                    .append('"')
            }
        }
    }

    /** Выбирает папку; возвращает число писем в ней (-1, если сервер его не сообщил). */
    fun select(folder: String): Int {
        val r = command("SELECT " + quote(folder))
        for (l in r.lines) {
            val m = EXISTS_LINE.find(l) ?: continue
            return m.groupValues[1].toInt()
        }
        return -1
    }

    fun noop() {
        command("NOOP")
    }

    private fun parseSearch(r: Response): List<Long> {
        val line = r.lines.firstOrNull { it.startsWith("* SEARCH") } ?: return emptyList()
        return line.removePrefix("* SEARCH").trim().split(" ").mapNotNull { it.toLongOrNull() }
    }

    /** UID писем, содержащих [text]. */
    fun searchText(text: String): List<Long> =
        parseSearch(command("UID SEARCH TEXT " + quote(text)))

    /**
     * UID писем, у которых [text] есть в теме или в тексте. Поиск по теме не зависит от
     * полнотекстового индекса сервера, который у некоторых почтовых служб отстаёт от доставки.
     */
    fun searchSubjectOrText(text: String): List<Long> =
        parseSearch(command("UID SEARCH OR SUBJECT " + quote(text) + " TEXT " + quote(text)))

    /**
     * UID писем среди последних [window] в ящике, у которых в теме есть [text]. Не использует
     * поиск сервера (его индекс может отставать от доставки): читаются заголовки напрямую.
     */
    fun uidsBySubject(text: String, total: Int, window: Int = 50): List<Long> {
        if (total <= 0) return emptyList()
        val from = if (total - window + 1 > 1) total - window + 1 else 1
        val r = command("FETCH $from:$total (UID BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
        val out = ArrayList<Long>()
        for (l in r.lines) {
            if (!l.contains(text) || !l.contains("weather-db", ignoreCase = true)) continue
            val m = UID_ITEM.find(l) ?: continue
            out.add(m.groupValues[1].toLong())
        }
        return out
    }

    fun parts(uid: Long): List<MimePart> {
        val r = command("UID FETCH $uid (BODYSTRUCTURE)")
        val line = r.lines.firstOrNull { it.contains("BODYSTRUCTURE", ignoreCase = true) }
            ?: throw IOException("Нет структуры письма")
        return Mime.parseStructure(line)
    }

    /** Содержимое части письма (как есть, без декодирования). Для небольших текстовых частей. */
    fun fetchBytes(uid: Long, part: String, maxBytes: Int = 1 shl 20): ByteArray {
        val bos = ByteArrayOutputStream()
        command("UID FETCH $uid (BODY.PEEK[$part])") { s, n ->
            if (n > maxBytes) throw IOException("Слишком большая часть письма")
            s.copyTo(bos)
        }
        return bos.toByteArray()
    }

    /** Скачивает часть письма в файл, декодируя base64 «на лету» (память не расходуется). */
    fun fetchToFile(uid: Long, part: String, encoding: String, file: File) {
        FileOutputStream(file).use { out ->
            command("UID FETCH $uid (BODY.PEEK[$part])") { s, _ ->
                if (encoding.equals("BASE64", ignoreCase = true)) {
                    Base64.getMimeDecoder().wrap(s).copyTo(out)
                } else {
                    s.copyTo(out)
                }
            }
        }
    }

    private var uidPlus: Boolean? = null

    private fun hasUidPlus(): Boolean {
        val known = uidPlus
        if (known != null) return known
        val v = try {
            command("CAPABILITY").lines.any {
                it.startsWith("* CAPABILITY", ignoreCase = true) && it.contains("UIDPLUS", ignoreCase = true)
            }
        } catch (e: IOException) {
            false
        }
        uidPlus = v
        return v
    }

    /**
     * Помечает письма удалёнными и стирает именно их. Без расширения UIDPLUS общий EXPUNGE
     * выполняется, только если в папке нет других помеченных к удалению писем (чужие не трогаем).
     */
    fun deleteUids(uids: List<Long>) {
        if (uids.isEmpty()) return
        val set = uids.joinToString(",")
        command("UID STORE $set +FLAGS.SILENT (\\Deleted)")
        if (hasUidPlus()) {
            command("UID EXPUNGE $set")
        } else {
            val others = parseSearch(command("UID SEARCH DELETED")).filter { it !in uids }
            if (others.isEmpty()) command("EXPUNGE")
        }
    }

    /** Оставляет из [uids] только письма станции: в теме есть [id] и "Weather-DB"/"get-weather-db". */
    fun filterWeatherSubject(uids: List<Long>, id: String): List<Long> {
        if (uids.isEmpty()) return uids
        val r = command("UID FETCH " + uids.joinToString(",") + " (UID BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
        val out = ArrayList<Long>()
        for (l in r.lines) {
            if (!l.contains(id) || !l.contains("weather-db", ignoreCase = true)) continue
            val m = UID_ITEM.find(l) ?: continue
            out.add(m.groupValues[1].toLong())
        }
        return out
    }

    /**
     * Письма станции с кодом [id]: сначала поиск сервера (результат проверяется по теме, чтобы не
     * тронуть чужие письма), затем, если ничего не найдено, - чтение тем последних писем напрямую.
     * [total] - число писем в выбранной папке (-1, если неизвестно).
     */
    fun findMail(id: String, total: Int, onSearchError: (String) -> Unit = {}): List<Long> {
        var uids: List<Long> = try {
            filterWeatherSubject(searchSubjectOrText(id), id)
        } catch (e: IOException) {
            onSearchError(e.message ?: e.javaClass.simpleName)
            emptyList()
        }
        if (uids.isEmpty() && total != 0) uids = uidsBySubject(id, if (total > 0) total else 50)
        return uids
    }

    /** Имя папки, помеченной служебным атрибутом (например "\\Sent"); null, если нет. */
    fun findFolderByFlag(flag: String): String? {
        val r = command("LIST \"\" \"*\"")
        for (line in r.lines) {
            val m = LIST_LINE.find(line) ?: continue
            if (m.groupValues[1].contains(flag, ignoreCase = true)) {
                val quoted = m.groupValues[2]
                return if (quoted.isNotEmpty()) quoted else m.groupValues[3]
            }
        }
        return null
    }

    fun close() {
        try {
            io?.setTimeout(3000)      // не ждём 40 секунд на уже сломанном соединении
            command("LOGOUT")
        } catch (e: Exception) {
            // соединение могло уже оборваться
        }
        io?.close()
        io = null
    }

    companion object {
        private val UID_ITEM = Regex("\\bUID\\s+(\\d+)", RegexOption.IGNORE_CASE)
        private val EXISTS_LINE = Regex("^\\*\\s+(\\d+)\\s+EXISTS", RegexOption.IGNORE_CASE)
        private const val CONNECT_TIMEOUT_MS = 15000
        private const val READ_TIMEOUT_MS = 40000
        private const val MAX_INLINE_LITERAL = 2_000_000L
        private val LITERAL = Regex("\\{(\\d+)\\+?\\}$")
        private val LIST_LINE = Regex(
            "^\\* LIST \\(([^)]*)\\) (?:\"[^\"]*\"|NIL) (?:\"((?:[^\"\\\\]|\\\\.)*)\"|(\\S+))\\s*$",
            RegexOption.IGNORE_CASE,
        )
    }
}
