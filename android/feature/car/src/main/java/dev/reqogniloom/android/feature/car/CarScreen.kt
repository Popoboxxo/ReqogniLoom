package dev.reqogniloom.android.feature.car

import androidx.car.app.CarContext
import androidx.car.app.Screen
import androidx.car.app.model.Action
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

/**
 * Shared base for the car screens: one coroutine scope, TTS, and the observed
 * distraction level. Every screen renders "one primary tap + Später" in the
 * restricted mode and rows only when the host allows them.
 *
 * The scope is the screen's own [lifecycleScope] and the TTS engine is shut down
 * in `ON_DESTROY`: a popped capture screen used to keep both alive and kept
 * calling `invalidate()` on a dead screen (ANDROID-15).
 */
abstract class CarScreen(carContext: CarContext) : Screen(carContext) {

    protected val scope: CoroutineScope
        get() = lifecycleScope

    private val tts = CarTts(carContext)

    init {
        lifecycle.addObserver(
            object : DefaultLifecycleObserver {
                override fun onDestroy(owner: LifecycleOwner) {
                    tts.shutdown()
                }
            },
        )
    }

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

    /**
     * Launches [block] in the screen scope with one safety net: an exception in
     * a car coroutine used to escape uncaught, leaving the template stuck on
     * "busy" (the driver sees nothing happen) or crashing the app (H-116).
     * [onFailure] receives a short, driver-readable message and the template is
     * re-rendered. Cancellation (screen popped) is rethrown so the scope still
     * ends normally.
     */
    protected fun launchGuarded(
        onFailure: (String) -> Unit,
        block: suspend CoroutineScope.() -> Unit,
    ) {
        scope.launch {
            try {
                block()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                onFailure(CarText.unexpectedFailure())
                invalidate()
            }
        }
    }
}
