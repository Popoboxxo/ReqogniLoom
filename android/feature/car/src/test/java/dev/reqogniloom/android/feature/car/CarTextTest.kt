package dev.reqogniloom.android.feature.car

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CarTextTest {

    @Test
    fun `a single saved suggestion is phrased in the singular`() {
        assertEquals(
            "1 Vorschlag notiert. Prüfen am Schreibtisch.",
            CarText.result(CarCaptureResult.Saved(1, "ok")),
        )
    }

    @Test
    fun `queued capture says exactly once and shows the count`() {
        val text = CarText.result(CarCaptureResult.Queued(3))

        assertTrue(text.contains("3"))
        assertTrue(text.contains("genau einmal"))
    }

    @Test
    fun `a rejection never claims success`() {
        val text = CarText.result(CarCaptureResult.Rejected("Capture disabled"))

        assertTrue(text.startsWith("Nicht übertragen"))
        assertTrue(text.contains("Capture disabled"))
    }

    @Test
    fun `offline interview answers point to the last question and the buffer`() {
        val text = CarText.interviewPrompt(
            CarInterviewSnapshot(question = null, buffered = 3, limit = 5),
        )

        assertTrue(text.contains("3/5"))
        assertTrue(text.contains("online"))
        assertFalse(text.contains("Frage 4"))
    }

    @Test
    fun `a buffered turn keeps the next question offline`() {
        val text = CarText.turnResult(CarTurnResult.Buffered(buffered = 2, limit = 5))

        assertTrue(text.contains("2/5"))
        assertTrue(text.contains("erst online"))
    }

    @Test
    fun `a missing session is explained instead of inventing a question`() {
        val text = CarText.interviewPrompt(null)

        assertTrue(text.contains("Keine Interview-Session"))
    }
}
