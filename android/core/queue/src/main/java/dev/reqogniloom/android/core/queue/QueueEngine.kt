package dev.reqogniloom.android.core.queue

import java.util.UUID
import kotlinx.coroutines.CancellationException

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

    /**
     * Sends everything that is due. Safe to call from a WorkManager worker.
     *
     * A conflict on an interview turn stops **that session** for the rest of the
     * pass, not the whole outbox: captures and other sessions queued behind it
     * still go out (ANDROID-08). A retryable failure still ends the pass so the
     * backoff is honoured instead of hammering the server.
     */
    suspend fun drain(): DrainReport {
        var report = DrainReport()
        val blockedGroups = mutableSetOf<String>()
        retryPendingAudioDeletes()
        val nowMillis = now()
        // One query instead of "fetch one, maybe skip, fetch again": a skipped
        // group must not make the oldest due row loop forever.
        val due = store.items(state = QueueState.QUEUED)
            .filter { it.nextAttemptAtMillis <= nowMillis }

        for (item in due) {
            if (item.groupKey != null && item.groupKey in blockedGroups) continue

            val prepared = try {
                preparer.prepare(item)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Throwable) {
                PrepareResult.NotReady(error.message ?: "prepare failed")
            }

            when (prepared) {
                is PrepareResult.NotReady -> {
                    store.update(
                        retryLater(item, prepared.reason),
                    )
                    report = report.copy(retried = report.retried + 1)
                    return report
                }

                is PrepareResult.Ready -> {
                    var sending = prepared.item.copy(state = QueueState.SENDING)
                    // Persist the transcript before the audio file is touched:
                    // a process death in between must never leave "audio gone,
                    // text not stored".
                    store.update(sending)

                    if (prepared.deleteAudio) {
                        sending = dropAudio(sending) ?: sending
                    }

                    val outcome = try {
                        sender.send(sending)
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (error: Throwable) {
                        SendOutcome.Retryable(error.message ?: "send failed")
                    }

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
                            val isInterview = sending.kind == QueueKind.INTERVIEW_TURN
                            report = report.copy(
                                conflicts = report.conflicts + 1,
                                stoppedByConflict = report.stoppedByConflict || isInterview,
                            )
                            if (isInterview) {
                                sending.groupKey?.let { blockedGroups.add(it) }
                            }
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

    suspend fun pendingCount(): Int = store.pendingCount()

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

    /**
     * Deletes [QueueItem.audioPath] and returns the item with the path cleared,
     * or `null` when the file was not deleted.
     *
     * The path is the only handle to the file: it is kept whenever the delete
     * cannot happen (no [AudioRetention] configured) or fails, so a later pass
     * can retry instead of leaving an unreachable file on disk (H-17).
     */
    private suspend fun dropAudio(item: QueueItem): QueueItem? {
        val path = item.audioPath ?: return null
        val retention = audioRetention ?: return null
        return try {
            retention.delete(path)
            item.copy(audioPath = null)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            null
        }
    }

    /**
     * Finishes audio deletes that failed earlier. A done entry is never
     * prepared again, so without this sweep its file would stay on disk even
     * though the queue still holds the path (H-17).
     */
    private suspend fun retryPendingAudioDeletes() {
        if (audioRetention == null) return
        for (item in store.items(state = QueueState.DONE)) {
            dropAudio(item)?.let { store.update(it) }
        }
    }

    companion object {
        /** Spec §4.3: at most five buffered answers, all for the last question. */
        const val MAX_INTERVIEW_TURNS = 5
    }
}
