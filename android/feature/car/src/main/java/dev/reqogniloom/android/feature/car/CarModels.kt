package dev.reqogniloom.android.feature.car

/** What the car surface asks the phone-side repositories to do. */
data class CarCaptureRequest(
    val text: String,
    /** `android_auto` on the car surface; the server uses it as provenance only. */
    val client: String = CLIENT_CAR,
    /** `car` or `assistant`. */
    val source: String = "car",
) {
    companion object {
        const val CLIENT_CAR = "android_auto"
        const val CLIENT_ASSISTANT = "android_auto"
    }
}

sealed interface CarCaptureResult {
    data class Saved(val created: Int, val note: String) : CarCaptureResult

    data class Queued(val pending: Int) : CarCaptureResult

    data class Rejected(val message: String) : CarCaptureResult
}

data class CarInterviewSnapshot(
    val question: String?,
    val buffered: Int,
    val limit: Int,
)

sealed interface CarTurnResult {
    data class Online(val question: String?, val buffered: Int) : CarTurnResult

    data class Buffered(val buffered: Int, val limit: Int) : CarTurnResult

    data class Failed(val message: String) : CarTurnResult
}

/**
 * The car module never touches the network directly: the app injects these
 * gateways (single source: the same repositories the phone screens use), so the
 * car surface cannot drift from the phone behaviour.
 */
interface CarCaptureGateway {
    suspend fun capture(request: CarCaptureRequest): CarCaptureResult
    suspend fun pending(): Int
}

interface CarInterviewGateway {
    suspend fun resume(): CarInterviewSnapshot?
    suspend fun answer(text: String): CarTurnResult
}

/** On-device speech input behind an interface (fake in tests, no network fallback). */
interface CarVoiceInput {
    suspend fun listen(): String?
}

/** Process-wide wiring, installed by the app's Application (no DI framework). */
object CarDependencies {

    @Volatile
    var capture: CarCaptureGateway? = null
        private set

    @Volatile
    var interview: CarInterviewGateway? = null
        private set

    @Volatile
    var voice: CarVoiceInput? = null
        private set

    @Volatile
    var restrictions: CarRestrictionProvider = AlwaysRestricted
        private set

    fun install(
        capture: CarCaptureGateway?,
        interview: CarInterviewGateway?,
        voice: CarVoiceInput?,
    ) {
        this.capture = capture
        this.interview = interview
        this.voice = voice
    }

    fun installRestrictions(provider: CarRestrictionProvider) {
        restrictions = provider
    }

    fun clear() {
        capture = null
        interview = null
        voice = null
        restrictions = AlwaysRestricted
    }

    fun isReady(): Boolean = capture != null && interview != null && voice != null
}
