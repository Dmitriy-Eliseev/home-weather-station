/*
 * Program:   weather-app
 * File:      ChartView.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.Path
import android.view.MotionEvent
import android.view.View
import java.util.Calendar
import java.util.TimeZone
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt

/** Данные для полноэкранного графика (передаются между экранами в памяти процесса). */
object ChartStore {
    @Volatile
    var series: Series? = null
}

/**
 * График показателя на Canvas: линия средних значений, затенённая область мин..макс
 * (для усреднённых данных), разрывы при пропусках, подсказка при касании.
 * Рисование повторяет веб-интерфейс.
 */
class ChartView(context: Context) : View(context) {
    private class Geom(
        val left: Float,
        val top: Float,
        val plotW: Float,
        val plotH: Float,
        val t0: Double,
        val t1: Double,
    )

    private val pal = context.palette()
    private val dens = context.resources.displayMetrics.density
    private val fontScale = context.resources.configuration.fontScale
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val path = Path()

    private var data: ChartData? = null
    private var metricIdx = 0
    private var big = false
    private var hover = -1
    private var geom: Geom? = null

    fun setData(d: ChartData, metricIndex: Int, big: Boolean) {
        this.data = d
        this.metricIdx = metricIndex
        this.big = big
        this.hover = -1
        invalidate()
    }

    // ---------- Деления осей ----------

    private class Ticks(val values: List<Double>, val dec: Int)

    private fun niceTicks(lo: Double, hi: Double, n: Int): Ticks {
        val raw = (hi - lo) / n
        val mag = 10.0.pow(floor(log10(raw)))
        val f = raw / mag
        val step = (if (f <= 1) 1.0 else if (f <= 2) 2.0 else if (f <= 5) 5.0 else 10.0) * mag
        val dec = max(0, (-floor(log10(step) + 1e-9)).toInt())
        val ticks = ArrayList<Double>()
        var v = ceil(lo / step - 1e-9) * step
        while (v <= hi + step * 1e-9) {
            ticks.add(Queries.round(v, dec + 2))
            v += step
        }
        return Ticks(ticks, dec)
    }

    private class TimeTicks(val values: List<Long>, val step: Long)

    private fun timeTicks(t0: Long, t1: Long, maxTicks: Int): TimeTicks {
        val steps = longArrayOf(
            60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200,
            86400, 172800, 604800, 1209600, 2592000,
        )
        val span = t1 - t0
        var step = steps[steps.size - 1]
        for (s in steps) {
            if (span.toDouble() / s <= maxTicks) {
                step = s
                break
            }
        }
        val ticks = ArrayList<Long>()
        if (step < 86400L) {
            val off = TimeZone.getDefault().getOffset(t0 * 1000L) / 1000L
            var t = ceil((t0 + off).toDouble() / step).toLong() * step - off
            while (t <= t1) {
                ticks.add(t)
                t += step
            }
        } else {
            val c = Calendar.getInstance()
            c.timeInMillis = t0 * 1000L
            c.set(Calendar.HOUR_OF_DAY, 0)
            c.set(Calendar.MINUTE, 0)
            c.set(Calendar.SECOND, 0)
            c.set(Calendar.MILLISECOND, 0)
            if (c.timeInMillis / 1000L < t0) c.add(Calendar.DAY_OF_MONTH, 1)
            val days = (step / 86400L).toInt()
            while (c.timeInMillis / 1000L <= t1) {
                ticks.add(c.timeInMillis / 1000L)
                c.add(Calendar.DAY_OF_MONTH, days)
            }
        }
        return TimeTicks(ticks, step)
    }

    // ---------- Рисование ----------

    private fun withAlpha(color: Int, alpha: Int): Int = (color and 0x00FFFFFF) or (alpha shl 24)

    private fun drawMid(c: Canvas, s: String, x: Float, yCenter: Float) {
        val fm = paint.fontMetrics
        c.drawText(s, x, yCenter - (fm.ascent + fm.descent) / 2f, paint)
    }

