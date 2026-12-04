/*
 * Program:   weather-app
 * File:      SettingsActivity.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.app.Activity
import android.os.Bundle
import android.text.InputType
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import java.util.TimeZone

/** Настройки: сервер в сети, фоновое обновление, почта. */
class SettingsActivity : Activity() {
    private lateinit var pal: Palette
    private lateinit var prefs: Prefs
    private lateinit var box: LinearLayout

    private lateinit var host: EditText
    private lateinit var port: EditText
    private lateinit var wifiOnly: Switch
    private lateinit var bg: Switch
    private lateinit var interval: EditText
    private lateinit var stale: EditText
    private lateinit var mailTo: EditText
    private lateinit var imapHost: EditText
    private lateinit var imapPort: EditText
    private lateinit var imapSec: Spinner
    private lateinit var smtpHost: EditText
    private lateinit var smtpPort: EditText
    private lateinit var smtpSec: Spinner
    private lateinit var user: EditText
    private lateinit var password: EditText
    private lateinit var from: EditText
    private lateinit var folder: EditText
    private lateinit var tz: EditText
    private lateinit var mailPoll: EditText
    private lateinit var mailRealtime: EditText
    private lateinit var mailMobile: Switch
    private lateinit var mailTimeout: EditText
    private lateinit var clearStale: TextView
    private lateinit var unit: Spinner
    private lateinit var result: TextView

    private val secLabels = listOf("SSL/TLS", "STARTTLS")
    private val secValues = listOf("ssl", "starttls")
    private val unitLabels = listOf("Как сообщает сервер (рекомендуется)", "мм рт. ст.", "гПа", "Па", "Определять автоматически")
    private val unitValues = listOf("server", "mmhg", "hpa", "pa", "auto")

    private var nextId = 0x5000

    private fun dp(v: Int) = Ui.dp(this, v)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pal = palette()
        prefs = Prefs(this)
        Ui.styleSystemBars(this, pal)

        val scroll = ScrollView(this)
        scroll.setBackgroundColor(pal.bg)
        box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.setPadding(dp(14), dp(10), dp(14), dp(24))
        scroll.addView(box, Ui.lp(Ui.MATCH, Ui.WRAP))

