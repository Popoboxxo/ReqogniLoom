package dev.reqogniloom.android.feature.car

import android.car.Car
import android.car.drivingstate.CarUxRestrictionsManager
import android.content.Context
import android.content.pm.PackageManager

/**
 * Real distraction signal on AAOS.
 *
 * `android.car` is an **optional** SDK library (`platforms/android-35/optional/
 * android.car.jar`, enabled with `useLibrary("android.car")`). It is present on
 * AAOS and absent on phones, so every access is feature-gated and defensive;
 * without it the provider reports "restricted" (safe default).
 *
 * The Car App Library itself exposes no restriction API in 1.7.0 — this is the
 * AAOS platform API the templates host uses.
 */
class AaosCarRestrictionProvider(context: Context) : CarRestrictionProvider {

    private val appContext = context.applicationContext

    @Volatile
    private var restricted: Boolean = true

    private val manager: CarUxRestrictionsManager? = runCatching {
        if (!appContext.packageManager.hasSystemFeature(PackageManager.FEATURE_AUTOMOTIVE)) {
            return@runCatching null
        }
        val car = Car.createCar(appContext)
        car?.getCarManager(Car.CAR_UX_RESTRICTION_SERVICE) as? CarUxRestrictionsManager
    }.getOrNull()

    init {
        runCatching {
            manager?.registerListener { restrictions ->
                restricted = runCatching {
                    restrictions.isRequiresDistractionOptimization
                }.getOrDefault(true)
            }
        }
    }

    override fun requiresDistractionOptimization(): Boolean = restricted
}
