import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
}

// ---------------------------------------------------------------------------
// Release signing
//
// Credentials come from android/keystore.properties (gitignored) or the
// environment; environment variables win. Nothing secret is ever committed:
// android/.gitignore excludes keystore.properties, *.jks and *.keystore, and
// keystore.properties.example documents the keys.
// ---------------------------------------------------------------------------
val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties = Properties().apply {
    if (keystorePropertiesFile.isFile) {
        keystorePropertiesFile.inputStream().use { load(it) }
    }
}

fun signingValue(property: String, env: String): String? =
    System.getenv(env)?.takeIf { it.isNotBlank() }
        ?: keystoreProperties.getProperty(property)?.takeIf { it.isNotBlank() }

val keystorePath = signingValue("storeFile", "ANDROID_KEYSTORE_FILE")
val keystorePassword = signingValue("storePassword", "ANDROID_KEYSTORE_PASSWORD")
val keyAliasValue = signingValue("keyAlias", "ANDROID_KEY_ALIAS")
val keyPasswordValue = signingValue("keyPassword", "ANDROID_KEY_PASSWORD")

val releaseSigningConfigured = listOf(
    keystorePath,
    keystorePassword,
    keyAliasValue,
    keyPasswordValue,
).all { it != null }

/** Gradle does not expand `~`; an env file may well contain it. */
fun resolveKeystore(path: String): File {
    val expanded = if (path == "~" || path.startsWith("~/")) {
        System.getProperty("user.home") + path.removePrefix("~")
    } else {
        path
    }
    return rootProject.file(expanded)
}

// ---------------------------------------------------------------------------
// Version stamping
//
// `-PappVersion=…` / `-PversionCode=…`; CI passes the repo VERSION file. The
// defaults keep a plain local build working.
//
// ANDROID-13: `versionCode` is derived from the SemVer, not from
// `github.run_number` — that counter runs per workflow file, so a release APK
// could carry a lower code than a previously installed PR debug build and never
// update. Formula: major*1_000_000 + minor*1_000 + patch*10 + prerelease
// counter. A final release uses 9 and prereleases are clamped to 0..8, so a
// release always installs over its own prereleases (at most 9 prereleases per
// patch version; two pre-releases beyond that share a code). `-PversionCode`
// still overrides everything.
// ---------------------------------------------------------------------------
val appVersionName =
    (findProperty("appVersion") as String?)?.takeIf { it.isNotBlank() } ?: "0.1.0"

fun semVerToVersionCode(version: String): Int {
    val match = Regex("""^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?""")
        .find(version.trim())
        ?: return 1
    val major = match.groupValues[1].toIntOrNull() ?: 0
    val minor = match.groupValues[2].toIntOrNull() ?: 0
    val patch = match.groupValues[3].toIntOrNull() ?: 0
    val prerelease = match.groupValues[4]
    val counter = if (prerelease.isEmpty()) {
        9
    } else {
        val trailing = Regex("""(\d+)$""").find(prerelease)?.groupValues?.get(1)?.toIntOrNull()
            ?: 1
        trailing.coerceIn(0, 8)
    }
    return major * 1_000_000 + minor * 1_000 + patch * 10 + counter
}

val appVersionCode =
    (findProperty("versionCode") as String?)?.toIntOrNull() ?: semVerToVersionCode(appVersionName)

android {
    namespace = "dev.reqogniloom.android.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "dev.reqogniloom.android"
        // 29 is required by androidx.car.app:app-automotive (AAOS surface, P4).
        // On-device STT still needs 31+; older devices get the explicit message.
        minSdk = 29
        targetSdk = 35
        versionCode = appVersionCode
        versionName = appVersionName

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        // SEC-04 / DEV-13: the debug APK is the LAN-dev artifact and must allow
        // plain HTTP; release stays HTTPS-only. A `src/debug/AndroidManifest.xml`
        // overlay with tools:replace did NOT survive the merge (the built debug
        // APK still carried false, caught by the CI guard), so the value is a
        // variant manifest placeholder instead.
        manifestPlaceholders["usesCleartextTraffic"] = "false"
    }

    signingConfigs {
        if (releaseSigningConfigured) {
            create("release") {
                // A relative storeFile is resolved against `android/`.
                storeFile = resolveKeystore(keystorePath!!)
                storePassword = keystorePassword
                keyAlias = keyAliasValue
                keyPassword = keyPasswordValue
            }
        }
    }

    buildTypes {
        debug {
            manifestPlaceholders["usesCleartextTraffic"] = "true"
        }
        release {
            isMinifyEnabled = false
            // Null when no keystore is configured: assembleRelease then produces
            // app-release-unsigned.apk instead of failing (see the warning below).
            signingConfig = signingConfigs.findByName("release")
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    buildFeatures {
        compose = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        // Gradle's PatternSet has no brace expansion: the single
        // "/META-INF/{AL2.0,LGPL2.1}" entry excluded nothing (ANDROID-19).
        resources.excludes += setOf(
            "/META-INF/AL2.0",
            "/META-INF/LGPL2.1",
        )
    }
}

dependencies {
    implementation(project(":core:network"))
    implementation(project(":core:auth"))
    implementation(project(":core:queue"))
    implementation(project(":core:speech"))
    implementation(project(":feature:capture"))
    implementation(project(":feature:interview"))
    implementation(project(":feature:search"))
    implementation(project(":feature:car"))

    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.navigation.compose)

    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.foundation)
    implementation(libs.compose.material3)
    implementation(libs.compose.ui.tooling.preview)
    debugImplementation(libs.compose.ui.tooling)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)

    androidTestImplementation(libs.androidx.junit)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    debugImplementation(libs.compose.ui.test.manifest)
}

// A release build without signing material must not fail — but it must say so
// loudly, because app-release-unsigned.apk cannot be installed.
val buildLogger = logger
gradle.taskGraph.whenReady {
    val wantsRelease = allTasks.any {
        it.name == "assembleRelease" || it.name == "bundleRelease" || it.name == "packageRelease"
    }
    if (wantsRelease && !releaseSigningConfigured) {
        buildLogger.warn(
            "WARNING: no release signing configured. app-release-unsigned.apk will be " +
                "produced and cannot be installed. Provide android/keystore.properties or " +
                "ANDROID_KEYSTORE_FILE / ANDROID_KEYSTORE_PASSWORD / ANDROID_KEY_ALIAS / " +
                "ANDROID_KEY_PASSWORD.",
        )
    }
}

