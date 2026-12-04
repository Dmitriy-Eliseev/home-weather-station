/*
 * Program:   weather-app
 * File:      Fmt.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import java.util.Calendar
import java.util.Locale

/** Форматирование чисел и дат так же, как в веб-интерфейсе (русская локаль, местное время устройства). */
object Fmt {
    private val RU_DATE = Regex("^(\\d{2})\\.(\\d{2})\\.(\\d{4})$")
    private val NEG_ZERO = Regex("^-0(\\.0+)?$")

    private fun pad(n: Int): String = if (n < 10) "0$n" else n.toString()

    /** Число с запятой и настоящим минусом; NaN/бесконечность - тире. */
    fun num(v: Double, dec: Int): String {
        if (v.isNaN() || v.isInfinite()) return "—"
        var s = String.format(Locale.US, "%." + dec + "f", v)
        if (NEG_ZERO.matches(s)) s = s.substring(1)
        return s.replace("-", "−").replace(".", ",")
    }

    private fun cal(ts: Long): Calendar {
        val c = Calendar.getInstance()
        c.timeInMillis = ts * 1000L
        return c
    }

    fun date(ts: Long): String {
        val c = cal(ts)
        return pad(c.get(Calendar.DAY_OF_MONTH)) + "." + pad(c.get(Calendar.MONTH) + 1) + "." + c.get(Calendar.YEAR)
    }

    fun time(ts: Long): String {
        val c = cal(ts)
        return pad(c.get(Calendar.HOUR_OF_DAY)) + ":" + pad(c.get(Calendar.MINUTE)) + ":" + pad(c.get(Calendar.SECOND))
    }

    fun hm(ts: Long): String {
        val c = cal(ts)
        return pad(c.get(Calendar.HOUR_OF_DAY)) + ":" + pad(c.get(Calendar.MINUTE))
    }

    fun dt(ts: Long): String = date(ts) + " " + time(ts)

    /** Длительность словами: "2 ч 5 мин", "3 дн. 4 ч". */
    fun dur(seconds: Long): String {
        val sec = if (seconds < 0) 0L else seconds
        val d = sec / 86400
        val h = sec % 86400 / 3600
        val m = sec % 3600 / 60
        if (d > 0) return "$d дн." + (if (h > 0) " $h ч" else "")
        if (h > 0) return "$h ч" + (if (m > 0) " $m мин" else "")
        if (m > 0) return "$m мин"
        return "меньше минуты"
    }

    fun bucket(sec: Int): String = if (sec >= 3600) "${sec / 3600} ч" else "${sec / 60} мин"

    // ---- Даты вида ДД.ММ.ГГГГ <-> ISO (ГГГГ-ММ-ДД) ----

    /** "ДД.ММ.ГГГГ" -> "ГГГГ-ММ-ДД" или null, если дата некорректна. */
    fun parseRu(s: String): String? {
        val m = RU_DATE.find(s.trim()) ?: return null
        val d = m.groupValues[1].toInt()
        val mo = m.groupValues[2].toInt()
        val y = m.groupValues[3].toInt()
        if (y < 2000 || y > 2099 || mo < 1 || mo > 12 || d < 1) return null
        val c = Calendar.getInstance()
        c.isLenient = false
        c.clear()
        c.set(y, mo - 1, d)
        try {
            c.timeInMillis
        } catch (e: IllegalArgumentException) {
            return null
        }
        return y.toString() + "-" + pad(mo) + "-" + pad(d)
    }

    fun isoToRu(iso: String): String = iso.substring(8, 10) + "." + iso.substring(5, 7) + "." + iso.substring(0, 4)

    fun tsToIso(ts: Long): String {
        val c = cal(ts)
        return c.get(Calendar.YEAR).toString() + "-" + pad(c.get(Calendar.MONTH) + 1) + "-" + pad(c.get(Calendar.DAY_OF_MONTH))
    }

    private fun isoMoment(iso: String, h: Int, mi: Int, s: Int): Long {
        val p = iso.split("-")
        val c = Calendar.getInstance()
        c.clear()
        c.set(p[0].toInt(), p[1].toInt() - 1, p[2].toInt(), h, mi, s)
        return c.timeInMillis / 1000L
    }

    fun isoStart(iso: String): Long = isoMoment(iso, 0, 0, 0)
    fun isoEnd(iso: String): Long = isoMoment(iso, 23, 59, 59)

    /** Начало текущих суток (местное время устройства). */
    fun startOfDay(now: Long): Long {
        val c = cal(now)
        c.set(Calendar.HOUR_OF_DAY, 0)
        c.set(Calendar.MINUTE, 0)
        c.set(Calendar.SECOND, 0)
        c.set(Calendar.MILLISECOND, 0)
        return c.timeInMillis / 1000L
    }
}
