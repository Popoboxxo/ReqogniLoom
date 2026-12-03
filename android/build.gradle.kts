// Root build file — every module applies its own plugins from
// `gradle/libs.versions.toml`. Nothing is applied here on purpose: an
// `apply false` plugin block here would only repeat the catalogue.
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.android.library) apply false
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.serialization) apply false
    alias(libs.plugins.kotlin.compose) apply false
    alias(libs.plugins.ksp) apply false
}
