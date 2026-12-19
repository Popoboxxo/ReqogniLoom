package dev.reqogniloom.android.core.queue

import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueEngineTest {

    private val clock = FakeClock()
    private val store = InMemoryQueueStore()
    private val sent = mutableListOf<QueueItem>()
    private val audioDeleted = mutableListOf<String>()

    private fun newEngine(
        sender: QueueSender,
        preparer: QueuePreparer = QueuePreparer { PrepareResult.Ready(it) },
        audioRetention: AudioRetention? = AudioRetention { path -> audioDeleted.add(path) },
    ) = QueueEngine(
        store = store,
        sender = sender,
        preparer = preparer,
        audioRetention = audioRetention,
        backoff = BackoffPolicy(baseMillis = 1_000, jitterRatio = 0.0),
        now = clock::now,
        idFactory = { "item-${store.size() + 1}" },
    )

    @Test
    fun `a failed send stays queued and is not retried before the backoff elapses`() = runTest {
        val engine = newEngine(sender = QueueSender { sent.add(it); SendOutcome.Retryable("offline") })
        engine.enqueueCapture(CapturePayload(text = "Notiz", workspaceId = "ws-1"))

        val first = engine.drain()
        assertEquals(1, first.retried)
        assertEquals(1, sent.size)

        // Same instant: nextAttemptAtMillis is in the future, so nothing is due.
        engine.drain()
        assertEquals(1, sent.size)

        clock.advance(1_000)
        engine.drain()
        assertEquals(2, sent.size)
        // Idempotency: the retry reuses the same client item id.
        assertEquals(sent[0].id, sent[1].id)
    }

    @Test
    fun `a delivered capture becomes done and is not sent again`() = runTest {
        val engine = newEngine(sender = QueueSender { sent.add(it); SendOutcome.Delivered() })
        engine.enqueueCapture(CapturePayload(text = "Notiz", workspaceId = "ws-1"))

        val report = engine.drain()

        assertEquals(1, report.delivered)
        assertEquals(QueueState.DONE, store.items().single().state)
        engine.drain()
        assertEquals(1, sent.size)
    }

    @Test
    fun `a delivered capture keeps the server note for the inbox`() = runTest {
        val engine = newEngine(sender = QueueSender { SendOutcome.Delivered("Gefiltert (zu kurz).") })
        engine.enqueueCapture(CapturePayload(text = "ok", workspaceId = "ws"))

        engine.drain()

        assertEquals("Gefiltert (zu kurz).", store.items().single().resultNote)
    }

    @Test
    fun `a conflict is kept visible and can be resent`() = runTest {
        var answer: SendOutcome = SendOutcome.Conflict("CAPTURE_DISABLED", "off")
        val engine = newEngine(sender = QueueSender { sent.add(it); answer })
        engine.enqueueCapture(CapturePayload(text = "Notiz", workspaceId = "ws-1"))

        val report = engine.drain()

        assertEquals(1, report.conflicts)
        val conflict = engine.conflicts().single()
        assertEquals(QueueState.CONFLICT, conflict.state)
        assertEquals("off", conflict.lastError)

        assertTrue(engine.resend(conflict.id))
        answer = SendOutcome.Delivered()
        engine.drain()

        assertEquals(QueueState.DONE, store.items().single().state)
        assertEquals(2, sent.size)
    }

    @Test
    fun `the fifth offline answer is accepted and the sixth is refused`() = runTest {
        val engine = newEngine(sender = QueueSender { SendOutcome.Delivered() })

        repeat(5) { index ->
            val result = engine.enqueueInterviewTurn(
                sessionId = "iv-1",
                payload = InterviewTurnPayload(text = "Antwort $index", workspaceId = "ws", turnIndex = index),
            )
            assertTrue(result is TurnEnqueueResult.Accepted)
        }

        val sixth = engine.enqueueInterviewTurn(
            sessionId = "iv-1",
            payload = InterviewTurnPayload(text = "Antwort 6", workspaceId = "ws", turnIndex = 5),
        )

        assertTrue(sixth is TurnEnqueueResult.BufferFull)
        assertEquals(5, (sixth as TurnEnqueueResult.BufferFull).limit)
    }

    @Test
    fun `interview turns replay oldest first`() = runTest {
        val engine = newEngine(sender = QueueSender { sent.add(it); SendOutcome.Delivered() })
        repeat(3) { index ->
            engine.enqueueInterviewTurn(
                sessionId = "iv-1",
                payload = InterviewTurnPayload(text = "A$index", workspaceId = "ws", turnIndex = index),
            )
            clock.advance(10)
        }

        engine.drain()

        val texts = sent.map { engine.decodeTurn(it)?.text }
        assertEquals(listOf("A0", "A1", "A2"), texts)
    }

    @Test
    fun `a conflict on an interview turn stops the session queue`() = runTest {
        var calls = 0
        val engine = newEngine(
            sender = QueueSender {
                sent.add(it)
                calls += 1
                if (calls == 1) {
                    SendOutcome.Conflict("CONFLICT", "moved question")
                } else {
                    SendOutcome.Delivered()
                }
            },
        )
        engine.enqueueInterviewTurn(
            sessionId = "iv-1",
            payload = InterviewTurnPayload(text = "A0", workspaceId = "ws", turnIndex = 0),
        )
        clock.advance(10)
        engine.enqueueInterviewTurn(
            sessionId = "iv-1",
            payload = InterviewTurnPayload(text = "A1", workspaceId = "ws", turnIndex = 1),
        )

        val report = engine.drain()

        assertTrue(report.stoppedByConflict)
        assertEquals(1, sent.size)
        val remaining = store.items(state = QueueState.QUEUED)
        assertEquals(1, remaining.size)
        assertEquals("A1", engine.decodeTurn(remaining.single())?.text)
    }

    @Test
    fun `a conflicted interview session does not stop captures behind it`() = runTest {
        val engine = newEngine(
            sender = QueueSender { item ->
                if (item.kind == QueueKind.INTERVIEW_TURN) {
                    SendOutcome.Conflict("CONFLICT", "moved question")
                } else {
                    SendOutcome.Delivered()
                }
            },
        )
        engine.enqueueInterviewTurn(
            sessionId = "iv-1",
            payload = InterviewTurnPayload(text = "A0", workspaceId = "ws", turnIndex = 0),
        )
        clock.advance(10)
        engine.enqueueCapture(CapturePayload(text = "Notiz", workspaceId = "ws"))

        val report = engine.drain()

        // The turn stopped its own session, the capture behind it still went out.
        assertEquals(1, report.conflicts)
        assertEquals(1, report.delivered)
        assertTrue(report.stoppedByConflict)
        val done = store.items(state = QueueState.DONE)
        assertEquals(1, done.size)
        assertEquals(QueueKind.CAPTURE, done.single().kind)
    }

    @Test
    fun `a conflicted session is not retried within the same pass`() = runTest {
        var calls = 0
        val engine = newEngine(
            sender = QueueSender {
                calls += 1
                SendOutcome.Conflict("CONFLICT", "moved question")
            },
        )
        repeat(2) { index ->
            engine.enqueueInterviewTurn(
                sessionId = "iv-1",
                payload = InterviewTurnPayload(text = "A$index", workspaceId = "ws", turnIndex = index),
            )
            clock.advance(10)
        }

        engine.drain()

        assertEquals(1, calls)
        assertEquals(1, store.items(state = QueueState.QUEUED).size)
    }

    @Test
    fun `audio is deleted only when the preparation produced the transcript`() = runTest {
        val engine = newEngine(
            sender = QueueSender { SendOutcome.Delivered() },
            preparer = QueuePreparer { item ->
                PrepareResult.Ready(
                    item.copy(payload = "{\"text\":\"transcript\",\"workspaceId\":\"ws\"}"),
                    deleteAudio = true,
                )
            },
        )
        engine.enqueueCapture(
            CapturePayload(text = "", workspaceId = "ws"),
            audioPath = "/data/queue/audio-1.m4a",
        )

        engine.drain()

        assertEquals(listOf("/data/queue/audio-1.m4a"), audioDeleted)
        assertNull(store.items().single().audioPath)
    }

    @Test
    fun `audio survives while transcription is not ready`() = runTest {
        val engine = newEngine(
            sender = QueueSender { SendOutcome.Delivered() },
            preparer = QueuePreparer { PrepareResult.NotReady("no on-device model") },
        )
        engine.enqueueCapture(
            CapturePayload(text = "", workspaceId = "ws"),
            audioPath = "/data/queue/audio-2.m4a",
        )

        engine.drain()

        assertTrue(audioDeleted.isEmpty())
        val item = store.items().single()
        assertEquals("/data/queue/audio-2.m4a", item.audioPath)
        assertEquals(QueueState.QUEUED, item.state)
    }

    @Test
    fun `the transcript is stored before the audio is deleted`() = runTest {
        val payloadAtDelete = mutableListOf<String>()
        val engine = newEngine(
            sender = QueueSender { SendOutcome.Delivered() },
            preparer = QueuePreparer { item ->
                PrepareResult.Ready(
                    item.copy(payload = "{\"text\":\"transcript\",\"workspaceId\":\"ws\"}"),
                    deleteAudio = true,
                )
            },
            audioRetention = AudioRetention { path ->
                audioDeleted.add(path)
                payloadAtDelete.add(store.items().single().payload)
            },
        )
        engine.enqueueCapture(
            CapturePayload(text = "", workspaceId = "ws"),
            audioPath = "/data/queue/audio-3.m4a",
        )

        engine.drain()

        // The audio is only dropped once the transcript is durable (H-30).
        assertTrue(payloadAtDelete.single().contains("transcript"))
    }

    @Test
    fun `without an audio retention the path is kept instead of discarded`() = runTest {
        val engine = newEngine(
            sender = QueueSender { SendOutcome.Delivered() },
            preparer = QueuePreparer { PrepareResult.Ready(it, deleteAudio = true) },
            audioRetention = null,
        )
        engine.enqueueCapture(
            CapturePayload(text = "Notiz", workspaceId = "ws"),
            audioPath = "/data/queue/audio-4.m4a",
        )

        engine.drain()

        // Nothing can delete the file, so its path must stay the only handle.
        assertEquals("/data/queue/audio-4.m4a", store.items().single().audioPath)
    }

    @Test
    fun `a failed audio delete keeps the path and is retried on the next drain`() = runTest {
        var failDelete = true
        val engine = newEngine(
            sender = QueueSender { SendOutcome.Delivered() },
            preparer = QueuePreparer { PrepareResult.Ready(it, deleteAudio = true) },
            audioRetention = AudioRetention { path ->
                if (failDelete) error("file locked") else audioDeleted.add(path)
            },
        )
        engine.enqueueCapture(
            CapturePayload(text = "Notiz", workspaceId = "ws"),
            audioPath = "/data/queue/audio-5.m4a",
        )

        engine.drain()
        assertEquals("/data/queue/audio-5.m4a", store.items().single().audioPath)

        failDelete = false
        engine.drain()
        assertNull(store.items().single().audioPath)
        assertEquals(listOf("/data/queue/audio-5.m4a"), audioDeleted)
    }

    @Test
    fun `clear wipes every entry for logout`() = runTest {
        val engine = newEngine(sender = QueueSender { SendOutcome.Retryable("offline") })
        engine.enqueueCapture(CapturePayload(text = "a", workspaceId = "ws"))
        engine.enqueueInterviewTurn(
            sessionId = "iv",
            payload = InterviewTurnPayload(text = "b", workspaceId = "ws", turnIndex = 0),
        )

        engine.clear()

        assertTrue(store.items().isEmpty())
    }
}

