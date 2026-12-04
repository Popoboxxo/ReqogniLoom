package dev.reqogniloom.android.core.queue

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CancellationException

/**
 * Process-wide handles the worker needs. The Application installs them in
 * `onCreate`, so a WorkManager-initiated process (cold start after a reboot)
 * can still drain the queue.
 */
object QueueRuntime {

    @Volatile
    private var provider: (() -> QueueEngine?)? = null

    @Volatile
    var onAfterDrain: (suspend (DrainReport) -> Unit)? = null

    /**
     * Installed once in `Application.onCreate`. A provider (not an instance)
     * keeps the SQLCipher database from opening on the main thread at startup.
     */
    fun install(provider: () -> QueueEngine?, onAfterDrain: (suspend (DrainReport) -> Unit)? = null) {
        this.provider = provider
        this.onAfterDrain = onAfterDrain
    }

    fun engine(): QueueEngine? = provider?.invoke()

    fun clear() {
        provider = null
        onAfterDrain = null
    }
}

/**
 * One drain pass per invocation. `retry` is returned only when something is
 * still sendable — a conflict is a terminal state and must not spin the worker
 * (AC-5: the entry stays visible in the inbox instead).
 */
class QueueSyncWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        val engine = QueueRuntime.engine() ?: return Result.success()
        return try {
            val report = engine.drain()
            QueueRuntime.onAfterDrain?.invoke(report)
            if (report.retried > 0) Result.retry() else Result.success()
        } catch (error: Throwable) {
            // A cancelled worker is not a failed attempt: rethrowing lets
            // WorkManager stop the coroutine instead of scheduling a retry
            // (ANDROID-19).
            if (error is CancellationException) throw error
            if (runAttemptCount >= MAX_ATTEMPTS) Result.failure() else Result.retry()
        }
    }

    private companion object {
        const val MAX_ATTEMPTS = 10
    }
}

/**
 * Enqueues the unique drain work. `KEEP` collapses repeated triggers (every
 * enqueue would otherwise start a second worker).
 */
class SyncScheduler(private val context: Context) {

    fun schedule() {
        val request = OneTimeWorkRequestBuilder<QueueSyncWorker>()
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build(),
            )
            .setBackoffCriteria(
                androidx.work.BackoffPolicy.EXPONENTIAL,
                30,
                TimeUnit.SECONDS,
            )
            .build()

        WorkManager.getInstance(context).enqueueUniqueWork(
            WORK_NAME,
            ExistingWorkPolicy.KEEP,
            request,
        )
    }

    fun cancel() {
        WorkManager.getInstance(context).cancelUniqueWork(WORK_NAME)
    }

    companion object {
        const val WORK_NAME = "reqogniloom-queue-sync"
    }
}
