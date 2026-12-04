/*
 * Program:   weather-app
 * File:      Forecast.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.database.sqlite.SQLiteDatabase

/** Краткосрочный прогноз по тенденции давления (перенос build_forecast из weather_station.py). */
class Forecast(
    val ok: Boolean,
    val reason: String = "",
    val code: String = "",
    val title: String = "",
    val text: String = "",
    val notes: List<String> = emptyList(),
    val trend: String = "",
    val press: Double = 0.0,
    val pressChange: Double = 0.0,
    /** NaN, если изменение температуры оценить нельзя. */
    val tempChange: Double = Double.NaN,
    val hours: Double = 0.0,
) {
    companion object {
        private const val WINDOW = 3 * 3600L
        private const val MIN_SPAN = 2 * 3600L
        private const val MIN_POINTS = 8
        private const val MAX_AGE = 900L

        private class Pt(val t: Long, val v: Double)

        /** Наклон прямой наименьших квадратов, единиц в час; null, если оценить нельзя. */
        private fun slopePerHour(points: List<Pt>): Double? {
            val n = points.size
            if (n < 2) return null
            val tm = points.sumOf { it.t.toDouble() } / n
            val vm = points.sumOf { it.v } / n
            val den = points.sumOf { (it.t - tm) * (it.t - tm) }
            if (den == 0.0) return null
            return points.sumOf { (it.t - tm) * (it.v - vm) } / den * 3600.0
        }

        fun trendLabel(p3: Double): String = when {
            p3 <= -2.5 -> "быстро падает"
            p3 <= -1.0 -> "падает"
            p3 <= -0.3 -> "медленно падает"
            p3 < 0.3 -> "почти не меняется"
            p3 < 1.0 -> "медленно растёт"
            p3 < 2.5 -> "растёт"
            else -> "быстро растёт"
        }

        private fun precipWord(code: String): String = when (code) {
            "snow" -> "снег"
            "sleet" -> "дождь со снегом"
            else -> "дождь"
        }

        /**
         * rows: (время, давление в мм рт. ст., температура на улице) по возрастанию
         * времени; NaN - нет значения. now - текущее время, с.
         */
        fun build(rows: List<Triple<Long, Double, Double>>, now: Long): Forecast {
            val ptsP = rows.filter { !it.second.isNaN() }.map { Pt(it.first, it.second) }
            val ptsT = rows.filter { !it.third.isNaN() }.map { Pt(it.first, it.third) }
            if (ptsP.size < MIN_POINTS || ptsP.last().t - ptsP.first().t < MIN_SPAN) {
                return Forecast(false, reason = "для прогноза нужны измерения хотя бы за последние 2 часа")
            }
            if (now - ptsP.last().t > MAX_AGE) {
                return Forecast(false, reason = "нет свежих данных от станции")
            }
            val span = ptsP.last().t - ptsP.first().t
            val p3 = (slopePerHour(ptsP) ?: 0.0) * 3.0
            val tail = ptsP.takeLast(5).map { it.v }
            val lvl = tail.sum() / tail.size
            val tOut: Double? = if (ptsT.isNotEmpty()) {
                val tt = ptsT.takeLast(3).map { it.v }
                tt.sum() / tt.size
            } else {
                null
            }
            val st = slopePerHour(ptsT)
            val t3: Double? = if (st != null) st * 3.0 else null

            val precip = when {
                tOut == null -> "rain"
                tOut <= 0.0 -> "snow"
                tOut < 2.0 -> "sleet"
                else -> "rain"
            }
            val word = precipWord(precip)
            val notes = ArrayList<String>()

            val code: String
            val title: String
            val text: String
            if (p3 <= -2.5) {
                code = "storm"
                title = "Резкое ухудшение погоды"
                text = "Давление быстро падает. В ближайшие часы вероятны осадки ($word) и усиление ветра."
            } else if (p3 <= -1.0) {
                if (lvl >= 765) {
                    code = "cloudy"
                    title = "Облачность увеличится"
                    text = "Давление падает, но остаётся высоким: небо затянет, осадки маловероятны."
                } else {
                    code = precip
                    title = "Вероятны осадки"
                    text = "Давление заметно падает: облачность усилится, ожидаются осадки ($word)."
                }
            } else if (p3 <= -0.3) {
                code = "cloudy"
                title = "Облачность увеличится"
                text = if (lvl < 748) {
                    "Давление медленно падает и уже низкое: погода ухудшается, возможны небольшие осадки ($word)."
                } else {
                    "Давление медленно падает: погода постепенно ухудшается, осадки маловероятны."
                }
            } else if (p3 < 0.3) {
                if (lvl >= 762) {
                    code = "clear"
                    title = "Погода без изменений"
                    text = "Давление высокое и устойчивое: сохранится спокойная, преимущественно сухая погода."
                } else if (lvl <= 748) {
                    code = "cloudy"
                    title = "Пасмурно, без резких перемен"
                    text = "Давление низкое и почти не меняется: сохранится облачная погода, местами возможны осадки ($word)."
                } else {
                    code = "partly"
                    title = "Погода без существенных изменений"
                    text = "Давление почти не меняется: резких перемен в ближайшие часы не ожидается."
                }
            } else if (p3 < 1.0) {
                code = "partly"
                title = "Постепенное улучшение"
                text = "Давление медленно растёт: облачность будет уменьшаться, осадки маловероятны."
            } else if (p3 < 2.5) {
                code = "clear"
                title = "Улучшение погоды"
                text = "Давление растёт: ожидается прояснение, осадки прекратятся."
            } else {
                code = "clear"
                title = "Быстрое прояснение"
                text = "Давление быстро растёт: погода быстро улучшается, возможны порывистый ветер и похолодание."
            }

            if (t3 != null) {
                if (t3 >= 2.0) notes.add("Температура на улице заметно растёт.")
                else if (t3 <= -2.0) notes.add("Температура на улице заметно падает.")
            }
            if (code == "sleet") notes.add("При температуре около нуля возможен гололёд.")

            return Forecast(
                ok = true,
                code = code,
                title = title,
                text = text,
                notes = notes,
                trend = trendLabel(p3),
                press = Math.round(lvl * 100.0) / 100.0,
                pressChange = Math.round(p3 * 100.0) / 100.0,
                tempChange = if (t3 != null) Math.round(t3 * 100.0) / 100.0 else Double.NaN,
                hours = Math.round(span / 3600.0 * 10.0) / 10.0,
            )
        }

        /** Прогноз по локальной базе. */
        fun compute(db: SQLiteDatabase, k: Double, now: Long): Forecast {
            var last = 0L
            db.rawQuery("SELECT MAX(\"Timestamp\") FROM ${Proto.TABLE}", null).use { c ->
                if (c.moveToFirst() && !c.isNull(0)) last = c.getLong(0)
            }
            if (last == 0L) return Forecast(false, reason = "в базе пока нет данных")
            val rows = ArrayList<Triple<Long, Double, Double>>()
            val sql = "SELECT \"Timestamp\", \"BMP280_press\", \"DS18B20_temp\" FROM ${Proto.TABLE} " +
                "WHERE \"Timestamp\" BETWEEN ${last - WINDOW} AND $last ORDER BY \"Timestamp\""
            db.rawQuery(sql, null).use { c ->
                while (c.moveToNext()) {
                    val p = if (c.isNull(1)) Double.NaN else Queries.round(c.getDouble(1) * k, 3)
                    val o = if (c.isNull(2)) Double.NaN else Queries.round(c.getDouble(2), 3)
                    rows.add(Triple(c.getLong(0), p, o))
                }
            }
            return build(rows, now)
        }
    }
}
