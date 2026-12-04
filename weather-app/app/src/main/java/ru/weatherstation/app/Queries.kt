/*
 * Program:   weather-app
 * File:      Queries.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

/** Описание одного показателя (как METRICS в веб-интерфейсе). */
class Metric(
    val key: String,
    val title: String,
    val unit: String,
    val minSpan: Double,
    val column: String,
)

object Metrics {
    val ALL: List<Metric> = listOf(
        Metric("out", "Температура на улице", "°C", 2.0, "DS18B20_temp"),
        Metric("press", "Атмосферное давление", "мм рт. ст.", 2.0, "BMP280_press"),
        Metric("hum", "Влажность воздуха", "%", 5.0, "HTU21D_hum"),
        Metric("in", "Температура в помещении", "°C", 2.0, "BMP280_HTU21D_avg_temp"),
    )
    const val OUT = 0
    const val PRESS = 1
    const val HUM = 2
    const val IN = 3

    fun byKey(key: String): Metric? = ALL.firstOrNull { it.key == key }
    fun indexOf(key: String): Int = ALL.indexOfFirst { it.key == key }
}

/** Последнее измерение. Отсутствующие значения - NaN. */
class Latest(val ts: Long, val values: DoubleArray)

class MetricStats(val min: Double, val avg: Double, val max: Double)

class Stats(
    val from: Long,
    val to: Long,
    val count: Int,
    val first: Long,
    val last: Long,
    val metrics: List<MetricStats>,
)

/** Данные для графика одного показателя. min/max - null, если точки не усреднялись. */
class ChartData(
    val t: LongArray,
    val avg: DoubleArray,
    val min: DoubleArray?,
    val max: DoubleArray?,
    val bucket: Int,
)

/** Данные всех графиков за период. */
class Series(val bucket: Int, val t: LongArray, val charts: List<ChartData>) {
    fun chart(metricIndex: Int): ChartData = charts[metricIndex]
}

/**
 * Запросы к локальной базе: перенос логики weather_station.py
 * (/api/latest, /api/stats, /api/series, /api/info).
 */
object Queries {
    private const val MAX_POINTS = 800
    private const val RAW_STEP_LIMIT = 150
    private val NICE_BUCKETS = intArrayOf(
        300, 600, 900, 1200, 1800, 3600, 7200, 10800, 14400, 21600, 43200, 86400
    )
    private const val HPA_TO_MMHG = 0.750062

    private fun nan(c: Cursor, i: Int): Double = if (c.isNull(i)) Double.NaN else c.getDouble(i)

    /** Округление до [digits] знаков, NaN остаётся NaN. */
    fun round(v: Double, digits: Int): Double {
        if (v.isNaN() || v.isInfinite()) return Double.NaN
        val f = 10.0.pow(digits)
        return Math.round(v * f) / f
    }

    private fun col(m: Metric): String = "\"" + m.column + "\""

    /** Первая и последняя метки времени в базе; null, если база пуста. */
    fun range(db: SQLiteDatabase): Pair<Long, Long>? {
        db.rawQuery("SELECT MIN(\"Timestamp\"), MAX(\"Timestamp\") FROM ${Proto.TABLE}", null).use { c ->
            if (c.moveToFirst() && !c.isNull(0) && !c.isNull(1)) return Pair(c.getLong(0), c.getLong(1))
        }
        return null
    }

    /** Коэффициент пересчёта давления из единиц базы в мм рт. ст. */
    fun pressureFactor(db: SQLiteDatabase, unit: String): Double {
        when (unit) {
            "mmhg" -> return 1.0
            "hpa" -> return HPA_TO_MMHG
            "pa" -> return HPA_TO_MMHG / 100.0
        }
        // auto: определяем по порядку величины самого свежего значения
        val sql = "SELECT ${col(Metrics.ALL[Metrics.PRESS])} FROM ${Proto.TABLE} " +
            "WHERE ${col(Metrics.ALL[Metrics.PRESS])} IS NOT NULL ORDER BY \"Timestamp\" DESC LIMIT 1"
        db.rawQuery(sql, null).use { c ->
            if (!c.moveToFirst()) return 1.0
            val v = c.getDouble(0)
            return when {
                v > 20000 -> HPA_TO_MMHG / 100.0
                v > 850 -> HPA_TO_MMHG
                else -> 1.0
            }
        }
    }

    fun latest(db: SQLiteDatabase, k: Double): Latest? {
        val cols = Metrics.ALL.joinToString(",") { col(it) }
        db.rawQuery(
            "SELECT \"Timestamp\", $cols FROM ${Proto.TABLE} ORDER BY \"Timestamp\" DESC LIMIT 1", null
        ).use { c ->
            if (!c.moveToFirst()) return null
            val v = DoubleArray(Metrics.ALL.size)
            for (i in v.indices) {
                val f = if (i == Metrics.PRESS) k else 1.0
                v[i] = round(nan(c, 1 + i) * f, 2)
            }
            return Latest(c.getLong(0), v)
        }
    }

