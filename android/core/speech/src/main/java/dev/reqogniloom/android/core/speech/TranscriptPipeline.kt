package dev.reqogniloom.android.core.speech

import kotlinx.coroutines.CancellationException

/**
 * Deterministic stand-in for [SpeechTranscriber] in tests and in previews.
 * It never touches a microphone and never performs I/O.
 */
class FakeSpeechTranscriber(
    private var result: TranscriptResult = TranscriptResult.Success("Testtranskript"),
) : SpeechTranscriber {

    var calls: Int = 0
        private set

    fun answerWith(next: TranscriptResult) {
        result = next
    }

    override suspend fun transcribe(): TranscriptResult {
        calls += 1
        return result
    }
}

/** Binds the state machine and the recognizer into the one call the UI makes. */
class TranscriptPipeline(
    private val transcriber: SpeechTranscriber,
    private val machine: SpeechStateMachine,
) {

    suspend fun capture(): TranscriptResult {
        if (!machine.start()) {
            return TranscriptResult.Failure(
                SpeechFailure.BUSY,
                "Es läuft bereits eine Aufnahme.",
            )
        }
        machine.onTranscribing()

        // H-18: a throwing recognizer must not leave the state machine stuck in
        // Transcribing. Cancellation is rethrown (structured concurrency), every
        // other throwable becomes a regular failure that keeps the audio.
        val result = try {
            transcriber.transcribe()
        } catch (cancelled: CancellationException) {
            machine.reset()
            throw cancelled
        } catch (error: Throwable) {
            TranscriptResult.Failure(
                SpeechFailure.UNKNOWN,
                error.message ?: "Spracherkennung fehlgeschlagen.",
            )
        }
        when (result) {
            is TranscriptResult.Success -> machine.onSuccess(result.text)
            is TranscriptResult.Failure -> machine.onFailure(result.failure, result.message)
        }
        return result
    }
}
