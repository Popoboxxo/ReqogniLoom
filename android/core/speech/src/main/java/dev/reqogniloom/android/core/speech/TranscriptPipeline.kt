package dev.reqogniloom.android.core.speech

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

        val result = transcriber.transcribe()
        when (result) {
            is TranscriptResult.Success -> machine.onSuccess(result.text)
            is TranscriptResult.Failure -> machine.onFailure(result.failure, result.message)
        }
        return result
    }
}
