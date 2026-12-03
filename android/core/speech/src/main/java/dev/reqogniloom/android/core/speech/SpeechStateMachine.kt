package dev.reqogniloom.android.core.speech

/**
 * `idle → recording → transcribing → done | failed` (plan P2.3, step 2).
 *
 * The invariant that AC-10 depends on: [onSuccess] is the **only** transition
 * that deletes [audio]. A failure keeps the audio so the capture can be queued
 * and transcribed later; a user cancel drops it because the user discarded it.
 */
class SpeechStateMachine(
    private val audio: AudioBuffer,
    private val onState: (SpeechState) -> Unit = {},
) {

    var state: SpeechState = SpeechState.Idle
        private set

    fun start(): Boolean {
        if (state == SpeechState.Recording || state == SpeechState.Transcribing) return false
        audio.delete()
        transition(SpeechState.Recording)
        return true
    }

    fun onAudioChunk(bytes: ByteArray) {
        if (state != SpeechState.Recording) return
        audio.append(bytes)
    }

    fun onTranscribing() {
        if (state != SpeechState.Recording) return
        transition(SpeechState.Transcribing)
    }

    /**
     * Final transcript. Blank text is a failure ([SpeechFailure.NO_SPEECH]) and
     * keeps the audio; a real transcript deletes it immediately.
     */
    fun onSuccess(text: String): SpeechState {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) return onFailure(SpeechFailure.NO_SPEECH, "Keine Sprache erkannt.")

        audio.delete()
        transition(SpeechState.Done(trimmed))
        return state
    }

    fun onFailure(failure: SpeechFailure, message: String): SpeechState {
        if (failure == SpeechFailure.CANCELLED) {
            audio.delete()
        }
        transition(SpeechState.Failed(failure, message))
        return state
    }

    fun reset() {
        transition(SpeechState.Idle)
    }

    fun hasAudio(): Boolean = !audio.isEmpty()

    private fun transition(next: SpeechState) {
        state = next
        onState(next)
    }
}
