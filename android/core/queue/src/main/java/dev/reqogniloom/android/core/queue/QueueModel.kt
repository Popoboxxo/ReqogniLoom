package dev.reqogniloom.android.core.queue

import kotlinx.serialization.Serializable

/** What kind of work a queue entry represents (spec §4.5). */
enum class QueueKind { CAPTURE, INTERVIEW_TURN }

/** `queued → sending → done / conflict` (spec §4.5). */
enum class QueueState { QUEUED, SENDING, DONE, CONFLICT }

/**
 * One durable queue entry.
 *
 * [id] is the client-generated UUID that travels to the server as
 * `idempotency_key`; a retry therefore cannot create a second suggestion
 * (AC-4).
 */
@Serializable
data class QueueItem(
    val id: String,
    val kind: QueueKind,
    /** Interview session id for [QueueKind.INTERVIEW_TURN], else `null`. */
    val groupKey: String? = null,
    /** JSON payload; see [CapturePayload] / [InterviewTurnPayload]. */
    val payload: String,
    /** Local audio file, deleted the moment transcription succeeded (AC-10). */
    val audioPath: String? = null,
    val createdAtMillis: Long,
    val nextAttemptAtMillis: Long = 0,
    val attempts: Int = 0,
    val lastError: String? = null,
    /** Human-readable outcome for a finished entry (`skipped: filtered`, "2 Vorschläge"). */
    val resultNote: String? = null,
    val state: QueueState = QueueState.QUEUED,
)

@Serializable
data class CapturePayload(
    val text: String,
    val workspaceId: String,
    /** `android` on the phone, `android_auto` on the car surface. */
    val client: String = "android",
    /** `phone` / `car` — provenance only. */
    val source: String = "phone",
)

@Serializable
data class InterviewTurnPayload(
    val text: String,
    val workspaceId: String,
    val turnIndex: Int,
)

/** What the transport answers for one entry. */
sealed interface SendOutcome {
    /**
     * Accepted by the server. [note] carries a human-readable summary when the
     * server answered with `skipped` reasons (AC-2) so the queue can show it.
     */
    data class Delivered(val note: String? = null) : SendOutcome

    /** 409/400 — server response wins; the entry stays visible (AC-5). */
    data class Conflict(val code: String? = null, val message: String? = null) : SendOutcome

    /** Network/timeout/5xx — retry with backoff. */
    data class Retryable(val reason: String) : SendOutcome
}

/** Result of preparing an entry for transport (transcription may be needed). */
sealed interface PrepareResult {
    data class Ready(
        val item: QueueItem,
        /** True only when the text now exists and the audio can be dropped. */
        val deleteAudio: Boolean = false,
    ) : PrepareResult

    /** Not sendable yet (e.g. on-device transcription failed offline). */
    data class NotReady(val reason: String) : PrepareResult
}

fun interface QueueSender {
    suspend fun send(item: QueueItem): SendOutcome
}

fun interface QueuePreparer {
    suspend fun prepare(item: QueueItem): PrepareResult
}

fun interface AudioRetention {
    suspend fun delete(audioPath: String)
}

/** Outcome of one [QueueEngine.drain] pass, for the UI and for tests. */
data class DrainReport(
    val delivered: Int = 0,
    val conflicts: Int = 0,
    val retried: Int = 0,
    val stoppedByConflict: Boolean = false,
)

/** Outcome of enqueueing one interview turn. */
sealed interface TurnEnqueueResult {
    data class Accepted(val item: QueueItem, val bufferedTurns: Int) : TurnEnqueueResult

    /** The 5-turn buffer for this session is full (AC-6b). */
    data class BufferFull(val limit: Int) : TurnEnqueueResult
}