    fun stats(db: SQLiteDatabase, t0: Long, t1: Long, k: Double): Stats {
        val aggs = Metrics.ALL.joinToString(",") { "MIN(${col(it)}), AVG(${col(it)}), MAX(${col(it)})" }
        val sql = "SELECT COUNT(*), MIN(\"Timestamp\"), MAX(\"Timestamp\"), $aggs " +
            "FROM ${Proto.TABLE} WHERE \"Timestamp\" BETWEEN $t0 AND $t1"
        db.rawQuery(sql, null).use { c ->
            c.moveToFirst()
            val count = c.getInt(0)
            val list = ArrayList<MetricStats>()
            for (i in Metrics.ALL.indices) {
                val f = if (i == Metrics.PRESS) k else 1.0
                val b = 3 + i * 3
                list.add(
                    MetricStats(
                        round(nan(c, b) * f, 3),
                        round(nan(c, b + 1) * f, 3),
                        round(nan(c, b + 2) * f, 3),
                    )
                )
            }
            return Stats(
                t0, t1, count,
                if (count > 0) c.getLong(1) else 0L,
                if (count > 0) c.getLong(2) else 0L,
                list,
            )
        }
    }

    /** Размер интервала усреднения, с (0 - показывать сырые данные). */
    fun pickBucket(span: Long, count: Int): Int {
        if (span <= MAX_POINTS.toLong() * RAW_STEP_LIMIT && count <= 1500) return 0
        val need = ceil(max(span, 1L).toDouble() / MAX_POINTS).toLong()
        for (b in NICE_BUCKETS) if (b >= need) return b
        return (ceil(need / 86400.0).toLong() * 86400L).toInt()
    }

    private fun emptySeries(): Series = Series(
        0, LongArray(0),
        Metrics.ALL.map { ChartData(LongArray(0), DoubleArray(0), null, null, 0) },
    )

    fun series(db: SQLiteDatabase, t0: Long, t1: Long, k: Double): Series {
        val n = Metrics.ALL.size
        var cnt = 0
        var first = 0L
        var last = 0L
        db.rawQuery(
            "SELECT COUNT(*), MIN(\"Timestamp\"), MAX(\"Timestamp\") FROM ${Proto.TABLE} " +
                "WHERE \"Timestamp\" BETWEEN $t0 AND $t1", null
        ).use { c ->
            if (c.moveToFirst()) {
                cnt = c.getInt(0)
                if (cnt > 0) {
                    first = c.getLong(1)
                    last = c.getLong(2)
                }
            }
        }
        if (cnt == 0) return emptySeries()
        val bucket = pickBucket(last - first, cnt)
        val ts = ArrayList<Long>()
        val avg = List(n) { ArrayList<Double>() }
        val mn = List(n) { ArrayList<Double>() }
        val mx = List(n) { ArrayList<Double>() }
        if (bucket == 0) {
            val cols = Metrics.ALL.joinToString(",") { col(it) }
            db.rawQuery(
                "SELECT \"Timestamp\", $cols FROM ${Proto.TABLE} " +
                    "WHERE \"Timestamp\" BETWEEN $t0 AND $t1 ORDER BY \"Timestamp\"", null
            ).use { c ->
                while (c.moveToNext()) {
                    ts.add(c.getLong(0))
                    for (i in 0 until n) {
                        val f = if (i == Metrics.PRESS) k else 1.0
                        avg[i].add(round(nan(c, 1 + i) * f, 2))
                    }
                }
            }
        } else {
            // Каждый интервал - отдельный запрос по индексу времени: память не растёт.
            val aggs = Metrics.ALL.joinToString(",") { "AVG(${col(it)}), MIN(${col(it)}), MAX(${col(it)})" }
            var b = first / bucket
            val bLast = last / bucket
            while (b <= bLast) {
                val lo = max(b * bucket, t0)
                val hi = min((b + 1) * bucket - 1, t1)
                db.rawQuery(
                    "SELECT COUNT(*), CAST(AVG(\"Timestamp\") AS INTEGER), $aggs FROM ${Proto.TABLE} " +
                        "WHERE \"Timestamp\" BETWEEN $lo AND $hi", null
                ).use { c ->
                    if (c.moveToFirst() && c.getInt(0) > 0) {
                        ts.add(c.getLong(1))
                        for (i in 0 until n) {
                            val f = if (i == Metrics.PRESS) k else 1.0
                            avg[i].add(round(nan(c, 2 + i * 3) * f, 2))
                            mn[i].add(round(nan(c, 3 + i * 3) * f, 2))
                            mx[i].add(round(nan(c, 4 + i * 3) * f, 2))
                        }
                    }
                }
                b++
            }
        }
        val tArr = ts.toLongArray()
        val charts = ArrayList<ChartData>()
        for (i in 0 until n) {
            charts.add(
                ChartData(
                    tArr,
                    avg[i].toDoubleArray(),
                    if (bucket > 0) mn[i].toDoubleArray() else null,
                    if (bucket > 0) mx[i].toDoubleArray() else null,
                    bucket,
                )
            )
        }
        return Series(bucket, tArr, charts)
    }
}
