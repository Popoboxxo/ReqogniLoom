package dev.reqogniloom.android.feature.car

import android.content.Context
import android.content.pm.PackageManager

/**
 * Creates the AAOS restriction provider **without** linking `android.car` into the
 * phone path.
 *
 * `android.car` is an optional library that only exists on AAOS. Referencing
 * [AaosCarRestrictionProvider] from this class must not load it on a phone, so the
 * provider is instantiated reflectively behind the automotive feature check; if
 * anything fails the safe default (`AlwaysRestricted`) applies.
 */
object CarRestrictionsFactory {

    fun create(context: Context): CarRestrictionProvider {
        val automotive = runCatching {
            context.packageManager.hasSystemFeature(PackageManager.FEATURE_AUTOMOTIVE)
        }.getOrDefault(false)
        if (!automotive) return AlwaysRestricted

        return runCatching {
            val type = Class.forName(
                "dev.reqogniloom.android.feature.car.AaosCarRestrictionProvider",
            )
            type.getConstructor(Context::class.java)
                .newInstance(context) as CarRestrictionProvider
        }.getOrDefault(AlwaysRestricted)
    }
}
