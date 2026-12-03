package dev.reqogniloom.android.feature.interview

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.UserFacingText
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonElement

data class InterviewMessage(val fromUser: Boolean, val text: String)

data class InterviewUiState(
    val loading: Boolean = true,
    val sessionId: String? = null,
    val status: String = "",
    val question: String? = null,
    val messages: List<InterviewMessage> = emptyList(),
    val buffered: Int = 0,
    val bufferLimit: Int = 5,
    val notice: String? = null,
    val failure: ApiFailure? = null,
    val proposal: List<JsonElement>? = null,
    val proposalIncomplete: Boolean = false,
    val formalized: Boolean = false,
)

/**
 * Interview state (AC-6a/AC-6b). Offline answers are chat turns for the last
 * received question; the counter shows the 5-turn ceiling and the screen never
 * fabricates a question once the buffer is full.
 */
class InterviewViewModel(
    private val repository: InterviewRepository,
    private val workspaceId: String,
) : ViewModel() {

    private val _state = MutableStateFlow(InterviewUiState())
    val state: StateFlow<InterviewUiState> = _state.asStateFlow()

    fun resume() {
        viewModelScope.launch {
            _state.update { it.copy(loading = true, failure = null, notice = null) }
            when (val result = repository.resumeOrStart(workspaceId)) {
                is ApiResult.Success -> {
                    val snapshot = result.value
                    _state.update {
                        it.copy(
                            loading = false,
                            sessionId = snapshot.sessionId,
                            status = snapshot.status,
                            question = snapshot.lastQuestion,
                            messages = snapshot.lastQuestion
                                ?.let { q -> listOf(InterviewMessage(fromUser = false, text = q)) }
                                ?: emptyList(),
                            buffered = repository.pendingTurns(),
                        )
                    }
                }

                is ApiResult.Failure -> _state.update {
                    it.copy(
                        loading = false,
                        failure = result.error,
                        notice = UserFacingText.messageFor(result.error),
                    )
                }
            }
        }
    }

    fun send(text: String) {
        if (text.isBlank()) return
        viewModelScope.launch {
            _state.update {
                it.copy(
                    messages = it.messages + InterviewMessage(fromUser = true, text = text),
                    failure = null,
                    notice = null,
                )
            }
            when (val outcome = repository.send(text)) {
                is TurnOutcome.Online -> _state.update {
                    it.copy(
                        question = outcome.reply,
                        messages = it.messages + InterviewMessage(false, outcome.reply),
                        buffered = outcome.buffered,
                        status = "in_progress",
                    )
                }

                is TurnOutcome.Buffered -> _state.update {
                    it.copy(
                        buffered = outcome.buffered,
                        bufferLimit = outcome.limit,
                        notice = "Offline gepuffert (${outcome.buffered}/${outcome.limit}). " +
                            "Die nächste Frage kommt erst online.",
                    )
                }

                is TurnOutcome.BufferFull -> _state.update {
                    it.copy(
                        bufferLimit = outcome.limit,
                        notice = "Puffer voll (${outcome.limit}/${outcome.limit}). " +
                            "Weiter erst online — es werden keine Fragen erfunden.",
                    )
                }

                is TurnOutcome.ConflictStops -> _state.update {
                    it.copy(
                        failure = outcome.failure,
                        notice = "Konflikt: ${UserFacingText.messageFor(outcome.failure)} " +
                            "Die Session wartet auf deine Entscheidung.",
                    )
                }

                is TurnOutcome.Failed -> _state.update {
                    it.copy(
                        failure = outcome.failure,
                        notice = UserFacingText.messageFor(outcome.failure),
                    )
                }
            }
        }
    }

    fun loadProposal() {
        viewModelScope.launch {
            when (val result = repository.proposal()) {
                is ApiResult.Success -> _state.update {
                    it.copy(
                        proposal = result.value.proposal,
                        proposalIncomplete = result.value.missingFields.isNotEmpty(),
                        notice = if (result.value.proposal.isNullOrEmpty()) {
                            "Noch kein Vorschlag — erst ein paar Antworten sammeln."
                        } else {
                            null
                        },
                    )
                }

                is ApiResult.Failure -> _state.update {
                    it.copy(notice = UserFacingText.messageFor(result.error))
                }
            }
        }
    }

    /** Only reachable on the phone, online, after an explicit confirmation. */
    fun formalize() {
        val proposal = _state.value.proposal ?: return
        viewModelScope.launch {
            when (val result = repository.formalize(proposal)) {
                is ApiResult.Success -> _state.update {
                    it.copy(
                        formalized = true,
                        proposal = null,
                        notice = "Angelegt: ${result.value.created.size} Artefakt(e).",
                    )
                }

                is ApiResult.Failure -> _state.update {
                    it.copy(notice = UserFacingText.messageFor(result.error))
                }
            }
        }
    }

    fun drain() {
        viewModelScope.launch {
            repository.drainTurns()
            _state.update { it.copy(buffered = repository.pendingTurns()) }
        }
    }
}
