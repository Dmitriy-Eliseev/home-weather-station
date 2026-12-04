/*
 * Program:   weather-app
 * File:      Db.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

/** Локальная копия базы погодной станции: та же таблица, что на сервере. */
class WeatherDb private constructor(context: Context) :
    SQLiteOpenHelper(context, "weather.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(SCHEMA)
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        // схема пока одна
    }

    companion object {
        const val SCHEMA =
            "CREATE TABLE IF NOT EXISTS \"Sensors data\" (\"ID\" INTEGER UNIQUE,\"Timestamp\" INTEGER UNIQUE," +
                "\"DS18B20_temp\" REAL,\"BMP280_press\" REAL,\"HTU21D_hum\" REAL,\"BMP280_temp\" REAL," +
                "\"HTU21D_temp\" REAL,\"BMP280_HTU21D_avg_temp\" REAL,PRIMARY KEY(\"ID\" AUTOINCREMENT))"

        @Volatile
        private var instance: WeatherDb? = null

        fun get(context: Context): WeatherDb {
            val i = instance
            if (i != null) return i
            return synchronized(this) {
                instance ?: WeatherDb(context.applicationContext).also { instance = it }
            }
        }
    }
}
