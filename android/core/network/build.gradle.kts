plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "dev.reqogniloom.android.core.network"
    compileSdk = 35

    defaultConfig {
        minSdk = 26
    }

    // ServerUrl reads BuildConfig.DEBUG to decide whether plain HTTP is allowed
    // for any host (debug) or only for the emulator/loopback dev stack (release).
    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    api(libs.kotlinx.coroutines.android)
    api(libs.kotlinx.serialization.json)
    // Types from these two are part of the public surface (CookieJar,
    // OkHttpClient, HttpClient), so consumers need them on their compile
    // classpath.
    api(libs.okhttp)
    api(libs.ktor.client.core)

    implementation(libs.ktor.client.okhttp)
    implementation(libs.ktor.client.content.negotiation)
    implementation(libs.ktor.serialization.kotlinx.json)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)
}
