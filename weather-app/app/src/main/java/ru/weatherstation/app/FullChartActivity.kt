/*
 * Program:   weather-app
 * File:      FullChartActivity.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.LinearLayout
import android.widget.TextView

/** График на весь экран с подсказкой по касанию. */
class FullChartActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pal = palette()
        Ui.styleSystemBars(this, pal)
        val idx = intent.getIntExtra("metric", 0).coerceIn(0, Metrics.ALL.size - 1)
        val series = ChartStore.series
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(pal.bg)
        root.setPadding(Ui.dp(this, 12), Ui.dp(this, 8), Ui.dp(this, 12), Ui.dp(this, 8))

        val head = LinearLayout(this)
        head.orientation = LinearLayout.HORIZONTAL
        head.gravity = Gravity.CENTER_VERTICAL
        val m = Metrics.ALL[idx]
        val title: TextView = Ui.text(this, m.title + ", " + m.unit, 18f, pal.text, true)
        head.addView(title, LinearLayout.LayoutParams(0, Ui.WRAP, 1f))
        val close = Ui.button(this, pal, "Закрыть", false)
        close.setOnClickListener { finish() }
        head.addView(close)
        root.addView(head, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, Ui.dp(this, 8)))

        if (series == null) {
            root.addView(Ui.message(this, pal, "Данные графика недоступны. Вернитесь назад и откройте график снова."))
        } else {
            val cv = ChartView(this)
            cv.setData(series.chart(idx), idx, true)
            root.addView(cv, LinearLayout.LayoutParams(Ui.MATCH, 0, 1f))
            val info = if (series.bucket > 0) "Точки усреднены по " + Fmt.bucket(series.bucket) + ". " else ""
            root.addView(
                Ui.text(this, info + "Проведите пальцем по графику, чтобы увидеть значения.", 12f, pal.muted),
                Ui.lp(Ui.MATCH, Ui.WRAP, 0, Ui.dp(this, 6), 0, 0),
            )
        }
        // отступы под системные панели задаёт внешний контейнер, свои отступы остаются у root
        val frame = LinearLayout(this)
        frame.setBackgroundColor(pal.bg)
        frame.addView(root, LinearLayout.LayoutParams(Ui.MATCH, Ui.MATCH))
        Ui.applyInsets(frame)
        setContentView(frame)
    }
}
