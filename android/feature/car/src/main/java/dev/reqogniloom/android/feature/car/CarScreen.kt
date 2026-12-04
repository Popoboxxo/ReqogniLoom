package dev.reqogniloom.android.feature.car

import androidx.car.app.CarContext
import androidx.car.app.Screen
import androidx.car.app.model.Action
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/**
 * Shared base for the car screens: one coroutine scope, TTS, and the observed
 * distraction level. Every screen renders "one primary tap + Später" in the
 * restricted mode and rows only when the host allows them.
 */
abstract class CarScreen(carContext: CarContext) : Screen(carContext) {

    protected val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val tts = CarTts(carContext)

    protected fun announce(text: String) {
        tts.announce(text)
    }

    /**
     * Applied on every render. The host also enforces its own template limits;
     * see [CarRestrictionProvider] for why this is not a live listener.
     */
    protected val plan: CarUxPlan
        get() = CarUxPolicy.plan(
            CarDependencies.restrictions.requiresDistractionOptimization(),
        )

    protected fun action(title: String, onClick: () -> Unit): Action =
        Action.Builder()
            .setTitle(title)
            .setOnClickListener(onClick)
            .build()

    protected fun laterAction(): Action = action(CarText.LATER) { screenManager.pop() }
}