        box.addView(Ui.text(this, "Настройки", 22f, pal.text, true), Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(10)))

        section("Сервер в локальной сети")
        host = field("Адрес сервера (IP или имя)", prefs.serverHost, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        port = field("Порт", prefs.serverPort.toString(), InputType.TYPE_CLASS_NUMBER)
        wifiOnly = switch("Искать сервер только в Wi-Fi/Ethernet", prefs.lanOnlyWifi)
        label("Единицы давления в базе")
        unit = spinner(unitLabels, unitValues.indexOf(prefs.pressureChoice).coerceAtLeast(0))
        val test = Ui.button(this, pal, "Проверить сервер", false)
        test.setOnClickListener { testServer() }
        box.addView(test, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, dp(6)))

        val reset = Ui.button(this, pal, "Сбросить локальную базу", false)
        reset.setOnClickListener {
            android.app.AlertDialog.Builder(this)
                .setTitle("Сбросить локальную базу?")
                .setMessage(
                    "Все сохранённые на телефоне измерения будут удалены. Данные загрузятся заново при " +
                        "подключении к серверу или по почте."
                )
                .setPositiveButton("Сбросить") { _, _ ->
                    Updater.get(this).resetDb()
                    show("Локальная база сброшена. Загрузка данных начнётся автоматически.", false)
                }
                .setNegativeButton("Отмена", null)
                .show()
        }
        box.addView(reset, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(6)))

        section("Фоновое обновление")
        bg = switch("Обновлять в фоне (только в Wi-Fi, при нормальном заряде)", prefs.bgEnabled)
        interval = field("Интервал, минут (не менее 15)", prefs.bgIntervalMin.toString(), InputType.TYPE_CLASS_NUMBER)
        stale = field("База считается устаревшей через, минут", prefs.staleMin.toString(), InputType.TYPE_CLASS_NUMBER)

        section("Получение базы по почте")
        box.addView(
            Ui.text(
                this,
                "Запрос отправляется по SMTP, ответ принимается по IMAP; используются одни и те же логин и пароль. " +
                    "Для Яндекса нужен пароль приложения и включённый доступ по IMAP.",
                12f, pal.muted,
            ),
            Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(6)),
        )
        mailTo = field("Адрес, на который отправлять запрос", prefs.mailTo, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
        user = field("Логин (адрес почты)", prefs.mailUser, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
        password = field("Пароль приложения", "", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        password.hint = if (prefs.mailPassword.isNotEmpty()) "оставьте пустым, чтобы не менять" else "не задан"
        from = field("Адрес отправителя (если отличается от логина)", prefs.mailFrom, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS)
        imapHost = field("Сервер IMAP", prefs.imapHost, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        imapPort = field("Порт IMAP", prefs.imapPort.toString(), InputType.TYPE_CLASS_NUMBER)
        label("Защита IMAP")
        imapSec = spinner(secLabels, secValues.indexOf(prefs.imapSecurity).coerceAtLeast(0))
        smtpHost = field("Сервер SMTP", prefs.smtpHost, InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        smtpPort = field("Порт SMTP", prefs.smtpPort.toString(), InputType.TYPE_CLASS_NUMBER)
        label("Защита SMTP")
        smtpSec = spinner(secLabels, secValues.indexOf(prefs.smtpSecurity).coerceAtLeast(0))
        folder = field("Папка входящих", prefs.mailFolder, InputType.TYPE_CLASS_TEXT)
        tz = field("Часовой пояс сервера (для времени в письме)", prefs.serverTz, InputType.TYPE_CLASS_TEXT)

        mailRealtime = field("Автообновление по почте при открытом приложении, минут (1–1440)", prefs.mailRealtimeMin.toString(), InputType.TYPE_CLASS_NUMBER)
        mailMobile = switch("Автообновление по почте и в мобильной сети (ответ содержит всю базу, трафик заметный)", prefs.mailAutoMobile)
        mailPoll = field("Интервал проверки почты при ожидании ответа, секунд (5–600)", prefs.mailPollSec.toString(), InputType.TYPE_CLASS_NUMBER)
        mailTimeout = field("Сколько минут ждать ответ (1–360)", prefs.mailTimeoutMin.toString(), InputType.TYPE_CLASS_NUMBER)
        box.addView(
            Ui.text(
                this,
                "Если ответ не пришёл за это время, запрос считается ненужным: когда ответ всё же придёт, письмо будет удалено из ящика.",
                12f, pal.muted,
            ),
            Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(4), 0, 0),
        )
        clearStale = Ui.button(this, pal, "", false)
        clearStale.setOnClickListener {
            Updater.get(this).clearStale()
            updateStaleButton()
            show("Список ненужных ID очищен.", false)
        }
        box.addView(clearStale, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(10), 0, 0))
        updateStaleButton()

        val testMail = Ui.button(this, pal, "Проверить почту", false)
        testMail.setOnClickListener { testMail() }
        box.addView(testMail, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, dp(6)))

        result = Ui.text(this, "", 14f, pal.text)
        box.addView(result, Ui.lp(Ui.MATCH, Ui.WRAP, 0, 0, 0, dp(10)))

        val save = Ui.button(this, pal, "Сохранить", true)
        save.setOnClickListener {
            if (save()) finish()
        }
        box.addView(save, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, dp(6)))
        val cancel = Ui.button(this, pal, "Отмена", false)
        cancel.setOnClickListener { finish() }
        box.addView(cancel, Ui.lp(Ui.MATCH, Ui.WRAP))

        val frame = LinearLayout(this)
        frame.setBackgroundColor(pal.bg)
        frame.addView(scroll, LinearLayout.LayoutParams(Ui.MATCH, Ui.MATCH))
        Ui.applyInsets(frame)
        setContentView(frame)
    }

    // ---------- Элементы ----------

    private fun section(title: String) {
        box.addView(Ui.text(this, title, 16f, pal.accent, true), Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(16), 0, dp(6)))
    }

    private fun label(s: String): TextView {
        val t = Ui.text(this, s, 13f, pal.muted)
        box.addView(t, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(6), 0, 0))
        return t
    }

    private fun field(title: String, value: String, type: Int): EditText {
        label(title)
        val e = EditText(this)
        e.setText(value)
        e.setSingleLine(true)
        e.inputType = type              // после setSingleLine: иначе пароль перестаёт маскироваться
        e.id = nextId++                 // стабильный id: введённый текст переживает поворот экрана
        e.setTextColor(pal.text)
        e.setHintTextColor(pal.muted)
        e.textSize = 16f
        e.background = Ui.shape(pal.card, pal.line, dp(10).toFloat(), 1)
        e.setPadding(dp(12), dp(10), dp(12), dp(10))
        box.addView(e, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(2), 0, 0))
        return e
    }

    private fun switch(title: String, value: Boolean): Switch {
        val s = Switch(this)
        s.text = title
        s.id = nextId++
        s.isChecked = value
        s.setTextColor(pal.text)
        s.textSize = 15f
        box.addView(s, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(10), 0, 0))
        return s
    }

    private fun spinner(labels: List<String>, selected: Int): Spinner {
        val sp = Spinner(this)
        sp.id = nextId++
        val ad = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, labels)
        sp.adapter = ad
        sp.setSelection(selected)
        box.addView(sp, Ui.lp(Ui.MATCH, Ui.WRAP, 0, dp(2), 0, 0))
        return sp
    }

    // ---------- Действия ----------

    private fun intOf(e: EditText, def: Int, lo: Int, hi: Int): Int {
        val v = e.text.toString().trim().toIntOrNull() ?: def
        return v.coerceIn(lo, hi)
    }

    private fun save(): Boolean {
        val hostProblem = LanClient.hostProblem(host.text.toString(), false)
        if (hostProblem != null) {
            show(hostProblem, true)
            return false
        }
        val zone = tz.text.toString().trim().ifEmpty { "Europe/Moscow" }
        if (!TimeZone.getAvailableIDs().contains(zone)) {
            show("Неизвестный часовой пояс: $zone (пример: Europe/Moscow)", true)
            return false
        }
        prefs.serverHost = host.text.toString().trim().ifEmpty { "192.168.3.100" }
        prefs.serverPort = intOf(port, 8753, 1, 65535)
        prefs.lanOnlyWifi = wifiOnly.isChecked
        prefs.pressureChoice = unitValues[unit.selectedItemPosition]
        prefs.bgEnabled = bg.isChecked
        prefs.bgIntervalMin = intOf(interval, 30, 15, 1440)
        prefs.staleMin = intOf(stale, 60, 5, 100000)
        prefs.mailTo = mailTo.text.toString().trim()
        prefs.mailUser = user.text.toString().trim()
        val pw = password.text.toString().filter { !it.isWhitespace() }
        if (pw.isNotEmpty()) {
            try {
                prefs.mailPassword = pw
            } catch (e: Exception) {
                show("Не удалось сохранить пароль в защищённом хранилище: " + (e.message ?: e.javaClass.simpleName), true)
                return false
            }
        }
        prefs.mailFrom = from.text.toString().trim()
        prefs.imapHost = imapHost.text.toString().trim()
        prefs.imapPort = intOf(imapPort, 993, 1, 65535)
        prefs.imapSecurity = secValues[imapSec.selectedItemPosition]
        prefs.smtpHost = smtpHost.text.toString().trim()
        prefs.smtpPort = intOf(smtpPort, 465, 1, 65535)
        prefs.smtpSecurity = secValues[smtpSec.selectedItemPosition]
        prefs.mailRealtimeMin = intOf(mailRealtime, 5, 1, 1440)
        prefs.mailAutoMobile = mailMobile.isChecked
        prefs.mailPollSec = intOf(mailPoll, 15, 5, 600)
        prefs.mailTimeoutMin = intOf(mailTimeout, 10, 1, 360)
        prefs.mailFolder = folder.text.toString().trim().ifEmpty { "INBOX" }
        prefs.serverTz = zone
        // интервал мог измениться: пересоздаём задание
        val js = getSystemService(android.app.job.JobScheduler::class.java)
        js?.cancel(1001)
        JobSetup.apply(this)
        Updater.get(this).refresh(false)
        return true
    }

    private fun updateStaleButton() {
        clearStale.text = "Очистить список ненужных ID (сейчас: " + Updater.get(this).staleCount() + ")"
    }

    private fun show(s: String, error: Boolean) {
        result.text = s
        result.setTextColor(if (error) pal.errText else pal.text)
    }

    private fun testServer() {
        val h = host.text.toString().trim()
        val p = intOf(port, 8753, 1, 65535)
        show("Проверка…", false)
        Thread {
            var msg: String
            var err = false
            try {
                val i = LanClient(h, p).info()
                msg = "Сервер найден: " + i.server + ", записей: " + i.rows
            } catch (e: Exception) {
                err = true
                msg = "Сервер недоступен: " + (e.message ?: e.javaClass.simpleName)
            }
            runOnUiThread { if (!isDestroyed) show(msg, err) }
        }.start()
    }

    private fun testMail() {
        // проверяем значения из полей, не сохраняя их
        if (!save()) return
        show("Проверка входа в почту…", false)
        Thread {
            val problem = try {
                MailRequest.testLogin(prefs)
            } catch (e: Exception) {
                e.message ?: e.javaClass.simpleName
            }
            runOnUiThread {
                if (!isDestroyed) {
                    if (problem == null) show("Вход в IMAP и SMTP выполнен успешно. Настройки сохранены.", false)
                    else show(problem, true)
                }
            }
        }.start()
    }
}
