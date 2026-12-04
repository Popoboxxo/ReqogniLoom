package dev.reqogniloom.android.core.queue

import kotlin.math.min
import kotlin.random.Random

/**
 * Exponential backoff with capped delay and symmetric jitter (plan P2.5:
 * "exponentielles Backoff").
 *
 * Attempt is 1-based: attempt 1 waits `base`, attempt 2 `base * factor`, …
 */
class BackoffPolicy(
    private val baseMillis: Long = 5_000,
    private val maxMillis: Long = 15 * 60_000,
    private val factor: Double = 2.0,
    private val jitterRatio: Double = 0.2,
    private val random: () -> Double = { Random.nextDouble() },
) {

    fun delayMillis(attempt: Int): Long {
        val safeAttempt = attempt.coerceAtLeast(1)
        val exponential = baseMillis * Math.pow(factor, (safeAttempt - 1).toDouble())
        val capped = min(exponential.toLong().coerceAtLeast(baseMillis), maxMillis)
        if (jitterRatio <= 0.0) return capped
        val jitter = 1.0 - jitterRatio + (2 * jitterRatio * random())
        return (capped * jitter).toLong().coerceIn(0, maxMillis)
    }
}
