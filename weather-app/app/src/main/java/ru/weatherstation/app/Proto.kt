/*
 * Program:   weather-app
 * File:      Proto.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteStatement
import java.io.IOException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.CRC32

/**
 * Кодек протокола weather-base (см. PROTOCOL.md): двоичные записи по 65 байт и
 * контрольные суммы блоков по 1024 ID. Тот же код считает суммы локальной базы
 * и базы, полученной по почте, - формат сумм везде одинаков.
 */
object Proto {
    const val REC = 65
    const val CHUNK = 1024
    const val TABLE = "\"Sensors data\""
    const val COLS = "\"ID\",\"Timestamp\",\"DS18B20_temp\",\"BMP280_press\",\"HTU21D_hum\"," +
        "\"BMP280_temp\",\"HTU21D_temp\",\"BMP280_HTU21D_avg_temp\""
    private const val INSERT_SQL =
        "INSERT OR REPLACE INTO $TABLE ($COLS) VALUES (?,?,?,?,?,?,?,?)"

    /** Проверенный ответ /v1/rows. */
    class Page(val data: ByteArray, val count: Int, val more: Boolean)

    fun parsePage(data: ByteArray): Page {
        if (data.size < 16 || String(data, 0, 4, Charsets.ISO_8859_1) != "WBR1") {
            throw IOException("Ответ сервера не похож на данные weather-base")
        }
        val bb = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN)
        val count = bb.getInt(4)
        val flags = bb.getInt(8)
        if (count < 0 || data.size.toLong() != 12L + count.toLong() * REC + 4L) {
            throw IOException("Неверная длина ответа сервера")
        }
        val crc = CRC32()
        crc.update(data, 12, count * REC)
        val expected = bb.getInt(12 + count * REC).toLong() and 0xFFFFFFFFL
        if (crc.value != expected) throw IOException("Контрольная сумма ответа не совпала")
        return Page(data, count, (flags and 1) != 0)
    }

    private fun bindRecord(st: SQLiteStatement, bb: ByteBuffer, off: Int) {
        val mask = bb.get(off).toInt() and 0xFF
        st.clearBindings()
        st.bindLong(1, bb.getLong(off + 1))
        if ((mask and 0x40) != 0) st.bindNull(2) else st.bindLong(2, bb.getLong(off + 9))
        for (i in 0 until 6) {
            if ((mask and (1 shl i)) != 0) st.bindNull(3 + i) else st.bindDouble(3 + i, bb.getDouble(off + 17 + 8 * i))
        }
    }

    /** Вставляет записи страницы (INSERT OR REPLACE). Вызывать внутри транзакции. */
    fun insertPage(db: SQLiteDatabase, page: Page) {
        val st = db.compileStatement(INSERT_SQL)
        try {
            val bb = ByteBuffer.wrap(page.data).order(ByteOrder.LITTLE_ENDIAN)
            for (i in 0 until page.count) {
                bindRecord(st, bb, 12 + i * REC)
                st.executeInsert()
            }
        } finally {
            st.close()
        }
    }

    /** Вставляет записи из курсора (столбцы в порядке COLS). Вызывать внутри транзакции. */
    fun insertFromCursor(db: SQLiteDatabase, c: Cursor): Int {
        val st = db.compileStatement(INSERT_SQL)
        var n = 0
        try {
            while (c.moveToNext()) {
                st.clearBindings()
                st.bindLong(1, c.getLong(0))
                if (c.isNull(1)) st.bindNull(2) else st.bindLong(2, c.getLong(1))
                for (i in 0 until 6) {
                    if (c.isNull(2 + i)) st.bindNull(3 + i) else st.bindDouble(3 + i, c.getDouble(2 + i))
                }
                st.executeInsert()
                n++
            }
        } finally {
            st.close()
        }
        return n
    }

    private fun pack(c: Cursor, bb: ByteBuffer) {
        bb.clear()
        var mask = 0
        val tsNull = c.isNull(1)
        if (tsNull) mask = mask or 0x40
        val v = DoubleArray(6)
        for (i in 0 until 6) {
            if (c.isNull(2 + i)) mask = mask or (1 shl i) else v[i] = c.getDouble(2 + i)
        }
        bb.put(mask.toByte())
        bb.putLong(c.getLong(0))
        bb.putLong(if (tsNull) 0L else c.getLong(1))
        for (x in v) bb.putDouble(x)
    }

    /**
     * CRC-32 блоков базы. Блок k - записи с ID от k*1024+1 до (k+1)*1024; у пустого
     * блока сумма 0. [upTo] ограничивает ID сверху (для слияния с почтовой копией).
     */
    fun digest(db: SQLiteDatabase, upTo: Long = Long.MAX_VALUE): LongArray {
        val out = ArrayList<Long>()
        val bb = ByteBuffer.allocate(REC).order(ByteOrder.LITTLE_ENDIAN)
        val crc = CRC32()
        var cur = -1L
        val sql = "SELECT $COLS FROM $TABLE WHERE \"ID\">0 AND \"ID\"<=$upTo ORDER BY \"ID\""
        db.rawQuery(sql, null).use { c ->
            while (c.moveToNext()) {
                val chunk = (c.getLong(0) - 1) / CHUNK
                if (chunk != cur) {
                    if (cur >= 0) out.add(crc.value)
                    var k = cur + 1
                    while (k < chunk) {
                        out.add(0L)
                        k++
                    }
                    cur = chunk
                    crc.reset()
                }
                pack(c, bb)
                crc.update(bb.array(), 0, REC)
            }
        }
        if (cur >= 0) out.add(crc.value)
        return out.toLongArray()
    }
}