    private fun drawTop(c: Canvas, s: String, x: Float, yTop: Float) {
        val fm = paint.fontMetrics
        c.drawText(s, x, yTop - fm.ascent, paint)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val d = data ?: return
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return
        val metric = Metrics.ALL[metricIdx]
        val col = pal.metric(metricIdx)
        val n = d.t.size
        val fs = (if (big) 13f else 11f) * dens * fontScale
        val dash = DashPathEffect(floatArrayOf(4f * dens, 4f * dens), 0f)

        paint.reset()
        paint.isAntiAlias = true
        paint.textSize = fs

        // диапазон значений по оси Y
        var lo = Double.POSITIVE_INFINITY
        var hi = Double.NEGATIVE_INFINITY
        val mn = d.min
        val mx = d.max
        for (i in 0 until n) {
            val a = d.avg[i]
            if (a.isNaN()) continue
            val l = if (mn != null && !mn[i].isNaN()) mn[i] else a
            val hh = if (mx != null && !mx[i].isNaN()) mx[i] else a
            if (l < lo) lo = l
            if (hh > hi) hi = hh
        }
        if (lo.isInfinite()) {
            paint.color = pal.axis
            paint.textAlign = Paint.Align.CENTER
            drawMid(canvas, "Нет данных", w / 2f, h / 2f)
            geom = null
            return
        }
        var span = hi - lo
        if (span < metric.minSpan) {
            val mid = (hi + lo) / 2
            lo = mid - metric.minSpan / 2
            hi = mid + metric.minSpan / 2
            span = metric.minSpan
        }
        lo -= span * 0.08
        hi += span * 0.08
        if (metric.key == "hum") {
            lo = max(0.0, lo)
            hi = min(100.0, hi)
        }

        val top = 12f * dens
        val bottom = fs * 2f + 14f * dens
        val right = 14f * dens
        val plotH = h - top - bottom
        val yt = niceTicks(lo, hi, max(3, floor(plotH / ((if (big) 55f else 42f) * dens)).toInt()))
        val yLabels = yt.values.map { Fmt.num(it, yt.dec) }
        var lw = 0f
        for (s in yLabels) lw = max(lw, paint.measureText(s))
        val left = ceil(lw) + 14f * dens
        val plotW = w - left - right
        if (plotW < 40f * dens || plotH < 40f * dens) return

        var t0 = d.t[0].toDouble()
        var t1 = d.t[n - 1].toDouble()
        if (t1 - t0 < 120) {
            t0 -= 60
            t1 += 60
        }
        fun px(t: Double): Float = (left + (t - t0) / (t1 - t0) * plotW).toFloat()
        fun py(v: Double): Float = (top + (hi - v) / (hi - lo) * plotH).toFloat()
        geom = Geom(left, top, plotW, plotH, t0, t1)

        // сетка и подписи по Y
        paint.style = Paint.Style.STROKE
        paint.strokeWidth = 1f * dens
        paint.color = pal.grid
        for (v in yt.values) {
            val y = Math.round(py(v)) + 0.5f
            canvas.drawLine(left, y, left + plotW, y, paint)
        }
        paint.style = Paint.Style.FILL
        paint.color = pal.axis
        paint.textAlign = Paint.Align.RIGHT
        for (k in yt.values.indices) drawMid(canvas, yLabels[k], left - 8f * dens, py(yt.values[k]))

        // сетка и подписи по X
        val xt = timeTicks(t0.toLong(), t1.toLong(), max(2, floor(plotW / ((if (big) 96f else 84f) * dens)).toInt()))
        paint.style = Paint.Style.STROKE
        paint.color = pal.grid
        for (t in xt.values) {
            val x = Math.round(px(t.toDouble())) + 0.5f
            canvas.drawLine(x, top, x, top + plotH, paint)
        }
        paint.style = Paint.Style.FILL
        paint.color = pal.axis
        paint.textAlign = Paint.Align.CENTER
        val cal = Calendar.getInstance()
        for (k in xt.values.indices) {
            val t = xt.values[k]
            cal.timeInMillis = t * 1000L
            val x = px(t.toDouble())
            val l1: String
            var l2: String? = null
            if (xt.step >= 86400L) {
                l1 = Fmt.date(t)
            } else {
                l1 = Fmt.hm(t)
                if (k == 0 || (cal.get(Calendar.HOUR_OF_DAY) == 0 && cal.get(Calendar.MINUTE) == 0)) l2 = Fmt.date(t)
            }
            val w1 = paint.measureText(l1)
            val cx = min(max(x, left + w1 / 2f - 6f * dens), w - w1 / 2f - 2f * dens)
            drawTop(canvas, l1, cx, top + plotH + 6f * dens)
            if (l2 != null) {
                val w2 = paint.measureText(l2)
                val cx2 = min(max(x, left + w2 / 2f - 6f * dens), w - w2 / 2f - 2f * dens)
                drawTop(canvas, l2, cx2, top + plotH + 6f * dens + fs + 3f * dens)
            }
        }
        paint.style = Paint.Style.STROKE
        paint.color = withAlpha(pal.axis, 128)
        canvas.drawLine(left, top + plotH + 0.5f, left + plotW, top + plotH + 0.5f, paint)

        // сегменты (разрыв линии, если станция молчала)
        val gap = max(d.bucket * 2.5, 330.0)
        val segs = ArrayList<ArrayList<Int>>()
        var cur: ArrayList<Int>? = null
        for (i in 0 until n) {
            if (d.avg[i].isNaN()) {
                cur = null
                continue
            }
            if (cur != null && d.t[i] - d.t[cur[cur.size - 1]] > gap) cur = null
            if (cur == null) {
                cur = ArrayList()
                segs.add(cur)
            }
            cur.add(i)
        }

        canvas.save()
        canvas.clipRect(left, top - 2f * dens, left + plotW, top + plotH + 2f * dens)
        // область мин..макс
        if (mn != null && mx != null) {
            paint.style = Paint.Style.FILL
            paint.color = withAlpha(col, 46)
            for (sg in segs) {
                if (sg.size < 2) continue
                path.reset()
                for (k in sg.indices) {
                    val j = sg[k]
                    val v = if (!mx[j].isNaN()) mx[j] else d.avg[j]
                    if (k == 0) path.moveTo(px(d.t[j].toDouble()), py(v)) else path.lineTo(px(d.t[j].toDouble()), py(v))
                }
                for (k in sg.indices.reversed()) {
                    val j = sg[k]
                    val v = if (!mn[j].isNaN()) mn[j] else d.avg[j]
                    path.lineTo(px(d.t[j].toDouble()), py(v))
                }
                path.close()
                canvas.drawPath(path, paint)
            }
        }
        // линия
        paint.style = Paint.Style.STROKE
        paint.color = col
        paint.strokeWidth = (if (big) 2.5f else 2f) * dens
        paint.strokeJoin = Paint.Join.ROUND
        paint.strokeCap = Paint.Cap.ROUND
        val dots = n * 8f * dens < plotW
        for (sg in segs) {
            path.reset()
            for (k in sg.indices) {
                val j = sg[k]
                if (k == 0) path.moveTo(px(d.t[j].toDouble()), py(d.avg[j])) else path.lineTo(px(d.t[j].toDouble()), py(d.avg[j]))
            }
            canvas.drawPath(path, paint)
            if (dots || sg.size == 1) {
                paint.style = Paint.Style.FILL
                for (j in sg) canvas.drawCircle(px(d.t[j].toDouble()), py(d.avg[j]), (if (big) 3f else 2.4f) * dens, paint)
                paint.style = Paint.Style.STROKE
            }
        }
        canvas.restore()

        // подсказка
        val hv = hover
        if (hv in 0 until n && !d.avg[hv].isNaN()) {
            drawTooltip(canvas, d, hv, metric, col, ::px, ::py, w, fs)
        }
    }

