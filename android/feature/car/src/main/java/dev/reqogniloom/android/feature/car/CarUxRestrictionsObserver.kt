package dev.reqogniloom.android.feature.car

/**
 * App-side distraction gate (AC-9).
 *
 * **Why this is a provider and not a listener:** the Car App Library artifact
 * (`androidx.car.app:app:1.7.0`, verified by inspecting the AAR) exposes **no**
 * `CarUxRestrictionsManager`/`CarUxRestrictions` API, and the AAOS platform
 * `android.car` library is not on this build's classpath. The host still enforces
 * its own template limits. The app therefore applies a conservative policy and
 * keeps the signal injectable: the default is "restricted" (TTS + one tap +
 * "Später"); a future platform adapter can install a real provider without
 * touching the screens.
 */
fun interface CarRestrictionProvider {
    fun requiresDistractionOptimization(): Boolean
}

/** Safe default for a moving car when the host signal is unavailable. */
object AlwaysRestricted : CarRestrictionProvider {
    override fun requiresDistractionOptimization(): Boolean = true
}
