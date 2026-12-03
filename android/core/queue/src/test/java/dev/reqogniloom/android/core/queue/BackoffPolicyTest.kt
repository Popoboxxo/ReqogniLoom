package dev.reqogniloom.android.core.queue

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class BackoffPolicyTest {

    private val policy = BackoffPolicy(
        baseMillis = 1_000,
        maxMillis = 60_000,
        factor = 2.0,
        jitterRatio = 0.0,
    )

    @Test
    fun `delay grows exponentially`() {
        assertEquals(1_000, policy.delayMillis(1))
        assertEquals(2_000, policy.delayMillis(2))
        assertEquals(4_000, policy.delayMillis(3))
    }

    @Test
    fun `delay is capped`() {
        assertEquals(60_000, policy.delayMillis(20))
    }

    @Test
    fun `attempt zero or negative behaves like the first attempt`() {
        assertEquals(1_000, policy.delayMillis(0))
        assertEquals(1_000, policy.delayMillis(-3))
    }

    @Test
    fun `jitter stays inside the configured band`() {
        val jittered = BackoffPolicy(
            baseMillis = 1_000,
            maxMillis = 60_000,
            jitterRatio = 0.2,
            random = { 0.0 },
        )
        val upper = BackoffPolicy(
            baseMillis = 1_000,
            maxMillis = 60_000,
            jitterRatio = 0.2,
            random = { 1.0 },
        )

        assertEquals(800, jittered.delayMillis(1))
        assertEquals(1_200, upper.delayMillis(1))
        assertTrue(upper.delayMillis(20) <= 60_000)
    }
}
