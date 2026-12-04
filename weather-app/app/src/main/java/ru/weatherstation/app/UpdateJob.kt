/*
 * Program:   weather-app
 * File:      UpdateJob.kt
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

package ru.weatherstation.app

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context

/**
 * Периодическое фоновое обновление через JobScheduler (системный планировщик:
 * сам группирует задания с другими приложениями, поэтому почти не влияет на заряд).
 * Задание выполняется только в Wi-Fi (неизмеряемая сеть) и при нормальном заряде батареи.
 * Если сервера в сети нет, задание заканчивается за 1-2 секунды.
 */
class UpdateJobService : JobService() {
    @Volatile
    private var worker: Thread? = null

    override fun onStartJob(params: JobParameters): Boolean {
        val t = Thread({
            try {
                Updater.get(applicationContext).refreshBlocking(false)
            } catch (e: Throwable) {
                // следующий запуск повторит попытку
            } finally {
                jobFinished(params, false)
            }
        }, "weather-job")
        worker = t
        t.start()
        return true
    }

    override fun onStopJob(params: JobParameters): Boolean {
        worker?.interrupt()
        return false
    }
}

object JobSetup {
    private const val JOB_ID = 1001

    /** Приводит расписание в соответствие с настройками. */
    fun apply(context: Context) {
        val js = context.getSystemService(JobScheduler::class.java) ?: return
        val prefs = Prefs(context)
        if (!prefs.bgEnabled) {
            js.cancel(JOB_ID)
            return
        }
        val interval = maxOf(prefs.bgIntervalMin, 15) * 60_000L
        val existing = js.getPendingJob(JOB_ID)
        if (existing != null && existing.intervalMillis == interval) return   // не сбрасываем отсчёт
        val info = JobInfo.Builder(JOB_ID, ComponentName(context, UpdateJobService::class.java))
            .setPeriodic(interval)
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED)
            .setRequiresBatteryNotLow(true)
            .setPersisted(true)
            .build()
        js.schedule(info)
    }
}
