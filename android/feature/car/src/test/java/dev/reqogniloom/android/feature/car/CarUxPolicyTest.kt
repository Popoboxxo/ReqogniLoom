package dev.reqogniloom.android.feature.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CarUxPolicyTest {

    @Test
    fun `restricted keeps TTS, one primary tap and Later`() {
        val plan = CarUxPolicy.plan(requiresDistractionOptimization = true)

        assertEquals(CarMode.RESTRICTED, plan.mode)
        assertEquals(
            setOf(CarInteraction.TTS, CarInteraction.PRIMARY_TAP, CarInteraction.LATER),
            plan.allowed,
        )
        assertFalse(plan.showRows)
        assertTrue(plan.speakOnly)
    }

    @Test
    fun `unrestricted additionally allows rows`() {
        val plan = CarUxPolicy.plan(requiresDistractionOptimization = false)

        assertEquals(CarMode.FULL, plan.mode)
        assertTrue(plan.showRows)
        assertTrue(CarInteraction.ROWS in plan.allowed)
    }

    @Test
    fun `the restricted set never contains more than one tap`() {
        val plan = CarUxPolicy.plan(requiresDistractionOptimization = true)
        val taps = plan.allowed.filter { it == CarInteraction.PRIMARY_TAP }

        assertEquals(1, taps.size)
        assertTrue(CarInteraction.LATER in plan.allowed)
    }
}
