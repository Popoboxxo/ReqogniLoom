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
// `-PappVersion=…` / `-PversionCode=…`; CI passes the repo VERSION file and the
// workflow run number. The defaults keep a plain local build working.
// ---------------------------------------------------------------------------
val appVersionName =
    (findProperty("appVersion") as String?)?.takeIf { it.isNotBlank() } ?: "0.1.0"
val appVersionCode =
    (findProperty("versionCode") as String?)?.toIntOrNull() ?: 1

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
        resources.excludes += setOf("/META-INF/{AL2.0,LGPL2.1}")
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

