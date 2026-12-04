/*
 * Program:   weather-app
 * File:      build.gradle.kts
 * Created:   2026-12-02
 *
 * Copyright (C) 2026 Dmitriy Eliseev
 * SPDX-License-Identifier: MIT
 */

plugins {
    id("com.android.application")
}

android {
    namespace = "ru.weatherstation.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "ru.weatherstation.app"
        minSdk = 28            // Android 9
        targetSdk = 36
        versionCode = 1
        versionName = "1.0.0"
    }

    buildTypes {
        release {
            // По умолчанию release подписывается отладочным ключом, чтобы проект собирался без
            // собственного хранилища ключей. Для распространения APK подпишите его своим ключом
            // (см. docs/BUILD_AND_RELEASE.md).
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
// Сторонних библиотек нет: только Android SDK и стандартная библиотека Kotlin.
