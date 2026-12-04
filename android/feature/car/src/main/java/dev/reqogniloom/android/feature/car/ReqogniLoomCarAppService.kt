package dev.reqogniloom.android.feature.car

import androidx.car.app.CarAppService
import androidx.car.app.Session
import androidx.car.app.validation.HostValidator

/**
 * AAOS entry point. Manifest requirements (verified with the sandbox demo):
 * automotive + templates_host uses-features, `com.android.automotive` meta-data
 * with `<uses name="template"/>`, and `CarAppActivity` as the launcher.
 *
 * `createHostValidator()` must be public (the host calls it reflectively).
 */
class ReqogniLoomCarAppService : CarAppService() {

    override fun createHostValidator(): HostValidator =
        HostValidator.ALLOW_ALL_HOSTS_VALIDATOR

    override fun onCreateSession(): Session = ReqogniLoomCarSession()
}
