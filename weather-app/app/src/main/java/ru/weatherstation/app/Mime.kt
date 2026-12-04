/*
 * Program:   weather-app
 * File:      Mime.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.charset.Charset
import java.util.Base64

/** Лист структуры письма (часть MIME). */
class MimePart(
    /** Номер части для IMAP: "1", "2", "1.2". */
    val number: String,
    val type: String,
    val subtype: String,
    val params: Map<String, String>,
    val encoding: String,
    val size: Long,
    val disposition: String?,
    val dispParams: Map<String, String>,
) {
    val isAttachment: Boolean get() = disposition == "attachment"
    val fileName: String? get() = dispParams["filename"] ?: params["name"]
}

/** Разбор ответа IMAP BODYSTRUCTURE и декодирование тела письма. */
object Mime {

    private class Parser(private val s: String, var i: Int) {
        private fun skipWs() {
            while (i < s.length && s[i] == ' ') i++
        }

        fun parse(): Any? {
            skipWs()
            if (i >= s.length) throw IOException("Неожиданный конец структуры письма")
            val c = s[i]
            if (c == '(') {
                i++
                val list = ArrayList<Any?>()
                while (true) {
                    skipWs()
                    if (i >= s.length) throw IOException("Неожиданный конец структуры письма")
                    if (s[i] == ')') {
                        i++
                        return list
                    }
                    list.add(parse())
                }
            }
            if (c == '"') {
                i++
                val sb = StringBuilder()
                while (i < s.length && s[i] != '"') {
                    if (s[i] == '\\' && i + 1 < s.length) i++
                    sb.append(s[i])
                    i++
                }
                i++
                return sb.toString()
            }
            val st = i
            while (i < s.length && s[i] != ' ' && s[i] != ')' && s[i] != '(') i++
            if (i == st) {
                i++
                return null
            }
            val atom = s.substring(st, i)
            return if (atom.equals("NIL", ignoreCase = true)) null else atom
        }
    }

    private fun paramMap(x: Any?): Map<String, String> {
        val l = x as? List<*> ?: return emptyMap()
        val m = HashMap<String, String>()
        var i = 0
        while (i + 1 < l.size) {
            val k = l[i] as? String
            val v = l[i + 1] as? String
            if (k != null && v != null) m[k.lowercase()] = v
            i += 2
        }
        return m
    }

    private fun collect(node: List<*>, prefix: String, out: MutableList<MimePart>) {
        if (node.isNotEmpty() && node[0] is List<*>) {
            var idx = 1
            for (child in node) {
                if (child !is List<*>) break
                collect(child, if (prefix.isEmpty()) idx.toString() else "$prefix.$idx", out)
                idx++
            }
            return
        }
        val number = if (prefix.isEmpty()) "1" else prefix
        fun str(i: Int): String = (node.getOrNull(i) as? String) ?: ""
        var disp: String? = null
        var dispParams: Map<String, String> = emptyMap()
        for (k in 7 until node.size) {
            val e = node[k]
            if (e is List<*> && e.isNotEmpty()) {
                val first = e[0]
                if (first is String && (first.equals("attachment", true) || first.equals("inline", true))) {
                    disp = first.lowercase()
                    dispParams = paramMap(e.getOrNull(1))
                    break
                }
            }
        }
        out.add(
            MimePart(
                number, str(0).uppercase(), str(1).uppercase(), paramMap(node.getOrNull(2)),
                str(5).uppercase(), str(6).toLongOrNull() ?: 0L, disp, dispParams,
            )
        )
    }

    /** [line] - строка ответа IMAP, содержащая "BODYSTRUCTURE (...)". Возвращает все листья. */
    fun parseStructure(line: String): List<MimePart> {
        val at = line.indexOf("BODYSTRUCTURE", ignoreCase = true)
        if (at < 0) throw IOException("В ответе сервера нет структуры письма")
        val start = line.indexOf('(', at)
        if (start < 0) throw IOException("В ответе сервера нет структуры письма")
        val root = Parser(line, start).parse() as? List<*> ?: throw IOException("Не удалось разобрать структуру письма")
        val out = ArrayList<MimePart>()
        collect(root, "", out)
        return out
    }

    private fun hex(b: Int): Int = when (b.toChar()) {
        in '0'..'9' -> b - '0'.code
        in 'A'..'F' -> b - 'A'.code + 10
        in 'a'..'f' -> b - 'a'.code + 10
        else -> -1
    }

    private fun decodeQp(src: ByteArray): ByteArray {
        val out = ByteArrayOutputStream(src.size)
        var i = 0
        while (i < src.size) {
            val b = src[i].toInt() and 0xFF
            if (b != '='.code) {
                out.write(b)
                i++
                continue
            }
            if (i + 2 < src.size && hex(src[i + 1].toInt()) >= 0 && hex(src[i + 2].toInt()) >= 0) {
                out.write(hex(src[i + 1].toInt()) * 16 + hex(src[i + 2].toInt()))
                i += 3
            } else if (i + 1 < src.size && src[i + 1] == '\n'.code.toByte()) {
                i += 2                                   // мягкий перенос
            } else if (i + 2 < src.size && src[i + 1] == '\r'.code.toByte() && src[i + 2] == '\n'.code.toByte()) {
                i += 3
            } else {
                out.write(b)
                i++
            }
        }
        return out.toByteArray()
    }

    /** Декодирует текстовую часть письма по Content-Transfer-Encoding и кодировке. */
    fun decodeText(bytes: ByteArray, encoding: String, charset: String?): String {
        val raw: ByteArray = when (encoding.uppercase()) {
            "BASE64" -> Base64.getMimeDecoder().decode(bytes)
            "QUOTED-PRINTABLE" -> decodeQp(bytes)
            else -> bytes
        }
        val cs: Charset = try {
            if (charset != null) Charset.forName(charset) else Charsets.UTF_8
        } catch (e: Exception) {
            Charsets.UTF_8
        }
        return String(raw, cs)
    }
}
