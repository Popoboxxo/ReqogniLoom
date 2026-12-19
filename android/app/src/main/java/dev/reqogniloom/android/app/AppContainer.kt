package dev.reqogniloom.android.app

import android.content.Context
import android.util.Base64
import dev.reqogniloom.android.core.auth.AuthRepository
import dev.reqogniloom.android.core.auth.AuthenticatedCaller
import dev.reqogniloom.android.core.auth.BoundHostGate
import dev.reqogniloom.android.core.auth.CaptureKeyEnroller
import dev.reqogniloom.android.core.auth.CaptureKeyStore
import dev.reqogniloom.android.core.auth.EncryptedCookieStorage
import dev.reqogniloom.android.core.auth.EncryptedPreferenceStore
import dev.reqogniloom.android.core.auth.HostBindingStore
import dev.reqogniloom.android.core.auth.KeystoreSecretCipher
import dev.reqogniloom.android.core.auth.LogoutOutcome
import dev.reqogniloom.android.core.auth.SecureKeyValueStore
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiClient
import dev.reqogniloom.android.core.network.CsrfTokenProvider
import dev.reqogniloom.android.core.network.FingerprintSink
import dev.reqogniloom.android.core.network.HttpClients
import dev.reqogniloom.android.core.network.KtorClientFactory
import dev.reqogniloom.android.core.network.PersistentCookieJar
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.network.ServerUrl
import dev.reqogniloom.android.core.network.UserFacingText
import dev.reqogniloom.android.core.queue.QueueDatabaseFactory
import dev.reqogniloom.android.core.queue.QueueEngine
import dev.reqogniloom.android.core.queue.RoomQueueStore
import dev.reqogniloom.android.core.queue.SyncScheduler
import dev.reqogniloom.android.core.speech.SpeechTranscriber
import dev.reqogniloom.android.core.speech.OnDeviceSpeechTranscriber
import dev.reqogniloom.android.feature.capture.CaptureRepository
import dev.reqogniloom.android.feature.interview.InterviewRepository
import dev.reqogniloom.android.feature.search.SearchRepository
import java.security.SecureRandom

/**
 * Manual dependency graph (no Hilt: one graph, no generated code, nothing to
 * annotate). Everything expensive is `by lazy` so app start only touches the
 * Keystore + preferences.
 */
class AppContainer(private val context: Context) {

    private val preferences = context.getSharedPreferences("reqogniloom.secure", Context.MODE_PRIVATE)
    private val secure: SecureKeyValueStore =
        EncryptedPreferenceStore(preferences, KeystoreSecretCipher())

    val settings = SettingsStore(secure)
    private val cookieStorage = EncryptedCookieStorage(secure)
    private val cookieJar = PersistentCookieJar(cookieStorage)
    val hostBindings = HostBindingStore(secure)
    private val captureKeys = CaptureKeyStore(secure)

    @Volatile
    var serverUrl: ServerUrl? = settings.serverUrlRaw?.let { ServerUrl.parse(it).getOrNull() }
        private set

    /**
     * Set when the local queue had to be recreated (lost passphrase / corrupt
     * file) or when a logout could not revoke the capture key. Both are shown
     * once at the next screen that can explain them (ANDROID-01/-14).
     */
    @Volatile
    var lastLogoutWarning: String? = null
        private set

    /** Reads and clears the one-shot logout warning (shown on the login screen). */
    fun takeLogoutWarning(): String? {
        val warning = lastLogoutWarning
        lastLogoutWarning = null
        return warning
    }

    @Volatile
    var queueOpenWarning: String? = null
        private set

    /**
     * A new server means a new session, a new binding **and** no capture key or
     * queue: the 90-day agent key is fenced to the old server's workspace, and
     * queued rows carry its `workspaceId`. Both are dropped, so a typo can never
     * carry the old credential (or the old workspace's notes) to another host
     * (ANDROID-12).
     */
    suspend fun setServerUrl(url: ServerUrl) {
        serverUrl = url
        settings.serverUrlRaw = url.value
        cookieJar.clear()
        captureKeys.clear()
        hostBindings.reset()
        settings.workspaceId = null
        settings.workspaceName = null
        settings.interviewSessionId = null
        settings.interviewLastQuestion = null
        runCatching { queueEngine.clear() }
    }

