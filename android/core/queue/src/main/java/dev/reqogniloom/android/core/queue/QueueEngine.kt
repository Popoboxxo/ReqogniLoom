package dev.reqogniloom.android.core.queue

import java.util.UUID

/**
 * The queue state machine: enqueue, prepare, send, retry, conflict, wipe.
 *
 * Everything that decides *what happens* lives here; Room and WorkManager are
 * adapters around it. That is what makes AC-4/AC-5/AC-6b testable on the JVM
 * without an emulator.
 *
 * Ordering guarantees:
 *  * entries are drained oldest-first (`createdAtMillis`, then id), so the
 *    interview turns of one session replay in the order they were spoken;
 *  * a conflict on an interview turn stops the pass — the session waits for a
 *    human decision instead of sending later turns against a moved question
 *    (spec §4.3);
 *  * a retryable failure ends the pass (no hammering) and schedules backoff.
 */
class QueueEngine(
    private val store: QueueStore,
    private val sender: QueueSender,
    private val preparer: QueuePreparer = QueuePreparer { PrepareResult.Ready(it) },
    private val audioRetention: AudioRetention? = null,
    private val backoff: BackoffPolicy = BackoffPolicy(),
    private val now: () -> Long = System::currentTimeMillis,
    private val maxInterviewTurns: Int = MAX_INTERVIEW_TURNS,
    private val idFactory: () -> String = { UUID.randomUUID().toString() },
) {

    suspend fun enqueueCapture(
        payload: CapturePayload,
        audioPath: String? = null,
        clientItemId: String? = null,
    ): QueueItem {
        val item = QueueItem(
            id = clientItemId ?: idFactory(),
            kind = QueueKind.CAPTURE,
            payload = QueuePayloadCodec.encodeCapture(payload),
            audioPath = audioPath,
            createdAtMillis = now(),
        )
        store.enqueue(item)
        return item
    }

    /**
     * Buffers one offline answer for the last received question. At most
     * [maxInterviewTurns] answers per session — the app refuses the next one
     * instead of inventing a question (AC-6b).
     */
    suspend fun enqueueInterviewTurn(
        sessionId: String,
        payload: InterviewTurnPayload,
    ): TurnEnqueueResult {
        val open = store.openInGroup(sessionId)
        if (open >= maxInterviewTurns) return TurnEnqueueResult.BufferFull(maxInterviewTurns)

        val item = QueueItem(
            id = idFactory(),
            kind = QueueKind.INTERVIEW_TURN,
            groupKey = sessionId,
            payload = QueuePayloadCodec.encodeTurn(payload),
            createdAtMillis = now(),
        )
        store.enqueue(item)
        return TurnEnqueueResult.Accepted(item, open + 1)
    }

    /** Sends everything that is due. Safe to call from a WorkManager worker. */
    suspend fun drain(): DrainReport {
        var report = DrainReport()
        while (true) {
            val item = store.nextDue(now()) ?: break

            val prepared = runCatching { preparer.prepare(item) }
                .getOrElse { PrepareResult.NotReady(it.message ?: "prepare failed") }

            when (prepared) {
                is PrepareResult.NotReady -> {
                    store.update(
                        retryLater(item, prepared.reason),
                    )
                    report = report.copy(retried = report.retried + 1)
                    return report
                }

                is PrepareResult.Ready -> {
                    var ready = prepared.item
                    if (prepared.deleteAudio && ready.audioPath != null) {
                        val path = ready.audioPath
                        runCatching { audioRetention?.delete(path) }
                        ready = ready.copy(audioPath = null)
                    }

                    val sending = ready.copy(state = QueueState.SENDING)
                    store.update(sending)

                    val outcome = runCatching { sender.send(sending) }
                        .getOrElse { SendOutcome.Retryable(it.message ?: "send failed") }

                    when (outcome) {
                        is SendOutcome.Delivered -> {
                            store.update(
                                sending.copy(
                                    state = QueueState.DONE,
                                    attempts = sending.attempts + 1,
                                    lastError = null,
                                    resultNote = outcome.note,
                                ),
                            )
                            report = report.copy(delivered = report.delivered + 1)
                        }

                        is SendOutcome.Conflict -> {
                            store.update(
                                sending.copy(
                                    state = QueueState.CONFLICT,
                                    attempts = sending.attempts + 1,
                                    lastError = outcome.message ?: outcome.code,
                                ),
                            )
                            report = report.copy(
                                conflicts = report.conflicts + 1,
                                stoppedByConflict = sending.kind == QueueKind.INTERVIEW_TURN,
                            )
                            if (sending.kind == QueueKind.INTERVIEW_TURN) return report
                        }

                        is SendOutcome.Retryable -> {
                            store.update(retryLater(sending, outcome.reason))
                            report = report.copy(retried = report.retried + 1)
                            return report
                        }
                    }
                }
            }
        }
        return report
    }

    /** User action on a conflict: put it back at the head, attempts reset. */
    suspend fun resend(id: String): Boolean {
        val item = store.get(id) ?: return false
        if (item.state != QueueState.CONFLICT) return false
        store.update(
            item.copy(
                state = QueueState.QUEUED,
                attempts = 0,
                nextAttemptAtMillis = 0,
                lastError = null,
            ),
        )
        return true
    }

    /** User action on a conflict: drop the entry (the only way text is discarded). */
    suspend fun discard(id: String) {
        store.delete(id)
    }

    suspend fun conflicts(): List<QueueItem> = store.items(state = QueueState.CONFLICT)

    suspend fun pendingCount(): Int =
        store.items(state = QueueState.QUEUED).size + store.items(state = QueueState.SENDING).size

    suspend fun openTurns(sessionId: String): Int = store.openInGroup(sessionId)

    /** Logout wipe (AC-11). */
    suspend fun clear() = store.clear()

    fun decodeCapture(item: QueueItem): CapturePayload? = QueuePayloadCodec.capture(item)

    fun decodeTurn(item: QueueItem): InterviewTurnPayload? = QueuePayloadCodec.turn(item)

    private fun retryLater(item: QueueItem, reason: String): QueueItem {
        val attempt = item.attempts + 1
        return item.copy(
            state = QueueState.QUEUED,
            attempts = attempt,
            nextAttemptAtMillis = now() + backoff.delayMillis(attempt),
            lastError = reason,
        )
    }

    companion object {
        /** Spec §4.3: at most five buffered answers, all for the last question. */
        const val MAX_INTERVIEW_TURNS = 5
    }
}
