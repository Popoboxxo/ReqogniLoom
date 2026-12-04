package dev.reqogniloom.android.core.queue

import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.sqlite.db.SupportSQLiteDatabase
import android.content.Context
import net.sqlcipher.database.SQLiteDatabase
import net.sqlcipher.database.SupportFactory

/**
 * Durable queue row. The schema is the plan's §4.5 field list plus
 * `nextAttemptAtMillis` (implementation detail of the backoff) and `groupKey`
 * (the interview session, so the 5-turn cap can be counted in SQL).
 */
@Entity(tableName = "queue_items")
data class QueueItemEntity(
    @PrimaryKey val id: String,
    val kind: String,
    val groupKey: String?,
    val payload: String,
    val audioPath: String?,
    val createdAtMillis: Long,
    val nextAttemptAtMillis: Long,
    val attempts: Int,
    val lastError: String?,
    val resultNote: String?,
    val state: String,
)

@Dao
interface QueueDao {

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsert(item: QueueItemEntity)

    @Query(
        "SELECT * FROM queue_items " +
            "WHERE state = 'QUEUED' AND nextAttemptAtMillis <= :now " +
            "ORDER BY createdAtMillis ASC, id ASC LIMIT 1",
    )
    suspend fun nextDue(now: Long): QueueItemEntity?

    @Query("SELECT * FROM queue_items WHERE id = :id")
    suspend fun get(id: String): QueueItemEntity?

    @Query(
        "SELECT * FROM queue_items " +
            "WHERE (:state IS NULL OR state = :state) " +
            "AND (:kind IS NULL OR kind = :kind) " +
            "ORDER BY createdAtMillis ASC, id ASC",
    )
    suspend fun items(state: String?, kind: String?): List<QueueItemEntity>

    @Query("DELETE FROM queue_items WHERE id = :id")
    suspend fun delete(id: String)

    @Query("DELETE FROM queue_items")
    suspend fun clear()

    /** One `COUNT(*)` for the badge; the payload column is never read (ANDROID-17). */
    @Query("SELECT COUNT(*) FROM queue_items WHERE state IN ('QUEUED','SENDING')")
    suspend fun pendingCount(): Int

    @Query(
        "SELECT COUNT(*) FROM queue_items " +
            "WHERE groupKey = :groupKey AND state IN ('QUEUED','SENDING')",
    )
    suspend fun openInGroup(groupKey: String): Int
}

@Database(entities = [QueueItemEntity::class], version = 1, exportSchema = false)
abstract class QueueDatabase : RoomDatabase() {
    abstract fun queueDao(): QueueDao
}

/**
 * Opens the queue with SQLCipher. The passphrase is supplied by the app layer
 * (derived/held in the Android Keystore), so the database file is unreadable
 * without the Keystore key even on a rooted device (spec §7.3).
 *
 * There is deliberately **no** `fallbackToDestructiveMigration()`: a schema
 * change must ship a `Migration`, never a silent wipe of unsent notes
 * (ANDROID-14). An unreadable file is handled by the caller (app layer), which
 * can recreate the database and tell the user.
 */
object QueueDatabaseFactory {

    const val DATABASE_NAME = "reqogniloom-queue.db"

    fun open(context: Context, passphrase: ByteArray): QueueDatabase {
        // SQLCipher's native library must be loaded once per process before a
        // SupportFactory is used; calling it repeatedly is safe.
        SQLiteDatabase.loadLibs(context)
        val factory = SupportFactory(passphrase)
        return Room.databaseBuilder(context, QueueDatabase::class.java, DATABASE_NAME)
            .openHelperFactory(factory)
            .addCallback(
                object : RoomDatabase.Callback() {
                    override fun onOpen(db: SupportSQLiteDatabase) {
                        super.onOpen(db)
                        // A row left in SENDING means the process died between
                        // "mark sending" and the result write (doze, force stop,
                        // OOM). Without this reset it was never sent and never
                        // retried again (ANDROID-07).
                        db.execSQL(
                            "UPDATE queue_items SET state = 'QUEUED' WHERE state = 'SENDING'",
                        )
                    }
                },
            )
            .build()
    }
}

class RoomQueueStore(private val dao: QueueDao) : QueueStore {

    override suspend fun enqueue(item: QueueItem) = dao.upsert(item.toEntity())

    override suspend fun update(item: QueueItem) = dao.upsert(item.toEntity())

    override suspend fun get(id: String): QueueItem? = dao.get(id)?.toModel()

    override suspend fun nextDue(nowMillis: Long): QueueItem? = dao.nextDue(nowMillis)?.toModel()

    override suspend fun items(state: QueueState?, kind: QueueKind?): List<QueueItem> =
        dao.items(state?.name, kind?.name).map { it.toModel() }

    override suspend fun delete(id: String) = dao.delete(id)

    override suspend fun clear() = dao.clear()

    override suspend fun pendingCount(): Int = dao.pendingCount()

    override suspend fun openInGroup(groupKey: String): Int = dao.openInGroup(groupKey)
}

private fun QueueItem.toEntity() = QueueItemEntity(
    id = id,
    kind = kind.name,
    groupKey = groupKey,
    payload = payload,
    audioPath = audioPath,
    createdAtMillis = createdAtMillis,
    nextAttemptAtMillis = nextAttemptAtMillis,
    attempts = attempts,
    lastError = lastError,
    resultNote = resultNote,
    state = state.name,
)

private fun QueueItemEntity.toModel() = QueueItem(
    id = id,
    kind = runCatching { QueueKind.valueOf(kind) }.getOrDefault(QueueKind.CAPTURE),
    groupKey = groupKey,
    payload = payload,
    audioPath = audioPath,
    createdAtMillis = createdAtMillis,
    nextAttemptAtMillis = nextAttemptAtMillis,
    attempts = attempts,
    lastError = lastError,
    resultNote = resultNote,
    state = runCatching { QueueState.valueOf(state) }.getOrDefault(QueueState.QUEUED),
)
