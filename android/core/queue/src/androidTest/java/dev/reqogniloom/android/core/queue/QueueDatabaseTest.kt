package dev.reqogniloom.android.core.queue

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Real-device proof for the SQLCipher queue (AC-4/AC-11): the database opens with
 * a passphrase, an entry round-trips, `nextDue` respects the backoff timestamp,
 * and `clear()` wipes it.
 */
@RunWith(AndroidJUnit4::class)
class QueueDatabaseTest {

    private lateinit var context: Context
    private lateinit var database: QueueDatabase

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        context.deleteDatabase(DB_NAME)
        database = QueueDatabaseFactory.open(context, PASSPHRASE.toByteArray())
    }

    @After
    fun tearDown() {
        database.close()
        context.deleteDatabase(DB_NAME)
    }

    @Test
    fun anEntryRoundTripsAndIsCleared() = runBlocking {
        val dao = database.queueDao()
        dao.upsert(entry(id = "idem-1", nextAttemptAtMillis = 0))

        assertEquals("idem-1", dao.get("idem-1")?.id)
        assertEquals("idem-1", dao.nextDue(now = 1)?.id)
        assertNull("not due before the backoff elapses", dao.nextDue(now = -1))

        dao.clear()
        assertNull(dao.get("idem-1"))
        assertEquals(0, dao.openInGroup("iv-1"))
    }

    @Test
    fun openInterviewTurnsAreCountedPerSession() = runBlocking {
        val dao = database.queueDao()
        dao.upsert(entry(id = "t-1", groupKey = "iv-1", kind = "INTERVIEW_TURN"))
        dao.upsert(entry(id = "t-2", groupKey = "iv-1", kind = "INTERVIEW_TURN"))
        dao.upsert(entry(id = "t-3", groupKey = "iv-2", kind = "INTERVIEW_TURN"))

        assertEquals(2, dao.openInGroup("iv-1"))
        assertEquals(1, dao.openInGroup("iv-2"))
    }

    /**
     * ANDROID-07: a process death between "mark sending" and the result write
     * must not strand the row forever. Opening the database resets it to QUEUED.
     */
    @Test
    fun aRowLeftInSendingIsRecoveredOnTheNextOpen() = runBlocking {
        database.queueDao().upsert(entry(id = "s-1").copy(state = "SENDING"))
        assertEquals(1, database.queueDao().pendingCount())
        database.close()

        database = QueueDatabaseFactory.open(context, PASSPHRASE.toByteArray())

        assertEquals("QUEUED", database.queueDao().get("s-1")?.state)
        assertEquals("s-1", database.queueDao().nextDue(now = 1)?.id)
        assertEquals(1, database.queueDao().pendingCount())
    }

    private fun entry(
        id: String,
        groupKey: String? = null,
        kind: String = "CAPTURE",
        nextAttemptAtMillis: Long = 0,
    ) = QueueItemEntity(
        id = id,
        kind = kind,
        groupKey = groupKey,
        payload = "{\"text\":\"Notiz\",\"workspaceId\":\"ws\"}",
        audioPath = null,
        createdAtMillis = 1,
        nextAttemptAtMillis = nextAttemptAtMillis,
        attempts = 0,
        lastError = null,
        resultNote = null,
        state = "QUEUED",
    )

    private companion object {
        const val DB_NAME = "reqogniloom-queue.db"
        const val PASSPHRASE = "instrumented-test-passphrase"
    }
}
