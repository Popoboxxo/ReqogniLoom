package dev.reqogniloom.android.core.queue

/**
 * Persistence seam for the queue. The Room implementation is the production
 * one; the state machine is tested against an in-memory fake so it needs no
 * Android runtime.
 */
interface QueueStore {
    suspend fun enqueue(item: QueueItem)
    suspend fun update(item: QueueItem)
    suspend fun get(id: String): QueueItem?
    suspend fun nextDue(nowMillis: Long): QueueItem?

    /** Oldest first; filters are optional. */
    suspend fun items(state: QueueState? = null, kind: QueueKind? = null): List<QueueItem>

    suspend fun delete(id: String)
    suspend fun clear()

    /** Number of entries still owed to the server (QUEUED + SENDING). */
    suspend fun pendingCount(): Int

    /** Entries of one interview session that are still open. */
    suspend fun openInGroup(groupKey: String): Int
}
