/*
 * Program:   weather-app
 * File:      Sync.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Синхронизация локальной базы. Вызывать под общей блокировкой (см. Updater):
 * одновременно может идти только одна запись в базу.
 *
 * Принцип: на накопитель пишутся только действительно изменившиеся записи -
 * новые строки дописываются, а изменённые на сервере блоки по 1024 ID
 * перезаписываются по результатам сравнения контрольных сумм.
 */
object Sync {
    private const val VERIFY_EVERY_MS = 24L * 3600L * 1000L

    class Result(val appended: Int, val repairedChunks: Int, val verified: Boolean)

    private fun countAndMax(db: SQLiteDatabase): Pair<Long, Long> {
        db.rawQuery("SELECT COUNT(*), COALESCE(MAX(\"ID\"),0) FROM ${Proto.TABLE} WHERE \"ID\">0", null).use { c ->
            c.moveToFirst()
            return Pair(c.getLong(0), c.getLong(1))
        }
    }

    private fun lastId(page: Proto.Page): Long {
        val bb = ByteBuffer.wrap(page.data).order(ByteOrder.LITTLE_ENDIAN)
        return bb.getLong(12 + (page.count - 1) * Proto.REC + 1)
    }

    private inline fun transaction(db: SQLiteDatabase, body: () -> Unit) {
        db.beginTransaction()
        try {
            body()
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    /** Обновление по локальной сети. */
    fun lan(context: Context, prefs: Prefs, client: LanClient, info: LanClient.Info, forceVerify: Boolean): Result {
        val db = WeatherDb.get(context).writableDatabase

        // 1. Сервер «откатился» назад (удалили хвост) - убираем лишнее.
        var localMax = countAndMax(db).second
        if (info.maxId < localMax) {
            db.execSQL("DELETE FROM ${Proto.TABLE} WHERE \"ID\">${info.maxId}")
            localMax = countAndMax(db).second
        }

        // 2. Новые записи: обычный и самый дешёвый случай.
        var appended = 0
        var after = localMax
        while (true) {
            val page = client.rows(after)
            if (page.count > 0) {
                transaction(db) { Proto.insertPage(db, page) }
                appended += page.count
                after = lastId(page)
            }
            if (!page.more || page.count == 0) break
        }

        // 3. Когда сверять содержимое: по просьбе пользователя, раз в сутки
        //    или если число записей не сошлось (на сервере что-то удалили).
        val (count, maxId) = countAndMax(db)
        var verify = forceVerify || System.currentTimeMillis() - prefs.lastVerifyMs > VERIFY_EVERY_MS
        if (maxId == info.maxId && count != info.rows) verify = true
        var repaired = 0
        if (verify) {
            repaired = verifyChunks(db, client, info.maxId)
            prefs.lastVerifyMs = System.currentTimeMillis()
        }
        return Result(appended, repaired, verify)
    }

    private fun verifyChunks(db: SQLiteDatabase, client: LanClient, serverMaxId: Long): Int {
        val dg = client.digest(true)
        val mine = Proto.digest(db)
        var repaired = 0
        for (k in dg.crc.indices) {
            if (k < mine.size && mine[k] == dg.crc[k]) continue
            val lo = k.toLong() * dg.chunk
            val hi = lo + dg.chunk
            val page = client.rows(lo, hi, dg.chunk)
            transaction(db) {
                db.execSQL("DELETE FROM ${Proto.TABLE} WHERE \"ID\">$lo AND \"ID\"<=$hi")
                Proto.insertPage(db, page)
            }
            repaired++
        }
        // Дайджест мог быть посчитан раньше, чем мы дописали свежие строки: их не трогаем.
        val tail = maxOf(dg.crc.size.toLong() * dg.chunk, serverMaxId)
        db.execSQL("DELETE FROM ${Proto.TABLE} WHERE \"ID\">$tail")
        return repaired
    }

    /** Проверяет, что файл - действительно база погодной станции. */
    fun validateFile(path: String) {
        val src = try {
            SQLiteDatabase.openDatabase(path, null, SQLiteDatabase.OPEN_READONLY)
        } catch (e: Exception) {
            throw IOException("Полученный файл не является базой SQLite")
        }
        try {
            try {
                src.rawQuery("SELECT COUNT(*) FROM ${Proto.TABLE}", null).use { it.moveToFirst() }
            } catch (e: Exception) {
                throw IOException("В полученной базе нет таблицы данных станции")
            }
            src.rawQuery("PRAGMA quick_check", null).use { c ->
                val r = if (c.moveToFirst()) c.getString(0) else ""
                if (r != "ok") throw IOException("Полученная база повреждена")
            }
        } finally {
            src.close()
        }
    }

    /**
     * Слияние с базой, пришедшей по почте. Источник считается верным до своего
     * последнего ID; более новые записи, уже имеющиеся локально, не затрагиваются.
     * Возвращает число перезаписанных блоков.
     */
    fun mergeFile(context: Context, path: String): Int {
        val local = WeatherDb.get(context).writableDatabase
        val src = SQLiteDatabase.openDatabase(path, null, SQLiteDatabase.OPEN_READONLY)
        try {
            val srcMax = countAndMax(src).second
            val theirs = Proto.digest(src)
            val mine = Proto.digest(local, srcMax)
            var changed = 0
            for (k in theirs.indices) {
                if (k < mine.size && mine[k] == theirs[k]) continue
                val lo = k.toLong() * Proto.CHUNK
                val hi = lo + Proto.CHUNK
                val upper = if (hi < srcMax) hi else srcMax
                transaction(local) {
                    local.execSQL("DELETE FROM ${Proto.TABLE} WHERE \"ID\">$lo AND \"ID\"<=$upper")
                    src.rawQuery(
                        "SELECT ${Proto.COLS} FROM ${Proto.TABLE} WHERE \"ID\">$lo AND \"ID\"<=$hi ORDER BY \"ID\"",
                        null,
                    ).use { c -> Proto.insertFromCursor(local, c) }
                }
                changed++
            }
            return changed
        } finally {
            src.close()
        }
    }
}
