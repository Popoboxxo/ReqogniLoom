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
     * A new server means a new session and a new binding: both are dropped, so
     * a typo can never carry the old cookies to another host.
     */
    fun setServerUrl(url: ServerUrl) {
        serverUrl = url
        settings.serverUrlRaw = url.value
        cookieJar.clear()
        hostBindings.reset()
    }

    private val userHttp = HttpClients.userClient(
        cookieJar = cookieJar,
        csrf = CsrfTokenProvider { cookieStorage.csrfToken() },
        hostGate = BoundHostGate(hostBindings),
        fingerprints = FingerprintSink { host, fingerprint ->
            hostBindings.observe(host, fingerprint)
        },
    )

    private val captureHttp = HttpClients.captureClient(
        apiKey = { captureKeys.load()?.plaintext },
        hostGate = BoundHostGate(hostBindings),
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

    private val queueDatabase by lazy { QueueDatabaseFactory.open(context, queuePassphrase()) }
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
            caller = caller,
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

    suspend fun logout() {
        syncScheduler.cancel()
        auth.logout()
        settings.workspaceId = null
        settings.workspaceName = null
        settings.interviewSessionId = null
        settings.interviewLastQuestion = null
    }

    private fun queuePassphrase(): ByteArray {
        val key = "queue.passphrase"
        secure.get(key)?.let { return it.toByteArray(Charsets.UTF_8) }

        val random = ByteArray(32).also { SecureRandom().nextBytes(it) }
        val encoded = Base64.encodeToString(random, Base64.NO_WRAP)
        secure.put(key, encoded)
        return encoded.toByteArray(Charsets.UTF_8)
    }
}
