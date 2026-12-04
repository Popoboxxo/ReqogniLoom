plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
}

android {
    namespace = "dev.reqogniloom.android.feature.car"
    compileSdk = 35

    // AAOS platform API (android.car.*) — the optional library ships in the SDK
    // (platforms/android-35/optional/android.car.jar). Only call it behind a
    // FEATURE_AUTOMOTIVE check; the car module also builds into the phone APK.
    useLibrary("android.car")

    defaultConfig {
        // androidx.car.app:app-automotive requires API 29 (AAOS).
        minSdk = 29
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    testOptions {
        unitTests.isIncludeAndroidResources = true
    }
}

dependencies {
    // app-automotive provides CarAppActivity but pins app:1.4.0, which lacks
    // createTtsAnnouncement/CarUxRestrictionsManager. The explicit app:1.7.0
    // wins the resolution (higher version) and keeps the AAOS activity.
    implementation(libs.androidx.car.app)
    implementation(libs.androidx.car.app.automotive)
    implementation(libs.kotlinx.coroutines.android)
    // lifecycleScope + DefaultLifecycleObserver for the per-screen coroutine
    // scope and the TTS shutdown (ANDROID-15).
    implementation(libs.androidx.lifecycle.runtime.ktx)

    testImplementation(libs.junit)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.androidx.car.app.testing)
    testImplementation(libs.kotlinx.coroutines.test)

    androidTestImplementation(libs.androidx.junit)
    androidTestImplementation(libs.androidx.test.runner)
}