    /** One TOFU sink for both clients: the capture key must see the same binding. */
    private val fingerprintSink = FingerprintSink { url, fingerprint ->
        hostBindings.observe(url.host, fingerprint, url.port, url.scheme)
    }

    private val userHttp = HttpClients.userClient(
        cookieJar = cookieJar,
        csrf = CsrfTokenProvider { cookieStorage.csrfToken() },
        hostGate = BoundHostGate(hostBindings),
        fingerprints = fingerprintSink,
    )

    private val captureHttp = HttpClients.captureClient(
        apiKey = { captureKeys.load()?.plaintext },
        hostGate = BoundHostGate(hostBindings),
        // The capture key is the stronger credential; it gets the same TOFU
        // observation as the human session (ANDROID-05).
        fingerprints = fingerprintSink,
    )

    val api = ReqogniLoomApi(
        user = ApiClient({ serverUrl }, KtorClientFactory.create(userHttp)),
        capture = ApiClient({ serverUrl }, KtorClientFactory.create(captureHttp)),
    )

    val auth = AuthRepository(
        api = api,
        cookieJar = cookieJar,
        captureKeys = captureKeys,
        onWipeLocalData = { queueEngine.clear() },
    )

    private val caller = AuthenticatedCaller { auth.refresh() }

    val syncScheduler = SyncScheduler(context)

    /**
     * Opening the queue is the one place that can hit an unreadable SQLCipher
     * file (lost passphrase, corrupt DB). A crash on every launch is worse than
     * recreating an empty queue, so the file is replaced and
     * [queueOpenWarning] explains the (unsent) loss (ANDROID-14).
     *
     * A **lost passphrase** is not an unreadable file: [openQueueDatabase]
     * deliberately lets that error escape instead of deleting the queue.
     */
    private val queueDatabase by lazy {
        openQueueDatabase(
            passphrase = ::queuePassphrase,
            open = { passphrase -> QueueDatabaseFactory.open(context, passphrase) },
            deleteDatabase = { context.deleteDatabase(QueueDatabaseFactory.DATABASE_NAME) },
            onRecreated = {
                queueOpenWarning =
                    "Die lokale Warteschlange war nicht lesbar und wurde zurückgesetzt. " +
                        "Bereits gespeicherte Notizen sind verloren."
            },
        )
    }

    private val queueStore by lazy { RoomQueueStore(queueDatabase.queueDao()) }

    val queueEngine: QueueEngine by lazy {
        QueueEngine(
            store = queueStore,
            sender = ApiQueueSender(api, settings, captureKeys),
            preparer = CapturePreparer(),
        )
    }

    private val enroller by lazy { CaptureKeyEnroller(api, captureKeys) }

    val captureRepository: CaptureRepository by lazy {
        CaptureRepository(
            api = api,
            enroller = enroller,
            queue = queueEngine,
            settings = settings,
            onQueueChanged = { syncScheduler.schedule() },
        )
    }

    val interviewRepository: InterviewRepository by lazy {
        InterviewRepository(
            api = api,
            caller = caller,
            queue = queueEngine,
            settings = settings,
            onQueueChanged = { syncScheduler.schedule() },
        )
    }

    val searchRepository: SearchRepository by lazy {
        SearchRepository(api = api, caller = caller, settings = settings)
    }

    val transcriber: SpeechTranscriber = OnDeviceSpeechTranscriber(context)

    // Car surface wiring (feature:car). Lazy providers keep the queue closed at
    // app start; the car module never touches repositories directly.
    val carVoiceInput: dev.reqogniloom.android.feature.car.CarVoiceInput =
        TranscriberCarVoiceInput(transcriber)

