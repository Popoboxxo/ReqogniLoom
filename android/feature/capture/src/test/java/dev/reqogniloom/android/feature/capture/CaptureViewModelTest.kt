package dev.reqogniloom.android.feature.capture

import dev.reqogniloom.android.core.speech.SpeechTranscriber
import dev.reqogniloom.android.core.speech.TranscriptResult
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * H-208: an unexpected throw from the repository must end SUBMITTING in a
 * FAILED state that keeps the text, never leave the UI hanging (and never crash
 * the app through an uncaught coroutine exception).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class CaptureViewModelTest {

    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() = Dispatchers.setMain(dispatcher)

    @After
    fun tearDown() = Dispatchers.resetMain()

    private class FakeGateway : CaptureGateway {
        var submitFailure: Throwable? = null
        var offlineFailure: Throwable? = null

        override suspend fun submit(text: String, source: String, client: String): CaptureOutcome {
            submitFailure?.let { throw it }
            return CaptureOutcome.Created(1, requestId = "req-1")
        }

        override suspend fun submitOffline(text: String, source: String, client: String): CaptureOutcome {
            offlineFailure?.let { throw it }
            return CaptureOutcome.Queued(pending = 1, reason = QueueReason.MANUAL)
        }

        override suspend fun pendingCount(): Int = 0

        override suspend fun conflicts(): List<ConflictUi> = emptyList()

        override suspend fun resend(id: String): Boolean = true

        override suspend fun discard(id: String) = Unit

        override suspend fun drainNow() = Unit

        override fun captureKeyReady(): Boolean = true
    }

    private class FakeTranscriber : SpeechTranscriber {
        override suspend fun transcribe(): TranscriptResult = TranscriptResult.Success("gesprochen")
    }

    private fun viewModel(gateway: FakeGateway) = CaptureViewModel(gateway, FakeTranscriber())

    @Test
    fun `a throwing submit ends FAILED and keeps the text instead of staying SUBMITTING`() = runTest {
        val gateway = FakeGateway().apply { submitFailure = IllegalStateException("database closed") }
        val model = viewModel(gateway)
        model.onTextChanged("Notiz an den Server")

        model.submit()
        advanceUntilIdle()

        val state = model.state.value
        assertEquals(CapturePhase.FAILED, state.phase)
        assertEquals("Notiz an den Server", state.text)
        assertEquals(CaptureNotices.unexpectedFailure(), state.notice)
    }

    @Test
    fun `a throwing save-for-later ends FAILED and keeps the text`() = runTest {
        val gateway = FakeGateway().apply { offlineFailure = IllegalStateException("queue corrupt") }
        val model = viewModel(gateway)
        model.onTextChanged("Offline-Notiz")

        model.saveForLater()
        advanceUntilIdle()

        val state = model.state.value
        assertEquals(CapturePhase.FAILED, state.phase)
        assertEquals("Offline-Notiz", state.text)
        assertTrue(state.notice!!.contains("Text bleibt erhalten"))
    }

    @Test
    fun `a successful submit still reaches DONE and clears the text`() = runTest {
        val model = viewModel(FakeGateway())
        model.onTextChanged("Notiz")

        model.submit()
        advanceUntilIdle()

        val state = model.state.value
        assertEquals(CapturePhase.DONE, state.phase)
        assertEquals("", state.text)
        assertEquals(1, state.createdCount)
    }
}
