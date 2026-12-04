/*
 * Program:   weather-app
 * File:      Ui.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.app.Activity
import android.content.Context
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.StyleSpan
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.widget.LinearLayout
import android.widget.TextView

/** Цвета оформления (те же, что в веб-интерфейсе), светлая и тёмная схемы. */
class Palette(val dark: Boolean) {
    val bg: Int = Color.parseColor(if (dark) "#0f1318" else "#f2f4f8")
    val card: Int = Color.parseColor(if (dark) "#181e26" else "#ffffff")
    val text: Int = Color.parseColor(if (dark) "#e7ecf2" else "#17202a")
    val muted: Int = Color.parseColor(if (dark) "#97a3b2" else "#66727f")
    val line: Int = Color.parseColor(if (dark) "#2a323d" else "#dfe4ea")
    val accent: Int = Color.parseColor(if (dark) "#4dabf7" else "#1971c2")
    val accentText: Int = Color.parseColor(if (dark) "#0b1520" else "#ffffff")
    val warnBg: Int = Color.parseColor(if (dark) "#3a2e12" else "#fff3d6")
    val warnText: Int = Color.parseColor(if (dark) "#ffd9a0" else "#7a4b00")
    val errBg: Int = Color.parseColor(if (dark) "#3d1b1b" else "#ffe3e3")
    val errText: Int = Color.parseColor(if (dark) "#ffb3b3" else "#a61e1e")
    val grid: Int = if (dark) Color.argb(120, 190, 196, 204) else Color.argb(20, 0, 0, 0)
    val axis: Int = muted

    private val metricColors: IntArray = intArrayOf(
        Color.parseColor(if (dark) "#ff922b" else "#e8590c"),   // улица
        Color.parseColor(if (dark) "#9775fa" else "#6741d9"),   // давление
        Color.parseColor(if (dark) "#3bc9db" else "#0b7285"),   // влажность
        Color.parseColor(if (dark) "#f06595" else "#c2255c"),   // помещение
    )

    fun metric(index: Int): Int = metricColors[index]
}

fun Context.palette(): Palette {
    val night = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
    return Palette(night == Configuration.UI_MODE_NIGHT_YES)
}

/** Карточка: [root] - внешний вид, [body] - место для содержимого. */
class Card(val root: LinearLayout, val body: LinearLayout)

object Ui {
    const val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
    const val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT

    fun dp(ctx: Context, v: Int): Int = (v * ctx.resources.displayMetrics.density + 0.5f).toInt()

    fun lp(w: Int, h: Int, l: Int = 0, t: Int = 0, r: Int = 0, b: Int = 0): LinearLayout.LayoutParams {
        val p = LinearLayout.LayoutParams(w, h)
        p.setMargins(l, t, r, b)
        return p
    }

    fun weighted(ctx: Context, l: Int = 0, t: Int = 0, r: Int = 0, b: Int = 0): LinearLayout.LayoutParams {
        val p = LinearLayout.LayoutParams(0, WRAP, 1f)
        p.setMargins(dp(ctx, l), dp(ctx, t), dp(ctx, r), dp(ctx, b))
        return p
    }

    fun shape(fill: Int, stroke: Int, radiusPx: Float, strokePx: Int): GradientDrawable {
        val g = GradientDrawable()
        g.setColor(fill)
        g.cornerRadius = radiusPx
        if (strokePx > 0) g.setStroke(strokePx, stroke)
        return g
    }

    fun text(ctx: Context, s: CharSequence, sizeSp: Float, color: Int, bold: Boolean = false): TextView {
        val t = TextView(ctx)
        t.text = s
        t.textSize = sizeSp
        t.setTextColor(color)
        if (bold) t.setTypeface(t.typeface, Typeface.BOLD)
        return t
    }

