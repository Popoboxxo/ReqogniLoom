package dev.reqogniloom.android.app

import dev.reqogniloom.android.core.auth.CaptureKeyStore
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.CaptureRequest
import dev.reqogniloom.android.core.network.CaptureResponse
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.queue.PrepareResult
import dev.reqogniloom.android.core.queue.QueueItem
import dev.reqogniloom.android.core.queue.QueueKind
import dev.reqogniloom.android.core.queue.QueuePayloadCodec
import dev.reqogniloom.android.core.queue.QueuePreparer
import dev.reqogniloom.android.core.queue.QueueSender
import dev.reqogniloom.android.core.queue.SendOutcome

/**
 * The transport half of the queue: turns a [QueueItem] into the exact REST call
 * for its kind. Credentials are taken from the two stores, never from the item
 * (the item only carries the provenance and the idempotency key).
 */
class ApiQueueSender(
    private val api: ReqogniLoomApi,
    private val settings: SettingsStore,
    private val captureKeys: CaptureKeyStore,
) : QueueSender {

    override suspend fun send(item: QueueItem): SendOutcome = when (item.kind) {
        QueueKind.CAPTURE -> sendCapture(item)
        QueueKind.INTERVIEW_TURN -> sendTurn(item)
    }

    private suspend fun sendCapture(item: QueueItem): SendOutcome {
        val payload = QueuePayloadCodec.capture(item)
            ?: return SendOutcome.Conflict("MALFORMED", "Eintrag ist unlesbar.")
        if (payload.text.isBlank()) {
            return SendOutcome.Retryable("Noch kein Transkript vorhanden.")
        }

        val credential = captureKeys.load()
        if (credential == null || credential.isExpired()) {
            // Capture falls back to the local queue and asks for re-enrolment
            // (spec §4.1); the text stays visible in the conflict inbox.
            return SendOutcome.Conflict(
                "PRODUCER_CONTEXT_REQUIRED",
                "Capture-Schlüssel fehlt oder ist abgelaufen.",
            )
        }

        return when (
            val result = api.capture(
                CaptureRequest(
                    workspaceId = payload.workspaceId,
                    text = payload.text,
                    client = payload.client,
                    idempotencyKey = item.id,
                    sourceSession = "android-${payload.source}",
                    messageId = item.id,
                ),
            )
        ) {
            is ApiResult.Success -> SendOutcome.Delivered(note = summarize(result.value))
            is ApiResult.Failure ->
                if (result.error.kind == FailureKind.UNAUTHORIZED) {
                    // The key itself was rejected: forget it and surface the
                    // entry as a re-enrolment case instead of retrying forever
                    // (ANDROID-03).
                    captureKeys.clear()
                    SendOutcome.Conflict(
                        "PRODUCER_CONTEXT_REQUIRED",
                        "Capture-Schlüssel wurde abgelehnt. Bitte neu einrichten.",
                    )
                } else {
                    transportOutcome(result.error)
                }
        }
    }

    private suspend fun sendTurn(item: QueueItem): SendOutcome {
        val payload = QueuePayloadCodec.turn(item)
            ?: return SendOutcome.Conflict("MALFORMED", "Eintrag ist unlesbar.")
        val sessionId = item.groupKey
            ?: return SendOutcome.Conflict("MALFORMED", "Interview-Session fehlt.")

        return when (val result = api.interviewChat(sessionId, payload.text)) {
            is ApiResult.Success -> {
                // The next question belongs to the last sent answer; keeping it
                // lets the user answer again offline (§4.3).
                settings.interviewLastQuestion = result.value.reply
                SendOutcome.Delivered(note = "Antwort übertragen.")
            }
            is ApiResult.Failure -> transportOutcome(result.error)
        }
    }

    private fun transportOutcome(failure: ApiFailure): SendOutcome = when (failure.kind) {
        FailureKind.NETWORK,
        FailureKind.TIMEOUT,
        FailureKind.SERVER,
        FailureKind.RATE_LIMITED,
        FailureKind.UNAUTHORIZED,
        -> SendOutcome.Retryable(failure.message ?: failure.kind.name)

        else -> SendOutcome.Conflict(failure.code, failure.message)
    }

    private fun summarize(response: CaptureResponse): String {
        if (response.created.isNotEmpty()) {
            return "${response.created.size} Vorschlag/Vorschläge erstellt."
        }
        val skipped = response.skipped
        return when {
            skipped.filtered > 0 -> "Gefiltert (zu kurz, Befehl oder Code)."
            skipped.redacted > 0 -> "Redigiert (zu viele vertrauliche Angaben)."
            skipped.duplicate > 0 -> "Duplikat (Vorschlag existiert bereits)."
            skipped.invalid > 0 -> "Ungültig (kein Artefakt erkannt)."
            else -> "Kein Vorschlag erzeugt."
        }
    }
}

/**
 * Prepares a capture for transport. There is no raw-audio replay in v1: a
 * capture without a transcript is marked `NotReady` and retried later, so the
 * queue never sends an empty suggestion and never invents text.
 */
class CapturePreparer : QueuePreparer {
    override suspend fun prepare(item: QueueItem): PrepareResult {
        if (item.kind != QueueKind.CAPTURE) return PrepareResult.Ready(item)

        val payload = QueuePayloadCodec.capture(item)
        if (payload == null || payload.text.isBlank()) {
            return PrepareResult.NotReady("Noch kein Transkript vorhanden.")
        }
        return PrepareResult.Ready(item)
    }
}