    val carCaptureGateway: dev.reqogniloom.android.feature.car.CarCaptureGateway =
        RepositoryCarCaptureGateway { captureRepository }

    val carInterviewGateway: dev.reqogniloom.android.feature.car.CarInterviewGateway =
        RepositoryCarInterviewGateway(
            repository = { interviewRepository },
            workspaceId = { settings.workspaceId },
        )

    /** Starts a drain pass if the connection is back. */
    fun scheduleSync() = syncScheduler.schedule()

    // -- settings-screen pass-throughs (no feature module owns them) ---------

    suspend fun workspaces(): dev.reqogniloom.android.core.network.ApiResult<List<dev.reqogniloom.android.core.network.WorkspaceDto>> =
        caller.call { api.workspaces() }

    suspend fun enrollCaptureKey(
        workspaceId: String,
        userLabel: String,
    ): dev.reqogniloom.android.core.network.ApiResult<dev.reqogniloom.android.core.auth.CaptureCredential> =
        enroller.enroll(workspaceId = workspaceId, userLabel = userLabel)

    suspend fun revokeCaptureKey() = enroller.revoke()

    fun captureCredential(): dev.reqogniloom.android.core.auth.CaptureCredential? = enroller.current()

    fun captureKeyExpired(): Boolean = enroller.isExpired()

    fun pendingHostChange(): dev.reqogniloom.android.core.auth.HostBinding? = hostBindings.pending()

    fun confirmHostChange() {
        hostBindings.confirm()
    }

    fun rejectHostChange() {
        hostBindings.rejectPending()
    }

    suspend fun logout(): LogoutOutcome {
        syncScheduler.cancel()
        val outcome = auth.logout()
        settings.workspaceId = null
        settings.workspaceName = null
        settings.interviewSessionId = null
        settings.interviewLastQuestion = null
        lastLogoutWarning = if (outcome.captureKeyRetained) {
            "Abgemeldet. Der Capture-Schlüssel konnte nicht widerrufen werden" +
                (outcome.revokeFailure?.let { ": ${UserFacingText.messageFor(it)}" } ?: ".") +
                " Er bleibt lokal gespeichert; bei der nächsten Abmeldung wird der Widerruf " +
                "erneut versucht."
        } else {
            null
        }
        return outcome
    }

    /**
     * The queue passphrase lives in the Keystore-encrypted store. A missing
     * passphrase **while the database file exists** is a hard error — minting a
     * new one silently would orphan every queued note (ANDROID-14).
     */
    private fun queuePassphrase(): ByteArray {
        val key = "queue.passphrase"
        secure.get(key)?.let { return it.toByteArray(Charsets.UTF_8) }

        if (context.getDatabasePath(QueueDatabaseFactory.DATABASE_NAME).exists()) {
            error("Queue passphrase lost while the encrypted database exists")
        }

        val random = ByteArray(32).also { SecureRandom().nextBytes(it) }
        val encoded = Base64.encodeToString(random, Base64.NO_WRAP)
        secure.put(key, encoded)
        return encoded.toByteArray(Charsets.UTF_8)
    }
}

/**
 * Opens the encrypted queue and recreates the file only when opening it fails.
 *
 * [passphrase] is evaluated **before** the try on purpose: when the database
 * file exists but its passphrase is gone, [passphrase] raises the deliberate
 * hard error of ANDROID-14. Catching that together with a SQLCipher open
 * failure would swallow it, delete the queue and mint a new passphrase — the
 * exact silent loss the hard error exists to prevent. The same passphrase is
 * reused for the retry, so a corrupt file is reset without invalidating the
 * Keystore-held secret.
 */
internal fun <T> openQueueDatabase(
    passphrase: () -> ByteArray,
    open: (ByteArray) -> T,
    deleteDatabase: () -> Unit,
    onRecreated: () -> Unit,
): T {
    val secret = passphrase()
    return try {
        open(secret)
    } catch (unreadable: Exception) {
        onRecreated()
        deleteDatabase()
        open(secret)
    }
}
