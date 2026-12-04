/*
 * Program:   weather-app
 * File:      Updater.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.os.Handler
import android.os.Looper
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/** Есть ли в текущей сети сервер weather-base. */
enum class LanState { UNKNOWN, FOUND, ABSENT }

/** Снимок состояния обновления для интерфейса. */
data class AppState(
    val busy: Boolean = false,
    val busyText: String = "",
    val lan: LanState = LanState.UNKNOWN,
    val connected: Boolean = true,
    val internet: Boolean = true,
    val mobile: Boolean = false,
    val metered: Boolean = false,
    val error: String? = null,
    val mailBusy: Boolean = false,
    val mailText: String = "",
    val mailResult: String? = null,
    val mailResultOk: Boolean = true,
    /** Увеличивается, когда содержимое локальной базы изменилось. */
    val dataVersion: Int = 0,
)

/**
 * Координатор обновления базы. Если в текущей сети есть сервер weather-base - прямой запрос
 * к нему; если сервера нет, но есть Интернет - запрос по почте. Для пользователя это один
 * и тот же способ обновления.
 */
class Updater private constructor(private val app: Context) {
    val prefs = Prefs(app)

    /** Блокировка записи в локальную базу. */
    val dbLock = Any()

    private val main = Handler(Looper.getMainLooper())
    private val io: ExecutorService = Executors.newSingleThreadExecutor()
    private val refreshing = AtomicBoolean(false)
    private val mailRunning = AtomicBoolean(false)

    @Volatile
    private var mailCancel = false

    @Volatile
    private var mailWorker: Thread? = null

    private val staleLock = Any()

    @Volatile
    private var lastPurgeMs = 0L

    /** Принудительное обновление попросили во время другого обновления: повторить по его окончании. */
    private val forceQueued = AtomicBoolean(false)

    @Volatile
    var state = AppState()
        private set

    private val listeners = CopyOnWriteArrayList<() -> Unit>()

    fun addListener(l: () -> Unit) {
        listeners.add(l)
    }

    fun removeListener(l: () -> Unit) {
        listeners.remove(l)
    }

    private fun update(f: (AppState) -> AppState) {
        synchronized(this) { state = f(state) }
        main.post { for (l in listeners) l() }
    }

    /** Очищает локальную базу и загружает её заново (по сети, если сервер рядом). */
    fun resetDb() {
        io.execute {
            try {
                synchronized(dbLock) {
                    // файл не удаляем: читатели базы (интерфейс) продолжают работать с тем же соединением
                    val db = WeatherDb.get(app).writableDatabase
                    db.beginTransaction()
                    try {
                        db.execSQL("DELETE FROM ${Proto.TABLE}")
                        db.execSQL("DELETE FROM sqlite_sequence WHERE name='Sensors data'")
                        db.setTransactionSuccessful()
                    } finally {
                        db.endTransaction()
                    }
                    prefs.lastUpdate = 0L
                    prefs.lastSource = ""
                    prefs.lastVerifyMs = 0L
                }
                update { it.copy(dataVersion = it.dataVersion + 1) }
            } catch (e: Exception) {
                update { it.copy(error = "Не удалось сбросить базу: " + (e.message ?: e.javaClass.simpleName)) }
                return@execute
            }
            if (refreshing.compareAndSet(false, true)) {
                try {
                    doRefresh(true)
                    while (forceQueued.getAndSet(false)) doRefresh(true)
                } finally {
                    refreshing.set(false)
                }
                purgeStale()
            } else {
                forceQueued.set(true)
            }
        }
    }

    // ---------- Локальная сеть ----------

    /**
     * Обновить базу: напрямую, если рядом сервер, иначе по почте. [force] - обновление по просьбе
     * пользователя (сверка содержимого; по почте - новый запрос, даже если прежний ещё ожидался).
     */
    fun refresh(force: Boolean) {
        if (!refreshing.compareAndSet(false, true)) {
            if (force) forceQueued.set(true)
            return
        }
        io.execute {
            try {
                doRefresh(force)
                while (forceQueued.getAndSet(false)) doRefresh(true)
            } finally {
                refreshing.set(false)
            }
            purgeStale()      // после снятия флага: долгая работа с почтой не блокирует обновления
        }
    }