private class FakeClock(var millis: Long = 1_000_000) {
    fun now(): Long = millis
    fun advance(delta: Long) {
        millis += delta
    }
}

private class InMemoryQueueStore : QueueStore {

    private val rows = mutableListOf<QueueItem>()

    fun size(): Int = rows.size

    override suspend fun enqueue(item: QueueItem) {
        rows.add(item)
    }

    override suspend fun update(item: QueueItem) {
        val index = rows.indexOfFirst { it.id == item.id }
        require(index >= 0) { "Unknown item ${item.id}" }
        rows[index] = item
    }

    override suspend fun get(id: String): QueueItem? = rows.firstOrNull { it.id == id }

    override suspend fun nextDue(nowMillis: Long): QueueItem? = rows
        .filter { it.state == QueueState.QUEUED && it.nextAttemptAtMillis <= nowMillis }
        .minWithOrNull(compareBy<QueueItem>({ it.createdAtMillis }).thenBy { it.id })

    override suspend fun items(state: QueueState?, kind: QueueKind?): List<QueueItem> = rows
        .filter { state == null || it.state == state }
        .filter { kind == null || it.kind == kind }
        .sortedWith(compareBy({ it.createdAtMillis }, { it.id }))

    override suspend fun delete(id: String) {
        rows.removeAll { it.id == id }
    }

    override suspend fun clear() {
        rows.clear()
    }

    override suspend fun pendingCount(): Int = rows.count {
        it.state == QueueState.QUEUED || it.state == QueueState.SENDING
    }

    override suspend fun openInGroup(groupKey: String): Int = rows.count {
        it.groupKey == groupKey && (it.state == QueueState.QUEUED || it.state == QueueState.SENDING)
    }
}
