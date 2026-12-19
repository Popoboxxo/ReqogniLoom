package dev.reqogniloom.android.feature.capture

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.speech.InMemoryAudioBuffer
import dev.reqogniloom.android.core.speech.SpeechStateMachine
import dev.reqogniloom.android.core.speech.SpeechTranscriber
import dev.reqogniloom.android.core.speech.TranscriptPipeline
import dev.reqogniloom.android.core.speech.TranscriptResult
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

enum class CapturePhase { IDLE, RECORDING, SUBMITTING, DONE, QUEUED, FAILED }

data class CaptureUiState(
    val phase: CapturePhase = CapturePhase.IDLE,
    val text: String = "",
    val notice: String? = null,
    val failure: ApiFailure? = null,
    val createdCount: Int = 0,
    val pending: Int = 0,
    val conflicts: List<ConflictUi> = emptyList(),
    val captureKeyReady: Boolean = false,
    /** The server rejected the capture key: offer re-enrolment (ANDROID-03). */
    val captureKeyRejected: Boolean = false,
)

/**
 * Capture screen state (AC-2…AC-5).
 *
 * The text is only cleared after a successful `created` or a successful queue
 * insert. Every rejected/skipped answer keeps it, so "kein stiller Verlust"
 * holds even when the server refuses the message.
 */
class CaptureViewModel(
    private val repository: CaptureGateway,
    private val transcriber: SpeechTranscriber,
) : ViewModel() {

    private val pipeline = TranscriptPipeline(transcriber, SpeechStateMachine(InMemoryAudioBuffer()))

    private val _state = MutableStateFlow(CaptureUiState())
    val state: StateFlow<CaptureUiState> = _state.asStateFlow()

    init {
        refresh()
    }

    fun onTextChanged(text: String) {
        _state.update { it.copy(text = text, failure = null, notice = null) }
    }

    fun onMicrophoneDenied() {
        _state.update { it.copy(notice = "Mikrofon-Berechtigung fehlt. Bitte in den App-Rechten erlauben.") }
    }

    fun transcribe() {
        viewModelScope.launch {
            _state.update { it.copy(phase = CapturePhase.RECORDING, notice = null) }
            when (val result = pipeline.capture()) {
                is TranscriptResult.Success ->
                    _state.update { it.copy(phase = CapturePhase.IDLE, text = result.text) }

                is TranscriptResult.Failure ->
                    _state.update {
                        it.copy(phase = CapturePhase.IDLE, notice = result.message)
                    }
            }
        }
    }

    fun submit() {
        val text = _state.value.text
        if (text.isBlank()) return
        viewModelScope.launch {
            _state.update {
                it.copy(
                    phase = CapturePhase.SUBMITTING,
                    failure = null,
                    notice = null,
                    captureKeyRejected = false,
                )
            }
            val outcome = guarded { repository.submit(text) } ?: return@launch
            applyOutcome(outcome, text = text)
            refresh()
        }
    }

    fun saveForLater() {
        val text = _state.value.text
        if (text.isBlank()) return
        viewModelScope.launch {
            _state.update { it.copy(phase = CapturePhase.SUBMITTING, notice = null) }
            val outcome = guarded { repository.submitOffline(text) } ?: return@launch
            applyOutcome(outcome, text = text)
            refresh()
        }
    }

    fun resend(id: String) {
        viewModelScope.launch {
            repository.resend(id)
            refresh()
        }
    }

    fun discard(id: String) {
        viewModelScope.launch {
            repository.discard(id)
            refresh()
        }
    }

    fun drainNow() {
        viewModelScope.launch {
            repository.drainNow()
            refresh()
        }
    }

    fun refresh() {
        viewModelScope.launch {
            _state.update {
                it.copy(
                    pending = repository.pendingCount(),
                    conflicts = repository.conflicts(),
                    captureKeyReady = repository.captureKeyReady(),
                )
            }
        }
    }

    /**
     * H-208: an unexpected throw must never leave the UI in SUBMITTING. Returns
     * `null` when the step failed; the state then already carries the notice
     * and the untouched text.
     */
    private suspend fun guarded(step: suspend () -> CaptureOutcome): CaptureOutcome? =
        try {
            step()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            _state.update {
                it.copy(phase = CapturePhase.FAILED, notice = CaptureNotices.unexpectedFailure())
            }
            null
        }

    private fun applyOutcome(outcome: CaptureOutcome, text: String) {
        when (outcome) {
            is CaptureOutcome.Created -> _state.update {
                it.copy(
                    phase = CapturePhase.DONE,
                    text = "",
                    createdCount = outcome.count,
                    notice = CaptureNotices.created(outcome.count),
                )
            }

            is CaptureOutcome.Skipped -> _state.update {
                // Text stays: the user can paste it into the web inbox manually.
                it.copy(
                    phase = CapturePhase.FAILED,
                    notice = CaptureNotices.skipped(outcome.reason),
                )
            }

            is CaptureOutcome.Queued -> _state.update {
                it.copy(
                    phase = CapturePhase.QUEUED,
                    text = "",
                    pending = outcome.pending,
                    notice = CaptureNotices.queued(outcome.pending, outcome.reason),
                )
            }

            is CaptureOutcome.Rejected -> _state.update {
                it.copy(
                    phase = CapturePhase.FAILED,
                    failure = outcome.failure,
                    notice = CaptureNotices.rejected(outcome.failure),
                    text = text,
                )
            }

            is CaptureOutcome.CaptureKeyRejected -> _state.update {
                // Text stays: the note is still there while the key is renewed.
                it.copy(
                    phase = CapturePhase.FAILED,
                    failure = outcome.failure,
                    notice = CaptureNotices.captureKeyRejected(),
                    text = text,
                    captureKeyReady = false,
                    captureKeyRejected = true,
                )
            }
        }
    }
}
