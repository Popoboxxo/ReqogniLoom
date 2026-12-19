package dev.reqogniloom.android.feature.capture

import dev.reqogniloom.android.core.auth.CaptureKeyEnroller
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.CaptureRequest
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.queue.CapturePayload
import dev.reqogniloom.android.core.queue.QueueEngine
import java.util.UUID

/** What happened to one capture attempt, in the granularity AC-2 needs. */
sealed interface CaptureOutcome {
    data class Created(val count: Int, val requestId: String) : CaptureOutcome

    /** Everything was skipped server-side; the text must stay visible. */
    data class Skipped(val reason: String) : CaptureOutcome

    /** Stored locally; reason explains *why* the note did not go out (AC-4). */
    data class Queued(val pending: Int, val reason: QueueReason) : CaptureOutcome

    /** 4xx — the server refused; the UI keeps the text for manual entry (AC-2). */
    data class Rejected(val failure: ApiFailure) : CaptureOutcome

    /**
     * The capture key itself was rejected (401). Deliberately **not** an
     * `UNAUTHORIZED` of the human session: that would have refreshed and possibly
     * logged out the cookie session because one note could not be sent
     * (ANDROID-03). The key is forgotten and the UI asks for re-enrolment.
     */
    data class CaptureKeyRejected(val failure: ApiFailure) : CaptureOutcome
}

/**
 * Why a capture stayed local. Without this the UI said "offline" even when the
 * device was online and only the capture key was missing (E2E finding, 2026-12-04).
 */
enum class QueueReason {
    /** Transport failure / 5xx / timeout — the network is the cause. */
    OFFLINE,

    /** No usable capture key; the text is safe, but nothing can be sent. */
    CAPTURE_KEY_MISSING,

    /** The user chose "Später senden". */
    MANUAL,
}

/** One visible conflict, already decoded for the inbox (AC-5). */
data class ConflictUi(
    val id: String,
    val text: String,
    val reason: String,
)

/**
 * The slice of [CaptureRepository] the capture screen drives. An interface so
 * [CaptureViewModel] is unit-testable without Room, HTTP or a capture key.
 */
interface CaptureGateway {
    suspend fun submit(text: String, source: String = "phone", client: String = "android"): CaptureOutcome
    suspend fun submitOffline(text: String, source: String = "phone", client: String = "android"): CaptureOutcome
    suspend fun pendingCount(): Int
    suspend fun conflicts(): List<ConflictUi>
    suspend fun resend(id: String): Boolean
    suspend fun discard(id: String)
    suspend fun drainNow()
    fun captureKeyReady(): Boolean
}

/**
 * Capture orchestration (plan P2.4/P2.5).
 *
 * The idempotency key is generated **before** the first attempt and reused by
 * the queue entry, so a transport failure followed by a replay cannot produce
 * two suggestions (AC-4).
 *
 * The capture call is deliberately **not** wrapped in the cookie
 * `AuthenticatedCaller`: it travels on the API-key client, and its 401 belongs to
 * the key, not to the human session (ANDROID-03).
 */
class CaptureRepository(
    private val api: ReqogniLoomApi,
    private val enroller: CaptureKeyEnroller,
    private val queue: QueueEngine,
    private val settings: SettingsStore,
    private val onQueueChanged: () -> Unit = {},
) : CaptureGateway {

    override suspend fun submit(text: String, source: String, client: String): CaptureOutcome {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) {
            return CaptureOutcome.Rejected(ApiFailure(FailureKind.VALIDATION, message = "empty"))
        }
        val workspaceId = settings.workspaceId
            ?: return CaptureOutcome.Rejected(ApiFailure(FailureKind.NOT_CONFIGURED))

        val idempotencyKey = UUID.randomUUID().toString()
        val credential = enroller.current()
        if (credential == null || credential.isExpired()) {
            return enqueue(
                trimmed, workspaceId, source, client, idempotencyKey,
                reason = QueueReason.CAPTURE_KEY_MISSING,
            )
        }

        return when (
            val result = api.capture(
                CaptureRequest(
                    workspaceId = workspaceId,
                    text = trimmed,
                    client = client,
                    idempotencyKey = idempotencyKey,
                    sourceSession = "android-$source",
                    messageId = idempotencyKey,
                ),
            )
        ) {
            is ApiResult.Success -> summarize(result.value)
            is ApiResult.Failure -> when (result.error.kind) {
                FailureKind.UNAUTHORIZED -> {
                    // 401 from the *capture* credential: forget the dead key and
                    // offer re-enrolment. Never touch the human session here.
                    enroller.invalidateLocal()
                    CaptureOutcome.CaptureKeyRejected(result.error)
                }

                FailureKind.NETWORK,
                FailureKind.TIMEOUT,
                FailureKind.SERVER,
                FailureKind.RATE_LIMITED,
                -> enqueue(
                    trimmed, workspaceId, source, client, idempotencyKey,
                    reason = QueueReason.OFFLINE,
                )

                else -> CaptureOutcome.Rejected(result.error)
            }
        }
    }

    /** Explicit "save for later" — offline by choice, not by accident. */
    override suspend fun submitOffline(
        text: String,
        source: String,
        client: String,
    ): CaptureOutcome {
        val workspaceId = settings.workspaceId
            ?: return CaptureOutcome.Rejected(ApiFailure(FailureKind.NOT_CONFIGURED))
        return enqueue(
            text.trim(), workspaceId, source, client, UUID.randomUUID().toString(),
            reason = QueueReason.MANUAL,
        )
    }

    override suspend fun pendingCount(): Int = queue.pendingCount()

    override suspend fun conflicts(): List<ConflictUi> = queue.conflicts().map { item ->
        ConflictUi(
            id = item.id,
            text = queue.decodeCapture(item)?.text
                ?: queue.decodeTurn(item)?.text
                ?: "Eintrag ohne lesbaren Text",
            reason = item.lastError ?: "Server hat den Eintrag abgelehnt",
        )
    }

    override suspend fun resend(id: String): Boolean = queue.resend(id)

    override suspend fun discard(id: String) = queue.discard(id)

    override suspend fun drainNow() {
        queue.drain()
    }

    override fun captureKeyReady(): Boolean {
        val credential = enroller.current() ?: return false
        return !credential.isExpired()
    }

    private suspend fun enqueue(
        text: String,
        workspaceId: String,
        source: String,
        client: String,
        idempotencyKey: String,
        reason: QueueReason,
    ): CaptureOutcome {
        queue.enqueueCapture(
            payload = CapturePayload(
                text = text,
                workspaceId = workspaceId,
                client = client,
                source = source,
            ),
            clientItemId = idempotencyKey,
        )
        onQueueChanged()
        return CaptureOutcome.Queued(pending = queue.pendingCount(), reason = reason)
    }

    private fun summarize(
        response: dev.reqogniloom.android.core.network.CaptureResponse,
    ): CaptureOutcome {
        if (response.created.isNotEmpty()) {
            return CaptureOutcome.Created(response.created.size, requestId = response.requestId)
        }
        val skipped = response.skipped
        val reason = when {
            skipped.filtered > 0 -> "gefiltert (zu kurz, Befehl oder Code)"
            skipped.redacted > 0 -> "redigiert (zu viele vertrauliche Angaben)"
            skipped.duplicate > 0 -> "Duplikat (Vorschlag existiert bereits)"
            skipped.invalid > 0 -> "ungültig (kein Artefakt erkannt)"
            else -> "kein Vorschlag erzeugt"
        }
        return CaptureOutcome.Skipped(reason)
    }
}