    /** То же, но в вызывающем потоке и с ожиданием ответа по почте (для фонового задания). */
    fun refreshBlocking(force: Boolean) {
        if (!refreshing.compareAndSet(false, true)) return
        try {
            doRefresh(force)
            while (forceQueued.getAndSet(false)) doRefresh(true)
        } finally {
            refreshing.set(false)
        }
        purgeStale()
        val w = mailWorker
        if (w != null && w.isAlive) {
            try {
                w.join()
            } catch (e: InterruptedException) {
                // задание остановлено системой: запрос остаётся ожидающим и будет проверен позже
                mailCancel = true
                Thread.currentThread().interrupt()
            }
        }
    }

    private fun doRefresh(force: Boolean) {
        update { it.copy(busy = true, busyText = "Проверка сети…") }
        try {
            val net = Net.state(app, prefs.lanOnlyWifi)
            update {
                it.copy(connected = net.connected, internet = net.internet, mobile = net.mobile, metered = net.metered)
            }
            if (!net.connected || !net.lanCapable) {
                update { it.copy(lan = LanState.ABSENT, error = null) }
                updateByMail(net, force)
                return
            }
            val client = LanClient(prefs.serverHost.trim(), prefs.serverPort)
            val info = try {
                client.info()
            } catch (e: Exception) {
                null
            }
            if (info == null) {
                update { it.copy(lan = LanState.ABSENT, error = null) }
                updateByMail(net, force)
                return
            }
            update { it.copy(lan = LanState.FOUND, busyText = "Обновление базы…") }
            if (info.proto != 1) {
                update {
                    it.copy(error = "Сервер использует версию протокола ${info.proto}, приложение её не поддерживает. Обновите приложение.")
                }
                return
            }
            val r = synchronized(dbLock) { Sync.lan(app, prefs, client, info, force) }
            prefs.lastUpdate = info.time
            prefs.lastSource = "lan"
            prefs.serverPressureUnit = info.pressureUnit
            supersedePendingMail()
            val changed = r.appended > 0 || r.repairedChunks > 0
            update { it.copy(error = null, dataVersion = if (changed) it.dataVersion + 1 else it.dataVersion) }
        } catch (e: Exception) {
            update { it.copy(error = "Ошибка обновления: " + (e.message ?: e.javaClass.simpleName)) }
        } finally {
            update { it.copy(busy = false, busyText = "") }
        }
    }

    // ---------- Ответы на почтовые запросы, которые уже не нужны ----------

    private fun readStale(): MutableList<Pair<String, Long>> {
        val out = ArrayList<Pair<String, Long>>()
        for (part in prefs.staleIds.split(",")) {
            val i = part.indexOf(':')
            if (i <= 0) continue
            val t = part.substring(i + 1).toLongOrNull() ?: continue
            out.add(Pair(part.substring(0, i), t))
        }
        return out
    }

    private fun writeStale(list: List<Pair<String, Long>>) {
        prefs.staleIds = list.joinToString(",") { it.first + ":" + it.second }
    }

    /** Запоминает ID запроса, ответ на который больше не нужен (письмо удалим, когда придёт). */
    private fun addStale(id: String) {
        synchronized(staleLock) {
            val list = readStale()
            if (list.none { it.first == id }) list.add(Pair(id, System.currentTimeMillis()))
            while (list.size > MAX_STALE) list.removeAt(0)
            writeStale(list)
        }
    }

    /** База обновилась по сети: ожидание ответа по почте больше не нужно. */
    private fun supersedePendingMail() {
        synchronized(staleLock) {
            val id = prefs.pendingId
            if (id.isNotEmpty()) {
                prefs.pendingId = ""
                prefs.pendingSentMs = 0L
                addStale(id)
            }
        }
        if (mailRunning.get()) mailCancel = true
    }

    /** Время ожидания вышло: запрос больше не ждём, ответ (если придёт) удалим. */
    private fun abandonPending(id: String) {
        synchronized(staleLock) {
            if (prefs.pendingId == id) {
                prefs.pendingId = ""
                prefs.pendingSentMs = 0L
            }
            addStale(id)
        }
    }

    fun staleCount(): Int = synchronized(staleLock) { readStale().size }

    /** Очищает список ненужных ID (письма с ответами на них останутся в ящике). */
    fun clearStale() {
        synchronized(staleLock) { prefs.staleIds = "" }
    }

