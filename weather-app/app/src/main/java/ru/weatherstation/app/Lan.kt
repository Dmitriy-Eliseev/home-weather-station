/*
 * Program:   weather-app
 * File:      Lan.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.Inet6Address
import java.net.InetAddress
import java.net.URL

/** Клиент протокола weather-base (HTTP, порт 8753). Подробности - в PROTOCOL.md. */
class LanClient(private val host: String, private val port: Int) {

    class Info(
        val proto: Int,
        val server: String,
        val time: Long,
        val rows: Long,
        val minId: Long,
        val maxId: Long,
        val maxTs: Long,
        val chunk: Int,
        val pressureUnit: String,
    )

    class Digest(val chunk: Int, val crc: LongArray, val scanAge: Long)

    companion object {
        private val IPV4 = Regex("^\\d{1,3}(\\.\\d{1,3}){3}$")
        private const val NOT_LOCAL =
            "Адрес сервера должен быть в локальной сети (например 192.168.x.x): открытый HTTP разрешён только для неё."

        private fun isLocal(a: InetAddress): Boolean {
            if (a.isSiteLocalAddress || a.isLinkLocalAddress || a.isLoopbackAddress) return true
            // IPv6 ULA fc00::/7
            return a is Inet6Address && (a.address[0].toInt() and 0xFE) == 0xFC
        }

        /**
         * Текст проблемы, если [host] не локальный адрес, иначе null. Открытый HTTP разрешён только
         * для частных адресов (10.x, 172.16-31.x, 192.168.x, link-local, localhost, fc00::/7).
         * [resolve] - ещё и проверить, во что превращается имя (нельзя вызывать в основном потоке).
         */
        fun hostProblem(host: String, resolve: Boolean): String? {
            val h = host.trim().removePrefix("[").removeSuffix("]")
            if (h.isEmpty()) return "Не указан адрес сервера."
            if (IPV4.matches(h) || h.contains(':')) {
                return try {
                    if (isLocal(InetAddress.getByName(h))) null else NOT_LOCAL
                } catch (e: Exception) {
                    "Некорректный адрес сервера."
                }
            }
            val l = h.lowercase()
            val nameOk = !l.contains('.') || l.endsWith(".local") || l.endsWith(".lan") ||
                l.endsWith(".home.arpa") || l.endsWith(".localdomain")
            if (!nameOk) return NOT_LOCAL
            if (resolve) {
                try {
                    for (a in InetAddress.getAllByName(h)) if (!isLocal(a)) return NOT_LOCAL
                } catch (e: Exception) {
                    throw IOException("Не удалось определить адрес сервера: " + (e.message ?: ""))
                }
            }
            return null
        }
    }

    private fun get(path: String, connectTimeoutMs: Int, readTimeoutMs: Int): ByteArray {
        val problem = hostProblem(host, true)
        if (problem != null) throw IOException(problem)
        val h = if (host.contains(':') && !host.startsWith("[")) "[$host]" else host
        val conn = URL("http://$h:$port$path").openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = connectTimeoutMs
            conn.readTimeout = readTimeoutMs
            conn.useCaches = false
            conn.requestMethod = "GET"
            val code = conn.responseCode
            if (code != 200) {
                val err = try {
                    conn.errorStream?.use { String(it.readBytes(), Charsets.UTF_8) } ?: ""
                } catch (e: IOException) {
                    ""
                }
                throw IOException("Сервер ответил HTTP $code" + (if (err.isNotEmpty()) ": $err" else ""))
            }
            return conn.inputStream.use { it.readBytes() }
        } finally {
            conn.disconnect()
        }
    }

    /**
     * Сведения о базе. Короткие тайм-ауты по умолчанию: так же проверяется,
     * есть ли сервер в текущей сети.
     */
    fun info(connectTimeoutMs: Int = 1500, readTimeoutMs: Int = 4000): Info {
        val o = JSONObject(String(get("/v1/info", connectTimeoutMs, readTimeoutMs), Charsets.UTF_8))
        val server = o.optString("server", "")
        if (!server.startsWith("weather-base")) throw IOException("По этому адресу отвечает не weather-base")
        return Info(
            proto = o.getInt("proto"),
            server = server,
            time = o.getLong("time"),
            rows = o.getLong("rows"),
            minId = o.getLong("min_id"),
            maxId = o.getLong("max_id"),
            maxTs = o.getLong("max_ts"),
            chunk = o.getInt("chunk"),
            pressureUnit = o.optString("pressure_unit", "mmhg"),
        )
    }

    /** Записи с ID > [after] (и <= [upto], если задан). */
    fun rows(after: Long, upto: Long? = null, limit: Int = 20000): Proto.Page {
        var q = "/v1/rows?after=$after&limit=$limit"
        if (upto != null) q += "&upto=$upto"
        return Proto.parsePage(get(q, 5000, 30000))
    }

    fun digest(verify: Boolean): Digest {
        val path = if (verify) "/v1/digest?verify=1" else "/v1/digest"
        val o = JSONObject(String(get(path, 5000, 60000), Charsets.UTF_8))
        val arr = o.getJSONArray("crc")
        val crc = LongArray(arr.length()) { arr.getLong(it) }
        return Digest(o.getInt("chunk"), crc, o.optLong("scan_age", 0L))
    }
}
