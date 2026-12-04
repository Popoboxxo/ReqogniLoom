package dev.reqogniloom.android.feature.capture

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Regression for the E2E finding 2026-12-04: a capture with a missing capture key
 * was announced as "Offline gespeichert", although the device was online. The
 * reason must change the wording.
 */
class CaptureNoticesTest {

    @Test
    fun `a missing capture key never claims the device is offline`() {
        val text = CaptureNotices.queued(2, QueueReason.CAPTURE_KEY_MISSING)

        assertFalse(text.contains("Offline"))
        assertTrue(text.contains("Capture-Schlüssel fehlt"))
        assertTrue(text.contains("Einstellungen"))
        assertTrue(text.contains("2 in der Warteschlange"))
    }

    @Test
    fun `a transport failure is the only case that says offline`() {
        val text = CaptureNotices.queued(1, QueueReason.OFFLINE)

        assertTrue(text.startsWith("Offline gespeichert"))
        assertTrue(text.contains("genau einmal"))
    }

    @Test
    fun `an explicit save-for-later is neither offline nor an error`() {
        val text = CaptureNotices.queued(1, QueueReason.MANUAL)

        assertTrue(text.startsWith("Für später gespeichert"))
        assertFalse(text.contains("Offline"))
    }

    @Test
    fun `a skipped result keeps the text and names the reason`() {
        val text = CaptureNotices.skipped("gefiltert")

        assertTrue(text.contains("gefiltert"))
        assertTrue(text.contains("Text bleibt erhalten"))
    }
}
