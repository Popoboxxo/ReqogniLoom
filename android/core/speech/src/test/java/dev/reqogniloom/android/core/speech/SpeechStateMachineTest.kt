package dev.reqogniloom.android.core.speech

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SpeechStateMachineTest {

    private val audio = InMemoryAudioBuffer()
    private val states = mutableListOf<SpeechState>()
    private val machine = SpeechStateMachine(audio) { states.add(it) }

    @Test
    fun `success deletes the audio and yields the trimmed text`() {
        machine.start()
        machine.onAudioChunk(byteArrayOf(1, 2, 3))
        machine.onTranscribing()

        val state = machine.onSuccess("  Sitzung nach 30 Minuten beenden  ")

        assertEquals(SpeechState.Done("Sitzung nach 30 Minuten beenden"), state)
        assertTrue(audio.isEmpty())
        assertFalse(machine.hasAudio())
    }

    @Test
    fun `a failure keeps the audio so the note is not lost`() {
        machine.start()
        machine.onAudioChunk(byteArrayOf(1, 2, 3))

        machine.onFailure(SpeechFailure.NO_ON_DEVICE_MODEL, "kein Modell")

        assertTrue(machine.hasAudio())
        assertTrue(audio.bytes().isNotEmpty())
    }

    @Test
    fun `a blank transcript is a failure and keeps the audio`() {
        machine.start()
        machine.onAudioChunk(byteArrayOf(9))

        val state = machine.onSuccess("   ")

        assertTrue(state is SpeechState.Failed)
        assertEquals(SpeechFailure.NO_SPEECH, (state as SpeechState.Failed).failure)
        assertTrue(machine.hasAudio())
    }

    @Test
    fun `a user cancel drops the audio`() {
        machine.start()
        machine.onAudioChunk(byteArrayOf(7))

        machine.onFailure(SpeechFailure.CANCELLED, "abgebrochen")

        assertFalse(machine.hasAudio())
    }

    @Test
    fun `start is refused while already recording`() {
        assertTrue(machine.start())
        assertFalse(machine.start())
    }

    @Test
    fun `the pipeline feeds the machine and reports the result`() = runTest {
        val transcriber = FakeSpeechTranscriber(TranscriptResult.Success("Freitext"))
        val pipeline = TranscriptPipeline(transcriber, machine)

        val result = pipeline.capture()

        assertTrue(result is TranscriptResult.Success)
        assertEquals(1, transcriber.calls)
        assertEquals(SpeechState.Done("Freitext"), machine.state)
    }

    @Test
    fun `the pipeline turns a recognizer failure into the failed state`() = runTest {
        val transcriber = FakeSpeechTranscriber(
            TranscriptResult.Failure(SpeechFailure.NO_ON_DEVICE_MODEL, "kein Modell"),
        )
        val pipeline = TranscriptPipeline(transcriber, machine)

        val result = pipeline.capture()

        assertTrue(result is TranscriptResult.Failure)
        assertTrue(machine.state is SpeechState.Failed)
    }

    @Test
    fun `the state sequence is observable for the UI`() {
        machine.start()
        machine.onTranscribing()
        machine.onSuccess("Text")

        assertEquals(
            listOf(SpeechState.Recording, SpeechState.Transcribing, SpeechState.Done("Text")),
            states,
        )
    }
}