    /** Удаляет из почтового ящика ответы на ненужные запросы. */
    private fun purgeStale() {
        try {
            val now = System.currentTimeMillis()
            synchronized(staleLock) {
                val old = prefs.pendingId
                if (old.isNotEmpty() && !hasPendingMail() && !mailRunning.get()) abandonPending(old)
            }
            val ids = synchronized(staleLock) {
                val list = readStale().filter { now - it.second <= STALE_KEEP_MS }
                writeStale(list)
                list.map { it.first }
            }
            if (ids.isEmpty()) return
            if (now - lastPurgeMs < PURGE_EVERY_MS) return
            if (MailRequest.checkSettings(prefs) != null) return
            val net = Net.state(app, false)
            if (!net.connected || !net.internet || net.mobile || net.metered) return
            lastPurgeMs = now
            MailRequest.purge(prefs, ids)
        } catch (e: Exception) {
            // повторим при следующем обновлении
        }
    }

    // ---------- Почта ----------

    /** Есть ли отправленный и ещё не обработанный запрос базы. */
    fun hasPendingMail(): Boolean =
        prefs.pendingId.isNotEmpty() &&
            System.currentTimeMillis() - prefs.pendingSentMs <= prefs.mailTimeoutMin.coerceIn(1, 360) * 60_000L

    /** Сервера в сети нет: обновляемся по почте, если есть Интернет и настроена почта. */
    private fun updateByMail(net: Net.State, force: Boolean) {
        if (!net.connected || !net.internet) {
            if (force) update { it.copy(error = "Сервер станции в этой сети не найден, а Интернета нет: обновить базу нельзя.") }
            return
        }
        if (MailRequest.checkSettings(prefs) != null) {
            if (force) {
                update {
                    it.copy(error = "Сервер станции в этой сети не найден. Чтобы обновлять базу по почте, заполните настройки почты (⚙).")
                }
            }
            return
        }
        if (mailRunning.get()) return
        if (!force) {
            if ((net.mobile || net.metered) && !prefs.mailAutoMobile) return
            val gap = prefs.mailRealtimeMin.coerceIn(1, 1440) * 60_000L
            if (!hasPendingMail() && System.currentTimeMillis() - prefs.lastMailEndMs < gap) return
        } else {
            // по просьбе пользователя - новый запрос, прежний ожидавшийся считаем ненужным
            synchronized(staleLock) {
                val old = prefs.pendingId
                if (old.isNotEmpty()) abandonPending(old)
            }
        }
        startMail()
    }

    /** Запрашивает базу по почте или продолжает ожидание ответа на ранее отправленный запрос. */
    private fun startMail() {
        if (!mailRunning.compareAndSet(false, true)) return
        mailCancel = false
        synchronized(staleLock) {
            // просроченный запрос уже не получит ответа: забываем его, письма удалим позже
            val old = prefs.pendingId
            if (old.isNotEmpty() && !hasPendingMail()) {
                prefs.pendingId = ""
                prefs.pendingSentMs = 0L
                addStale(old)
            }
        }
        update { it.copy(mailBusy = true, mailText = "Подготовка…", mailResult = null) }
        val worker = Thread({
            try {
                val req = MailRequest(app, prefs, dbLock, { t -> update { s -> s.copy(mailText = t) } }, { mailCancel }, { id -> abandonPending(id) })
                val out = req.run()
                update {
                    it.copy(
                        // успех не показываем отдельным сообщением: время обновления видно в шапке
                        mailResult = if (out.ok) null else out.message,
                        mailResultOk = out.ok,
                        dataVersion = if (out.ok) it.dataVersion + 1 else it.dataVersion,
                    )
                }
            } catch (e: Throwable) {
                update { it.copy(mailResult = "Ошибка: " + (e.message ?: e.javaClass.simpleName), mailResultOk = false) }
            } finally {
                prefs.lastMailEndMs = System.currentTimeMillis()
                mailRunning.set(false)
                update { it.copy(mailBusy = false, mailText = "") }
            }
        }, "mail-request")
        mailWorker = worker
        worker.start()
    }

    fun cancelMail() {
        mailCancel = true
    }

    fun dismissMailResult() {
        update { it.copy(mailResult = null) }
    }

    companion object {
        private const val STALE_KEEP_MS = 7L * 3600L * 1000L      // сервер игнорирует запросы старше 6 ч
        private const val PURGE_EVERY_MS = 10L * 60L * 1000L
        private const val MAX_STALE = 20

        @Volatile
        private var instance: Updater? = null

        fun get(context: Context): Updater {
            val i = instance
            if (i != null) return i
            return synchronized(this) {
                instance ?: Updater(context.applicationContext).also { instance = it }
            }
        }
    }
}
