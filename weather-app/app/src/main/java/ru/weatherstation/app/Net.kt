/*
 * Program:   weather-app
 * File:      Net.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities

/** Состояние сети устройства. */
object Net {
    class State(
        /** Есть какое-либо активное подключение. */
        val connected: Boolean,
        /** Есть проверенный выход в Интернет. */
        val internet: Boolean,
        /** Подключение допускает обращение к серверу в локальной сети. */
        val lanCapable: Boolean,
        /** Трафик платный/мобильный: стоит спросить перед скачиванием большого файла. */
        val metered: Boolean,
        val mobile: Boolean,
    )

    private val NONE = State(connected = false, internet = false, lanCapable = false, metered = false, mobile = false)

    fun state(context: Context, lanOnlyWifi: Boolean): State {
        val cm = context.getSystemService(ConnectivityManager::class.java) ?: return NONE
        val net = cm.activeNetwork ?: return NONE
        val caps = cm.getNetworkCapabilities(net) ?: return NONE
        val wifi = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
        val cell = caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)
        val internet = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        val lan = if (lanOnlyWifi) wifi else true
        return State(
            connected = true,
            internet = internet,
            lanCapable = lan,
            metered = cm.isActiveNetworkMetered,
            mobile = cell && !wifi,
        )
    }
}
