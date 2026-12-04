package dev.reqogniloom.android.feature.interview

import dev.reqogniloom.android.core.auth.AuthenticatedCaller
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.InterviewProposalResponse
import dev.reqogniloom.android.core.network.InterviewStateDto
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.queue.InterviewTurnPayload
import dev.reqogniloom.android.core.queue.QueueEngine
import dev.reqogniloom.android.core.queue.TurnEnqueueResult
import kotlinx.serialization.json.JsonElement

/** Where the session stands after a resume/start attempt (AC-6a). */
data class InterviewSnapshot(
    val sessionId: String,
    val status: String,
    val lastQuestion: String?,
    val state: InterviewStateDto?,
)

sealed interface TurnOutcome {
    data class Online(val reply: String, val buffered: Int) : TurnOutcome

    /** Offline: buffered as a chat turn for the last received question (AC-6b). */
    data class Buffered(val buffered: Int, val limit: Int) : TurnOutcome

    data class BufferFull(val limit: Int) : TurnOutcome

    /** A conflict stops the session queue and asks the user (spec §4.3). */
    data class ConflictStops(val failure: ApiFailure) : TurnOutcome

    data class Failed(val failure: ApiFailure) : TurnOutcome
}

/**
 * Multi-kind interview (plan P3.1/P3.2/P3.3).
 *
 * `answer` is deliberately never called: the multi session rejects field
 * answers with a `ValidationError`; every turn goes through `chat`.
 */
class InterviewRepository(
    private val api: ReqogniLoomApi,
    private val caller: AuthenticatedCaller,
    private val queue: QueueEngine,
    private val settings: SettingsStore,
    private val onQueueChanged: () -> Unit = {},
) {

    /**
     * Resumes the persisted session or starts a new one. A 404 on the persisted
     * id (deleted session) falls back to a fresh start instead of dead-ending.
     */
    suspend fun resumeOrStart(workspaceId: String): ApiResult<InterviewSnapshot> {
        val persisted = settings.interviewSessionId
        if (persisted != null) {
            when (val state = caller.call { api.interviewState(persisted) }) {
                is ApiResult.Success -> return ApiResult.Success(
                    InterviewSnapshot(
                        sessionId = persisted,
                        status = state.value.status,
                        lastQuestion = settings.interviewLastQuestion,
                        state = state.value,
                    ),
                )
                is ApiResult.Failure -> if (state.error.kind != FailureKind.NOT_FOUND) {
                    return state
                }
            }
            settings.interviewSessionId = null
            settings.interviewLastQuestion = null
        }
        return startNew(workspaceId)
    }

    private suspend fun startNew(workspaceId: String): ApiResult<InterviewSnapshot> {
        val started = caller.call { api.startInterview(workspaceId) }
        val session = when (started) {
            is ApiResult.Success -> started.value
            is ApiResult.Failure -> return started
        }
        settings.interviewSessionId = session.id
        settings.interviewLastQuestion = null

        // The start response carries the session, not the first question: ask the
        // server for its side of the conversation once.
        val firstTurn = caller.call { api.interviewChat(session.id, "") }
        return when (firstTurn) {
            is ApiResult.Success -> {
                settings.interviewLastQuestion = firstTurn.value.reply
                ApiResult.Success(
                    InterviewSnapshot(
                        sessionId = session.id,
                        status = firstTurn.value.state.status,
                        lastQuestion = firstTurn.value.reply,
                        state = firstTurn.value.state,
                    ),
                )
            }
            is ApiResult.Failure -> firstTurn
        }
    }

    suspend fun send(text: String): TurnOutcome {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) {
            return TurnOutcome.Failed(ApiFailure(FailureKind.VALIDATION, message = "empty"))
        }
        val sessionId = settings.interviewSessionId
            ?: return TurnOutcome.Failed(ApiFailure(FailureKind.NOT_CONFIGURED))
        val workspaceId = settings.workspaceId
            ?: return TurnOutcome.Failed(ApiFailure(FailureKind.NOT_CONFIGURED))

        val result = caller.call { api.interviewChat(sessionId, trimmed) }
        return when (result) {
            is ApiResult.Success -> {
                settings.interviewLastQuestion = result.value.reply
                TurnOutcome.Online(
                    reply = result.value.reply,
                    buffered = queue.openTurns(sessionId),
                )
            }

            is ApiResult.Failure -> when (result.error.kind) {
                FailureKind.NETWORK,
                FailureKind.TIMEOUT,
                FailureKind.SERVER,
                FailureKind.RATE_LIMITED,
                -> buffer(sessionId, workspaceId, trimmed)

                FailureKind.CONFLICT, FailureKind.VALIDATION ->
                    TurnOutcome.ConflictStops(result.error)

                else -> TurnOutcome.Failed(result.error)
            }
        }
    }

    private suspend fun buffer(sessionId: String, workspaceId: String, text: String): TurnOutcome {
        val turnIndex = queue.openTurns(sessionId)
        return when (
            val enqueued = queue.enqueueInterviewTurn(
                sessionId = sessionId,
                payload = InterviewTurnPayload(
                    text = text,
                    workspaceId = workspaceId,
                    turnIndex = turnIndex,
                ),
            )
        ) {
            is TurnEnqueueResult.Accepted -> {
                onQueueChanged()
                TurnOutcome.Buffered(
                    buffered = enqueued.bufferedTurns,
                    limit = QueueEngine.MAX_INTERVIEW_TURNS,
                )
            }
            is TurnEnqueueResult.BufferFull -> TurnOutcome.BufferFull(enqueued.limit)
        }
    }

    suspend fun proposal(): ApiResult<InterviewProposalResponse> {
        val sessionId = settings.interviewSessionId
            ?: return ApiResult.Failure(ApiFailure(FailureKind.NOT_CONFIGURED))
        return caller.call { api.interviewProposal(sessionId) }
    }

    /**
     * Formalize is desk-only (spec §4.3): it never runs from the offline queue
     * and never from the car surface.
     */
    suspend fun formalize(
        confirmedProposal: List<JsonElement>,
    ): ApiResult<dev.reqogniloom.android.core.network.FormalizeResponse> {
        val sessionId = settings.interviewSessionId
            ?: return ApiResult.Failure(ApiFailure(FailureKind.NOT_CONFIGURED))
        return caller.call { api.interviewFormalize(sessionId, confirmedProposal) }
    }

    suspend fun pendingTurns(): Int =
        settings.interviewSessionId?.let { queue.openTurns(it) } ?: 0

    suspend fun drainTurns() {
        queue.drain()
    }

    fun lastQuestion(): String? = settings.interviewLastQuestion
}
