package dev.reqogniloom.android.core.speech

/** Why transcription failed — drives the user-facing hint and the queue decision. */
enum class SpeechFailure {
    /** No on-device model on this device (API < 31 or model not installed). */
    NO_ON_DEVICE_MODEL,
    PERMISSION_DENIED,
    NO_SPEECH,
    BUSY,
    CANCELLED,
    UNKNOWN,
}

sealed interface SpeechState {
    data object Idle : SpeechState
    data object Recording : SpeechState
    data object Transcribing : SpeechState
    data class Done(val text: String) : SpeechState
    data class Failed(val failure: SpeechFailure, val message: String) : SpeechState
}

/** Local audio retention (spec §5.2). Never leaves the device. */
interface AudioBuffer {
    fun append(bytes: ByteArray)
    fun bytes(): ByteArray
    fun isEmpty(): Boolean

    /** Called the moment transcription succeeded (AC-10). */
    fun delete()
}

/** In-memory buffer for tests and for the "no audio" capture path. */
class InMemoryAudioBuffer : AudioBuffer {
    private val chunks = mutableListOf<Byte>()

    override fun append(bytes: ByteArray) {
        bytes.forEach { chunks.add(it) }
    }

    override fun bytes(): ByteArray = chunks.toByteArray()

    override fun isEmpty(): Boolean = chunks.isEmpty()

    override fun delete() {
        chunks.clear()
    }
}

sealed interface TranscriptResult {
    data class Success(val text: String) : TranscriptResult
    data class Failure(val failure: SpeechFailure, val message: String) : TranscriptResult
}

/**
 * On-device speech recognition behind an interface, so the pipeline is testable
 * with a fake (plan P2.3). There is deliberately **no** server-STT
 * implementation of this interface anywhere in the module.
 */
interface SpeechTranscriber {
    suspend fun transcribe(): TranscriptResult
}
