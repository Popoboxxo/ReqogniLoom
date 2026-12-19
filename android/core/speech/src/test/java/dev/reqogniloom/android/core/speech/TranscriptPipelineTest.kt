package dev.reqogniloom.android.core.speech

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * H-18: a throwing [SpeechTranscriber] must not leave the state machine stuck in
 * [SpeechState.Transcribing] forever.
 */
class TranscriptPipelineTest {

    private val audio = InMemoryAudioBuffer()
    private val machine = SpeechStateMachine(audio)

    private class ThrowingTranscriber(private val error: Throwable) : SpeechTranscriber {
        override suspend fun transcribe(): TranscriptResult = throw error
    }

    @Test
    fun `a throwing recognizer becomes a failure instead of staying transcribing`() = runTest {
        val pipeline = TranscriptPipeline(ThrowingTranscriber(IllegalStateException("mic died")), machine)

        val result = pipeline.capture()

        assertTrue(result is TranscriptResult.Failure)
        assertEquals(SpeechFailure.UNKNOWN, (result as TranscriptResult.Failure).failure)
        assertEquals("mic died", result.message)
        assertTrue(machine.state is SpeechState.Failed)
        // The machine is usable again: not stuck in Transcribing.
        assertTrue(machine.start())
    }

    @Test
    fun `a cancellation resets the machine and is rethrown`() = runTest {
        val pipeline = TranscriptPipeline(ThrowingTranscriber(CancellationException("scope gone")), machine)

        val outcome = runCatching { pipeline.capture() }

        assertTrue(outcome.exceptionOrNull() is CancellationException)
        assertEquals(SpeechState.Idle, machine.state)
    }
}