    private fun drawTooltip(
        canvas: Canvas, d: ChartData, hv: Int, metric: Metric, col: Int,
        px: (Double) -> Float, py: (Double) -> Float, w: Float, fs: Float,
    ) {
        val g = geom ?: return
        val hx = px(d.t[hv].toDouble())
        val hy = py(d.avg[hv])
        paint.style = Paint.Style.STROKE
        paint.color = pal.axis
        paint.strokeWidth = 1f * dens
        paint.pathEffect = DashPathEffect(floatArrayOf(4f * dens, 4f * dens), 0f)
        canvas.drawLine(Math.round(hx) + 0.5f, g.top, Math.round(hx) + 0.5f, g.top + g.plotH, paint)
        paint.pathEffect = null
        paint.style = Paint.Style.FILL
        paint.color = col
        canvas.drawCircle(hx, hy, 4.5f * dens, paint)
        paint.style = Paint.Style.STROKE
        paint.color = pal.card
        paint.strokeWidth = 2f * dens
        canvas.drawCircle(hx, hy, 4.5f * dens, paint)

        val mn = d.min
        val mx = d.max
        val lines = ArrayList<String>()
        lines.add(Fmt.dt(d.t[hv]))
        lines.add((if (mn != null) "Среднее: " else "") + Fmt.num(d.avg[hv], 2) + " " + metric.unit)
        if (mn != null && mx != null && !mn[hv].isNaN() && !mx[hv].isNaN()) {
            lines.add("Мин " + Fmt.num(mn[hv], 2) + " · Макс " + Fmt.num(mx[hv], 2))
        }
        paint.style = Paint.Style.FILL
        paint.textAlign = Paint.Align.LEFT
        var bw = 0f
        for (s in lines) bw = max(bw, paint.measureText(s))
        bw += 16f * dens
        val lh = fs + 5f * dens
        val bh = lines.size * lh + 8f * dens
        var bx = if (hx + 12f * dens + bw > w - 4f * dens) hx - 12f * dens - bw else hx + 12f * dens
        if (bx < 4f * dens) bx = 4f * dens
        val by = min(max(hy - bh / 2f, g.top), g.top + g.plotH - bh)
        paint.color = pal.card
        canvas.drawRect(bx + 0.5f, by + 0.5f, bx + 0.5f + bw, by + 0.5f + bh, paint)
        paint.style = Paint.Style.STROKE
        paint.strokeWidth = 1f * dens
        paint.color = pal.line
        canvas.drawRect(bx + 0.5f, by + 0.5f, bx + 0.5f + bw, by + 0.5f + bh, paint)
        paint.style = Paint.Style.FILL
        for (k in lines.indices) {
            paint.color = if (k == 0) pal.axis else pal.text
            drawTop(canvas, lines[k], bx + 8f * dens, by + 5f * dens + k * lh)
        }
    }

    // ---------- Касание ----------

    private fun setHover(x: Float) {
        val g = geom
        val d = data
        var best = -1
        if (g != null && d != null && x >= g.left - 8f * dens && x <= g.left + g.plotW + 8f * dens) {
            val t = g.t0 + (x - g.left) / g.plotW * (g.t1 - g.t0)
            var bd = Double.POSITIVE_INFINITY
            for (i in d.t.indices) {
                if (d.avg[i].isNaN()) continue
                val dist = abs(d.t[i] - t)
                if (dist < bd) {
                    bd = dist
                    best = i
                } else if (dist > bd) {
                    break
                }
            }
        }
        if (best != hover) {
            hover = best
            invalidate()
        }
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (!big) return super.onTouchEvent(event)
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE -> {
                parent?.requestDisallowInterceptTouchEvent(true)
                setHover(event.x)
            }
        }
        return true
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        invalidate()
    }

    @Suppress("unused")
    private fun unusedRound(v: Float): Int = v.roundToInt()
}