    /** Текст с выделенными жирным фрагментами: пары (текст, жирный). */
    fun spanned(vararg parts: Pair<String, Boolean>): CharSequence {
        val sb = SpannableStringBuilder()
        for (p in parts) {
            val start = sb.length
            sb.append(p.first)
            if (p.second) sb.setSpan(StyleSpan(Typeface.BOLD), start, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        }
        return sb
    }

    fun card(ctx: Context, p: Palette, accent: Int? = null): Card {
        val root = LinearLayout(ctx)
        root.orientation = LinearLayout.VERTICAL
        root.background = shape(p.card, p.line, dp(ctx, 14).toFloat(), 1)
        root.clipToOutline = true
        if (accent != null) {
            val bar = View(ctx)
            bar.setBackgroundColor(accent)
            root.addView(bar, LinearLayout.LayoutParams(MATCH, dp(ctx, 3)))
        }
        val body = LinearLayout(ctx)
        body.orientation = LinearLayout.VERTICAL
        body.setPadding(dp(ctx, 16), dp(ctx, 14), dp(ctx, 16), dp(ctx, 14))
        root.addView(body, LinearLayout.LayoutParams(MATCH, WRAP))
        return Card(root, body)
    }

    /** Нажимаемая надпись в виде кнопки. */
    fun button(ctx: Context, p: Palette, label: String, active: Boolean): TextView {
        val b = TextView(ctx)
        b.text = label
        b.textSize = 15f
        b.gravity = Gravity.CENTER
        b.isClickable = true
        b.isFocusable = true
        b.setPadding(dp(ctx, 14), dp(ctx, 10), dp(ctx, 14), dp(ctx, 10))
        styleButton(b, p, active)
        b.setOnTouchListener { v, e ->
            when (e.action) {
                MotionEvent.ACTION_DOWN -> v.alpha = 0.6f
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> v.alpha = 1f
            }
            false
        }
        return b
    }

    fun styleButton(b: TextView, p: Palette, active: Boolean) {
        val ctx = b.context
        val radius = dp(ctx, 10).toFloat()
        if (active) {
            b.background = shape(p.accent, p.accent, radius, 1)
            b.setTextColor(p.accentText)
            b.setTypeface(Typeface.DEFAULT_BOLD)
        } else {
            b.background = shape(p.card, p.line, radius, 1)
            b.setTextColor(p.text)
            b.setTypeface(Typeface.DEFAULT)
        }
    }

    /** Сообщение: kind 0 - обычное, 1 - предупреждение, 2 - ошибка. */
    fun message(ctx: Context, p: Palette, s: CharSequence, kind: Int = 0): TextView {
        val t = TextView(ctx)
        t.text = s
        t.textSize = 15f
        val radius = dp(ctx, 10).toFloat()
        when (kind) {
            1 -> {
                t.background = shape(p.warnBg, p.warnBg, radius, 0)
                t.setTextColor(p.warnText)
            }
            2 -> {
                t.background = shape(p.errBg, p.errBg, radius, 0)
                t.setTextColor(p.errText)
            }
            else -> {
                t.background = shape(p.card, p.line, radius, 1)
                t.setTextColor(p.text)
            }
        }
        t.setPadding(dp(ctx, 14), dp(ctx, 12), dp(ctx, 14), dp(ctx, 12))
        return t
    }

    /** Отступы под системные панели: приложение рисуется «от края до края» (Android 15+). */
    @Suppress("DEPRECATION")
    fun applyInsets(root: View) {
        root.setOnApplyWindowInsetsListener { v, insets: WindowInsets ->
            v.setPadding(
                insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                insets.systemWindowInsetRight, insets.systemWindowInsetBottom,
            )
            insets
        }
    }

    /** Цвет и значки строки состояния и панели навигации под тему приложения. */
    @Suppress("DEPRECATION")
    fun styleSystemBars(activity: Activity, p: Palette) {
        val w = activity.window
        w.statusBarColor = p.bg
        w.navigationBarColor = p.bg
        // Обращение к decorView создаёт его: до setContentView insetsController выдаёт NPE (Android 15).
        val decor = w.decorView
        if (Build.VERSION.SDK_INT >= 30) {
            try {
                val c = decor.windowInsetsController
                val mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or
                    WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                c?.setSystemBarsAppearance(if (p.dark) 0 else mask, mask)
            } catch (e: Exception) {
                // оформление значков панелей не критично
            }
        } else {
            var f = w.decorView.systemUiVisibility
            val light = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
            f = if (p.dark) f and light.inv() else f or light
            w.decorView.systemUiVisibility = f
        }
    }
}
