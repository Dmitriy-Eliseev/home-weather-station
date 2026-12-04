/*
 * Program:   weather-app
 * File:      MainActivity.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.app.Activity
import android.app.DatePickerDialog
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.util.Calendar
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private class Loaded(
        val now: Long,
        val bounds: Pair<Long, Long>?,
        val latest: Latest?,
        val forecast: Forecast?,
        val stats: Stats?,
        val series: Series?,
        val error: String?,
    )

    private lateinit var pal: Palette
    private lateinit var updater: Updater
    private lateinit var prefs: Prefs
    private lateinit var root: LinearLayout
    private lateinit var headerSub: TextView
    private lateinit var banners: LinearLayout
    private lateinit var content: LinearLayout
    private lateinit var tabNow: TextView
    private lateinit var tabStats: TextView
    private lateinit var scroll: ScrollView

    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val listener: () -> Unit = { onState() }

    private var tab = 0
    private var range = "day"
    private var customFrom = ""
    private var customTo = ""
    private var showCharts = true
    private var loaded: Loaded? = null
    private var loadSeq = 0
    private var tick = 0
    private var shownVersion = -1

    private val ranges = listOf(
        "day" to "С начала суток", "1h" to "1 час", "24h" to "24 часа",
        "7d" to "7 дней", "31d" to "31 день", "custom" to "Ввести период",
    )

    private val ticker = object : Runnable {
        override fun run() {
            tick++
            val st = updater.state
            if (st.lan != LanState.ABSENT || tick % 4 == 0) updater.refresh(false)
            if (tab == 0 || tick % 4 == 0) load()
            main.postDelayed(this, 30_000L)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pal = palette()
        updater = Updater.get(this)
        prefs = updater.prefs
        if (savedInstanceState != null) {
            tab = savedInstanceState.getInt("tab", 0)
            range = savedInstanceState.getString("range", "day")
            customFrom = savedInstanceState.getString("from", "")
            customTo = savedInstanceState.getString("to", "")
            showCharts = savedInstanceState.getBoolean("charts", true)
        }
        Ui.styleSystemBars(this, pal)
        buildUi()
        JobSetup.apply(this)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putInt("tab", tab)
        outState.putString("range", range)
        outState.putString("from", customFrom)
        outState.putString("to", customTo)
        outState.putBoolean("charts", showCharts)
    }

    override fun onStart() {
        super.onStart()
        updater.addListener(listener)
        updater.refresh(false)
        load()
        onState()
        tick = 0
        main.postDelayed(ticker, 30_000L)
    }

    override fun onStop() {
        super.onStop()
        main.removeCallbacks(ticker)
        updater.removeListener(listener)
    }

    override fun onResume() {
        super.onResume()
        JobSetup.apply(this)
        load()
    }

    // ---------- Каркас ----------

    private fun dp(v: Int) = Ui.dp(this, v)

    private fun buildUi() {
        scroll = ScrollView(this)
        scroll.setBackgroundColor(pal.bg)
        scroll.isFillViewport = true
        root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setPadding(0, 0, 0, 0)
        scroll.addView(root, Ui.lp(Ui.MATCH, Ui.WRAP))

        val inner = LinearLayout(this)
        inner.orientation = LinearLayout.VERTICAL
        inner.setPadding(dp(14), dp(10), dp(14), dp(24))
        root.addView(inner, Ui.lp(Ui.MATCH, Ui.WRAP))

        // заголовок
        val head = LinearLayout(this)
        head.orientation = LinearLayout.HORIZONTAL
        head.gravity = Gravity.CENTER_VERTICAL
        val titles = LinearLayout(this)
        titles.orientation = LinearLayout.VERTICAL
        titles.addView(Ui.text(this, "Погодная станция", 22f, pal.text, true))
        headerSub = Ui.text(this, "", 13f, pal.muted)
        titles.addView(headerSub)
        head.addView(titles, LinearLayout.LayoutParams(0, Ui.WRAP, 1f))
        val refresh = Ui.button(this, pal, "⟳", false)
        refresh.textSize = 20f
        refresh.contentDescription = "Обновить"
        refresh.setOnClickListener {
            updater.refresh(true)
            load()
        }
        head.addView(refresh, Ui.lp(dp(48), dp(44), 0, 0, dp(8), 0))
        val gear = Ui.button(this, pal, "⚙", false)
        gear.textSize = 20f
        gear.contentDescription = "Настройки"
        gear.setOnClickListener { startActivity(Intent(this, SettingsActivity::class.java)) }
        head.addView(gear, Ui.lp(dp(48), dp(44)))
        inner.addView(head, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(10)))

        banners = LinearLayout(this)
        banners.orientation = LinearLayout.VERTICAL
        inner.addView(banners, Ui.lp(Ui.MATCH, Ui.WRAP))

        // вкладки
        val tabs = LinearLayout(this)
        tabs.orientation = LinearLayout.HORIZONTAL
        tabNow = Ui.button(this, pal, "Погода сейчас", tab == 0)
        tabStats = Ui.button(this, pal, "Статистика", tab == 1)
        tabNow.setOnClickListener { selectTab(0) }
        tabStats.setOnClickListener { selectTab(1) }
        tabs.addView(tabNow, Ui.weighted(this, 0, 0, 4, 0))
        tabs.addView(tabStats, Ui.weighted(this, 4, 0, 0, 0))
        inner.addView(tabs, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(12)))

        content = LinearLayout(this)
        content.orientation = LinearLayout.VERTICAL
        inner.addView(content, Ui.lp(Ui.MATCH, Ui.WRAP))

        val frame = LinearLayout(this)
        frame.orientation = LinearLayout.VERTICAL
        frame.setBackgroundColor(pal.bg)
        frame.addView(scroll, LinearLayout.LayoutParams(Ui.MATCH, Ui.MATCH))
        Ui.applyInsets(frame)
        setContentView(frame)
    }

    private fun selectTab(t: Int) {
        if (tab == t) return
        tab = t
        Ui.styleButton(tabNow, pal, tab == 0)
        Ui.styleButton(tabStats, pal, tab == 1)
        loaded = null
        render()
        load()
    }

    // ---------- Загрузка данных ----------

    private fun rangeBounds(now: Long): Pair<Long, Long>? {
        return when (range) {
            "day" -> Pair(Fmt.startOfDay(now), now)
            "1h" -> Pair(now - 3600L, now)
            "24h" -> Pair(now - 86400L, now)
            "7d" -> Pair(now - 7L * 86400L, now)
            "31d" -> Pair(now - 31L * 86400L, now)
            else -> {
                if (customFrom.isEmpty() || customTo.isEmpty()) null
                else Pair(Fmt.isoStart(customFrom), Fmt.isoEnd(customTo))
            }
        }
    }

    private fun load() {
        val seq = ++loadSeq
        val wantTab = tab
        val wantCharts = showCharts
        val r = rangeBounds(System.currentTimeMillis() / 1000L)
        io.execute {
            val res = try {
                val db = WeatherDb.get(applicationContext).readableDatabase
                val now = System.currentTimeMillis() / 1000L
                val k = Queries.pressureFactor(db, prefs.pressureUnit)
                val bounds = Queries.range(db)
                if (wantTab == 0) {
                    Loaded(now, bounds, Queries.latest(db, k), Forecast.compute(db, k, now), null, null, null)
                } else {
                    val rb = if (range == "custom") r else rangeBounds(now)
                    if (rb == null) {
                        Loaded(now, bounds, null, null, null, null, null)
                    } else {
                        val st = Queries.stats(db, rb.first, rb.second, k)
                        val se = if (wantCharts && st.count > 0) Queries.series(db, rb.first, rb.second, k) else null
                        Loaded(now, bounds, null, null, st, se, null)
                    }
                }
            } catch (e: Exception) {
                Loaded(System.currentTimeMillis() / 1000L, null, null, null, null, null, e.message ?: e.javaClass.simpleName)
            }
            main.post {
                if (seq == loadSeq && !isDestroyed) {
                    loaded = res
                    render()
                }
            }
        }
    }

    // ---------- Состояние обновления ----------

    private fun onState() {
        val st = updater.state
        if (st.dataVersion != shownVersion) {
            shownVersion = st.dataVersion
            load()
        }
        renderBanners()
        renderHeader()
    }

    private fun lastUpdateTs(): Long {
        val lu = prefs.lastUpdate
        if (lu > 0) return lu
        return loaded?.bounds?.second ?: 0L
    }

    private fun renderHeader() {
        val st = updater.state
        val b = loaded?.bounds
        val sb = StringBuilder()
        if (b != null) sb.append("Данные: ").append(Fmt.date(b.first)).append(" – ").append(Fmt.date(b.second))
        else sb.append("База данных пуста")
        val lu = prefs.lastUpdate
        if (lu > 0) {
            val src = if (prefs.lastSource == "mail") "по почте" else "по сети"
            sb.append("\nОбновлено ").append(Fmt.dt(lu)).append(" (").append(src).append(")")
        }
        if (st.busy) sb.append("\n").append(st.busyText.ifEmpty { "Обновление…" })
        headerSub.text = sb.toString()
    }

    private fun renderBanners() {
        banners.removeAllViews()
        val st = updater.state
        val now = System.currentTimeMillis() / 1000L

        if (st.error != null) {
            addBanner(Ui.message(this, pal, st.error, 2))
        }
        if (st.mailBusy) {
            val box = Ui.message(this, pal, "Запрос базы по почте: " + st.mailText, 1)
            addBanner(box)
            val cancel = Ui.button(this, pal, "Остановить ожидание", false)
            cancel.setOnClickListener { updater.cancelMail() }
            addBanner(cancel)
        } else if (st.mailResult != null) {
            addBanner(Ui.message(this, pal, st.mailResult, if (st.mailResultOk) 0 else 2))
            val ok = Ui.button(this, pal, "Закрыть", false)
            ok.setOnClickListener { updater.dismissMailResult() }
            addBanner(ok)
        }

        val lu = lastUpdateTs()
        val stale = lu == 0L || now - lu > prefs.staleMin * 60L
        val showStale = stale && st.lan != LanState.FOUND && !st.busy && !st.mailBusy
        if (showStale) {
            val age = if (lu == 0L) "никогда не обновлялась" else "обновлена " + Fmt.dur(now - lu) + " назад"
            val why = when {
                !st.connected -> "Нет подключения к сети."
                !st.internet && st.lan == LanState.ABSENT -> "Сервер станции в текущей сети не найден, Интернета нет."
                MailRequest.checkSettings(prefs) != null -> "Вне домашней сети база обновляется по почте: заполните настройки почты (⚙)."
                (st.mobile || st.metered) && !prefs.mailAutoMobile -> "В мобильной сети автообновление по почте выключено; нажмите ⟳, чтобы обновить сейчас."
                else -> "Нажмите ⟳, чтобы обновить сейчас."
            }
            addBanner(Ui.message(this, pal, "База данных устарела (" + age + "). " + why, 1))
        }
    }

    private fun addBanner(v: View) {
        banners.addView(v, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
    }

    // ---------- Отрисовка содержимого ----------

    private fun render() {
        renderHeader()
        content.removeAllViews()
        if (tab == 0) renderNow() else renderStats()
    }

    private fun renderNow() {
        val l = loaded ?: return
        if (l.error != null) {
            content.addView(Ui.message(this, pal, "Ошибка чтения базы: " + l.error, 2))
            return
        }
        val latest = l.latest
        if (latest == null) {
            content.addView(Ui.message(this, pal, "В базе пока нет данных. Подключитесь к домашней сети или запросите базу по почте."))
            return
        }
        val age = l.now - latest.ts
        val fresh = age <= 330L
        val line = Ui.text(
            this,
            "Последнее измерение: " + Fmt.dt(latest.ts) + (if (age > 60) " (" + Fmt.dur(age) + " назад)" else ""),
            13f, pal.muted,
        )
        content.addView(line, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
        if (!fresh) {
            content.addView(
                Ui.message(this, pal, "Данные не свежие: станция не передавала измерения " + Fmt.dur(age) + ".", 1),
                Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)),
            )
        }
        var row: LinearLayout? = null
        for (i in Metrics.ALL.indices) {
            val m = Metrics.ALL[i]
            if (i % 2 == 0) {
                row = LinearLayout(this)
                row.orientation = LinearLayout.HORIZONTAL
                content.addView(row, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
            }
            val card = Ui.card(this, pal, pal.metric(i))
            card.body.addView(Ui.text(this, m.title, 13f, pal.muted))
            val v = latest.values[i]
            val big = Ui.text(this, Fmt.num(v, 2), 30f, pal.text, true)
            card.body.addView(big)
            card.body.addView(Ui.text(this, m.unit, 13f, pal.muted))
            if (!fresh) card.root.alpha = 0.6f
            row!!.addView(card.root, Ui.weighted(this, if (i % 2 == 0) 0 else 4, 0, if (i % 2 == 0) 4 else 0, 0))
        }
        renderForecast(l.forecast)
    }

    private fun forecastIcon(code: String): String = when (code) {
        "storm" -> "⛈️"
        "rain" -> "🌧️"
        "snow", "sleet" -> "🌨️"
        "cloudy" -> "☁️"
        "partly" -> "⛅"
        else -> "☀️"
    }

    private fun renderForecast(f: Forecast?) {
        if (f == null) return
        val card = Ui.card(this, pal, pal.accent)
        card.body.addView(Ui.text(this, "Прогноз на ближайшие часы", 13f, pal.muted))
        if (!f.ok) {
            card.body.addView(Ui.text(this, "Прогноз недоступен: " + f.reason, 15f, pal.text))
        } else {
            val head = LinearLayout(this)
            head.orientation = LinearLayout.HORIZONTAL
            head.gravity = Gravity.CENTER_VERTICAL
            head.addView(Ui.text(this, forecastIcon(f.code), 36f, pal.text))
            val t = Ui.text(this, f.title, 18f, pal.text, true)
            head.addView(t, Ui.lp(Ui.WRAP, Ui.WRAP, dp(12), 0, 0, 0))
            card.body.addView(head, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, dp(6)))
            card.body.addView(Ui.text(this, f.text, 15f, pal.text))
            for (n in f.notes) card.body.addView(Ui.text(this, n, 15f, pal.text), Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(4), 0, 0))
            val sign = if (f.pressChange > 0) "+" else ""
            val d = StringBuilder()
            d.append("Давление ").append(Fmt.num(f.press, 2)).append(" мм рт. ст., ").append(f.trend)
            d.append(" (").append(sign).append(Fmt.num(f.pressChange, 2)).append(" за 3 ч)")
            if (!f.tempChange.isNaN()) {
                d.append(". Температура на улице ").append(if (f.tempChange > 0) "+" else "")
                    .append(Fmt.num(f.tempChange, 2)).append(" °C за 3 ч")
            }
            d.append(". Анализ за ").append(Fmt.num(f.hours, 1)).append(" ч.")
            card.body.addView(Ui.text(this, d.toString(), 12f, pal.muted), Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(8), 0, 0))
        }
        content.addView(card.root, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
    }

    private fun renderStats() {
        // кнопки периодов
        var row: LinearLayout? = null
        for (i in ranges.indices) {
            if (i % 3 == 0) {
                row = LinearLayout(this)
                row.orientation = LinearLayout.HORIZONTAL
                content.addView(row, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(6)))
            }
            val (key, label) = ranges[i]
            val b = Ui.button(this, pal, label, range == key)
            b.textSize = 13f
            b.setPadding(dp(4), dp(10), dp(4), dp(10))
            b.setOnClickListener {
                range = key
                loaded = null
                render()
                load()
            }
            row!!.addView(b, Ui.weighted(this, if (i % 3 == 0) 0 else 3, 0, if (i % 3 == 2) 0 else 3, 0))
        }
        if (range == "custom") renderCustom()

        val l = loaded ?: return
        if (l.error != null) {
            content.addView(Ui.message(this, pal, "Ошибка чтения базы: " + l.error, 2))
            return
        }
        val st = l.stats
        if (st == null) {
            content.addView(Ui.message(this, pal, "Выберите начало и конец периода."))
            return
        }
        if (st.count == 0) {
            content.addView(Ui.message(this, pal, "За выбранный период данных нет."))
            return
        }
        content.addView(
            Ui.text(
                this,
                "Измерений: " + st.count + ". Период данных: " + Fmt.dt(st.first) + " – " + Fmt.dt(st.last),
                13f, pal.muted,
            ),
            Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(4), 0, dp(8)),
        )
        for (i in Metrics.ALL.indices) {
            val m = Metrics.ALL[i]
            val ms = st.metrics[i]
            val card = Ui.card(this, pal, pal.metric(i))
            card.body.addView(Ui.text(this, m.title + ", " + m.unit, 13f, pal.muted))
            val r = LinearLayout(this)
            r.orientation = LinearLayout.HORIZONTAL
            r.addView(statCell("Мин", ms.min), Ui.weighted(this))
            r.addView(statCell("Сред", ms.avg), Ui.weighted(this))
            r.addView(statCell("Макс", ms.max), Ui.weighted(this))
            card.body.addView(r, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, 0))
            content.addView(card.root, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
        }

        val tog = Ui.button(this, pal, if (showCharts) "Скрыть графики" else "Графики", false)
        tog.setOnClickListener {
            showCharts = !showCharts
            loaded = null
            render()
            load()
        }
        content.addView(tog, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))

        val se = l.series
        if (showCharts && se != null) {
            val info = if (se.bucket > 0) "Точки усреднены по " + Fmt.bucket(se.bucket) + ", затенена область мин–макс. " else ""
            content.addView(
                Ui.text(this, info + "Нажмите на график, чтобы открыть его на весь экран.", 12f, pal.muted),
                Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(6)),
            )
            for (i in Metrics.ALL.indices) {
                val card = Ui.card(this, pal, pal.metric(i))
                card.body.addView(Ui.text(this, Metrics.ALL[i].title + ", " + Metrics.ALL[i].unit, 13f, pal.muted))
                val cv = ChartView(this)
                cv.setData(se.chart(i), i, false)
                cv.setOnClickListener {
                    ChartStore.series = se
                    val it2 = Intent(this, FullChartActivity::class.java)
                    it2.putExtra("metric", i)
                    startActivity(it2)
                }
                card.body.addView(cv, Ui.lp(Ui.MATCH, dp(200), 0, dp(6), 0, 0))
                content.addView(card.root, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
            }
        }
    }

    private fun statCell(label: String, v: Double): View {
        val c = LinearLayout(this)
        c.orientation = LinearLayout.VERTICAL
        c.addView(Ui.text(this, label, 12f, pal.muted))
        c.addView(Ui.text(this, Fmt.num(v, 2), 20f, pal.text, true))
        return c
    }

    private fun renderCustom() {
        val r = LinearLayout(this)
        r.orientation = LinearLayout.HORIZONTAL
        val f = Ui.button(this, pal, if (customFrom.isEmpty()) "Начало" else Fmt.isoToRu(customFrom), false)
        val t = Ui.button(this, pal, if (customTo.isEmpty()) "Конец" else Fmt.isoToRu(customTo), false)
        f.setOnClickListener { pickDate(customFrom) { customFrom = it; afterCustom() } }
        t.setOnClickListener { pickDate(customTo) { customTo = it; afterCustom() } }
        r.addView(f, Ui.weighted(this, 0, 0, 3, 0))
        r.addView(t, Ui.weighted(this, 3, 0, 0, 0))
        content.addView(r, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)))
        if (customFrom.isNotEmpty() && customTo.isNotEmpty() && customFrom > customTo) {
            content.addView(
                Ui.message(this, pal, "Начало периода позже его конца.", 2),
                Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(8)),
            )
        }
    }

    private fun afterCustom() {
        if (customFrom.isNotEmpty() && customTo.isNotEmpty() && customFrom > customTo) {
            loaded = null
            render()
            return
        }
        loaded = null
        render()
        load()
    }

    private fun pickDate(current: String, done: (String) -> Unit) {
        val c = Calendar.getInstance()
        if (current.isNotEmpty()) {
            val p = current.split("-")
            c.set(p[0].toInt(), p[1].toInt() - 1, p[2].toInt())
        } else {
            val b = loaded?.bounds
            if (b != null) c.timeInMillis = b.second * 1000L
        }
        val dlg = DatePickerDialog(this, { _, y, m, d ->
            val iso = String.format(java.util.Locale.US, "%04d-%02d-%02d", y, m + 1, d)
            done(iso)
        }, c.get(Calendar.YEAR), c.get(Calendar.MONTH), c.get(Calendar.DAY_OF_MONTH))
        val b = loaded?.bounds
        if (b != null) {
            dlg.datePicker.minDate = b.first * 1000L
            dlg.datePicker.maxDate = maxOf(b.second, System.currentTimeMillis() / 1000L) * 1000L
        }
        dlg.show()
    }
}
