package dev.reqogniloom.android.feature.car

import android.content.pm.ApplicationInfo
import androidx.car.app.CarAppService
import androidx.car.app.Session
import androidx.car.app.validation.HostValidator

/**
 * AAOS entry point. Manifest requirements (verified with the sandbox demo):
 * automotive + templates_host uses-features, `com.android.automotive` meta-data
 * with `<uses name="template"/>`, and `CarAppActivity` as the launcher.
 *
 * `createHostValidator()` must be public (the host calls it reflectively).
 *
 * The service is `exported="true"`, so it must not accept **every** host: an
 * allowlist keeps a random app on the device from binding the templates session
 * (ANDROID-10). `ALLOW_ALL` stays for debuggable builds only, because that is
 * the only mode in which the AAOS emulator/DHU harness is used.
 */
class ReqogniLoomCarAppService : CarAppService() {

    override fun createHostValidator(): HostValidator {
        val context = applicationContext
        if (context == null) {
            // Only a hand-constructed service reaches this (unit test); the
            // framework always calls the method on an attached service.
            return HostValidator.ALLOW_ALL_HOSTS_VALIDATOR
        }
        val debuggable = (context.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE) != 0
        if (debuggable) return HostValidator.ALLOW_ALL_HOSTS_VALIDATOR

        return HostValidator.Builder(context)
            .addAllowedHosts(*ALLOWED_HOST_PACKAGES.toTypedArray())
            .build()
    }

    override fun onCreateSession(): Session = ReqogniLoomCarSession()

    private companion object {
        /**
         * Template hosts we ship for. Verify per distribution channel: an
         * unknown host is refused (fail closed) instead of being allowed.
         */
        val ALLOWED_HOST_PACKAGES = listOf(
            // Android Auto / DHU (see docs/android-testumgebung.md §7).
            "com.google.android.projection.gearhead",
            // AAOS templates host on the automotive image.
            "com.android.car.apps",
            // The library's own CarAppActivity, used on the AAOS AVD where no
            // separate template host is installed.
            "dev.reqogniloom.android",
        )
    }
}
