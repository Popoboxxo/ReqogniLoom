package dev.reqogniloom.android.feature.car

import android.content.Intent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class CarAssistantFallbackTest {

    @Test
    fun `the assistant transcript is extracted and trimmed`() {
        val intent = Intent(CarAssistantFallback.ACTION_CAPTURE)
            .putExtra(Intent.EXTRA_TEXT, "  Das System muss 30 Minuten halten.  ")

        assertEquals(
            "Das System muss 30 Minuten halten.",
            CarAssistantFallback.extractText(intent),
        )
    }

    @Test
    fun `a missing or blank transcript is null`() {
        assertNull(CarAssistantFallback.extractText(null))
        assertNull(CarAssistantFallback.extractText(Intent().putExtra(Intent.EXTRA_TEXT, "   ")))
    }

    @Test
    fun `the assistant path uses the same capture contract with the auto client`() = runTest {
        var seen: CarCaptureRequest? = null
        val gateway = object : CarCaptureGateway {
            override suspend fun capture(request: CarCaptureRequest): CarCaptureResult {
                seen = request
                return CarCaptureResult.Saved(1, "ok")
            }

            override suspend fun pending(): Int = 0
        }

        val result = CarAssistantFallback.capture("Notiz", gateway)

        assertTrue(result is CarCaptureResult.Saved)
        assertEquals("Notiz", seen?.text)
        assertEquals("android_auto", seen?.client)
        assertEquals("assistant", seen?.source)
    }

    @Test
    fun `blank text is rejected before any gateway call`() = runTest {
        var calls = 0
        val gateway = object : CarCaptureGateway {
            override suspend fun capture(request: CarCaptureRequest): CarCaptureResult {
                calls += 1
                return CarCaptureResult.Saved(1, "ok")
            }

            override suspend fun pending(): Int = 0
        }

        val result = CarAssistantFallback.capture("   ", gateway)

        assertTrue(result is CarCaptureResult.Rejected)
        assertEquals(0, calls)
    }
}
