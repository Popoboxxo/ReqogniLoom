package dev.reqogniloom.android.feature.car

/** What a driver is allowed to do at the current distraction level (AC-9). */
enum class CarInteraction { TTS, PRIMARY_TAP, LATER, ROWS }

enum class CarMode { FULL, RESTRICTED }

data class CarUxPlan(
    val mode: CarMode,
    val allowed: Set<CarInteraction>,
) {
    val showRows: Boolean get() = CarInteraction.ROWS in allowed
    val speakOnly: Boolean get() = mode == CarMode.RESTRICTED
}

/**
 * Pure rule set: one primary tap plus "Später" is always allowed, rows (more than
 * one choice) only when the host does not require distraction optimisation.
 * Keeping it pure is what makes AC-9 testable on the JVM.
 */
object CarUxPolicy {

    fun plan(requiresDistractionOptimization: Boolean): CarUxPlan =
        if (requiresDistractionOptimization) {
            CarUxPlan(
                mode = CarMode.RESTRICTED,
                allowed = setOf(
                    CarInteraction.TTS,
                    CarInteraction.PRIMARY_TAP,
                    CarInteraction.LATER,
                ),
            )
        } else {
            CarUxPlan(
                mode = CarMode.FULL,
                allowed = setOf(
                    CarInteraction.TTS,
                    CarInteraction.PRIMARY_TAP,
                    CarInteraction.LATER,
                    CarInteraction.ROWS,
                ),
            )
        }
}
