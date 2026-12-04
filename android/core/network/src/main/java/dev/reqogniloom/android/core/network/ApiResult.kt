package dev.reqogniloom.android.core.network

/**
 * Result of one API call. Every transport error, HTTP status and server error
 * code is normalised into [ApiFailure] here — the single place that interprets
 * HTTP (plan P1.4: "Fehlermodell ist die einzige Stelle, die HTTP-Codes
 * interpretiert").
 */
sealed interface ApiResult<out T> {

    data class Success<T>(val value: T) : ApiResult<T>

    data class Failure(val error: ApiFailure) : ApiResult<Nothing>
}

/** What went wrong, at the granularity the UI needs to offer a next action. */
enum class FailureKind {
    /** No connection, DNS failure, connection reset. */
    NETWORK,

    /** The call exceeded the configured timeout. */
    TIMEOUT,

    /** TLS handshake failed (untrusted or broken certificate). */
    TLS,

    /**
     * The server host is not the bound host, or its certificate fingerprint
     * changed. Fail-closed: nothing is sent until the user confirms the change.
     */
    HOST_UNCONFIRMED,

    /** 401 — session expired and could not be refreshed. */
    UNAUTHORIZED,

    /** 401 `MFA_STEP_UP_REQUIRED*` — a second factor is due. */
    MFA_REQUIRED,

    /** 403. */
    FORBIDDEN,

    /** 404. */
    NOT_FOUND,

    /** 409 — e.g. `PRODUCER_CONTEXT_REQUIRED`, `CAPTURE_DISABLED`. */
    CONFLICT,

    /** 400 — request shape, unknown client label, invalid field. */
    VALIDATION,

    /** 429 — capture quota. */
    RATE_LIMITED,

    /** 5xx. */
    SERVER,

    /**
     * 3xx — the client never follows redirects (`followRedirects(false)`), so a
     * proxy/captive-portal answer must not read as "unknown error" (ANDROID-19).
     */
    REDIRECT,

    /** 2xx with a body this client cannot read. */
    MALFORMED,

    /** No server URL configured yet (first start, or after a reset). */
    NOT_CONFIGURED,

    UNKNOWN,
}

/**
 * One failure with everything needed to explain it.
 *
 * [code] is the server's machine code (e.g. `CAPTURE_DISABLED`) when the
 * response carried one; [message] stays the server's *untranslated* text and is
 * never rendered raw in the UI (plan P1.5) — [UserFacingText] owns the wording.
 */
data class ApiFailure(
    val kind: FailureKind,
    val httpStatus: Int? = null,
    val code: String? = null,
    val message: String? = null,
    val details: Map<String, String> = emptyMap(),
    val cause: Throwable? = null,
) {
    companion object {
        fun network(cause: Throwable? = null) = ApiFailure(FailureKind.NETWORK, cause = cause)
        fun timeout(cause: Throwable? = null) = ApiFailure(FailureKind.TIMEOUT, cause = cause)
        fun tls(cause: Throwable? = null) = ApiFailure(FailureKind.TLS, cause = cause)
        fun hostUnconfirmed(cause: Throwable? = null) =
            ApiFailure(FailureKind.HOST_UNCONFIRMED, cause = cause)
        fun malformed(cause: Throwable? = null) =
            ApiFailure(FailureKind.MALFORMED, cause = cause)
        fun unknown(cause: Throwable? = null) = ApiFailure(FailureKind.UNKNOWN, cause = cause)
    }
}

inline fun <T, R> ApiResult<T>.map(transform: (T) -> R): ApiResult<R> = when (this) {
    is ApiResult.Success -> ApiResult.Success(transform(value))
    is ApiResult.Failure -> this
}

inline fun <T, R> ApiResult<T>.flatMap(transform: (T) -> ApiResult<R>): ApiResult<R> = when (this) {
    is ApiResult.Success -> transform(value)
    is ApiResult.Failure -> this
}

fun <T> ApiResult<T>.valueOrNull(): T? = (this as? ApiResult.Success)?.value

fun <T> ApiResult<T>.failureOrNull(): ApiFailure? = (this as? ApiResult.Failure)?.error

/**
 * The only German wording the app uses for transport failures. Kept out of the
 * Compose layer so the same sentence is used by every screen and can be
 * asserted in a unit test (plan P1.5).
 */
object UserFacingText {

    fun messageFor(failure: ApiFailure): String = when (failure.kind) {
        FailureKind.NETWORK ->
            "Keine Verbindung. Die Notiz bleibt lokal gespeichert und wird später übertragen."
        FailureKind.TIMEOUT ->
            "Der Server antwortet nicht rechtzeitig. Bitte erneut versuchen."
        FailureKind.TLS ->
            "Die gesicherte Verbindung konnte nicht aufgebaut werden (Zertifikat)."
        FailureKind.HOST_UNCONFIRMED ->
            "Server oder Zertifikat haben sich geändert. Bitte den Host-Wechsel bestätigen."
        FailureKind.UNAUTHORIZED ->
            "Die Sitzung ist abgelaufen. Bitte erneut anmelden."
        FailureKind.MFA_REQUIRED -> when (failure.code) {
            "MFA_INVALID_CODE" ->
                "Der Code ist falsch oder abgelaufen. Bitte einen neuen Code eingeben."
            "MFA_CHALLENGE_INVALID" ->
                "Die Zwei-Faktor-Anmeldung ist abgelaufen. Bitte erneut mit Passwort anmelden."
            else ->
                "Für diese Aktion ist eine Zwei-Faktor-Bestätigung nötig. " +
                    "Bitte den Code aus der Authenticator-App eingeben."
        }
        FailureKind.FORBIDDEN ->
            "Dafür fehlt die Berechtigung. Schreibrechte im Workspace prüfen."
        FailureKind.NOT_FOUND ->
            "Nicht gefunden. Wurde der Eintrag zwischenzeitlich gelöscht?"
        FailureKind.CONFLICT -> when (failure.code) {
            "CAPTURE_DISABLED" ->
                "Capture ist in diesem Workspace ausgeschaltet. Im Web aktivieren."
            "PRODUCER_CONTEXT_REQUIRED" ->
                "Der Capture-Schlüssel fehlt oder wurde widerrufen. Bitte neu einrichten."
            "CAPTURE_RATE_LIMITED" ->
                "Das stündliche Capture-Budget ist erschöpft. Später erneut versuchen."
            else -> "Der Server hat den Vorgang abgelehnt. Eintrag bleibt zum Prüfen erhalten."
        }
        FailureKind.VALIDATION ->
            if (failure.details.keys.any { it.equals("client", ignoreCase = true) }) {
                // A stale server rejected the (valid) client label: point at the
                // real cause instead of suggesting a shorter text (E2E 2026-12-04).
                "Der Server akzeptiert das Client-Label nicht. App- und Server-Version prüfen."
            } else {
                "Die Eingabe wurde abgelehnt. Bitte kürzen oder korrigieren."
            }
        FailureKind.RATE_LIMITED ->
            if (failure.code == "CAPTURE_RATE_LIMITED") {
                "Das stündliche Capture-Budget ist erschöpft. Später erneut versuchen."
            } else {
                "Zu viele Anfragen. Bitte einen Moment warten."
            }
        FailureKind.SERVER ->
            "Der Server meldet einen Fehler. Bitte später erneut versuchen."
        FailureKind.REDIRECT ->
            "Der Server antwortet mit einer Umleitung. Bitte die Server-URL prüfen."
        FailureKind.MALFORMED ->
            "Die Antwort des Servers war unerwartet. Bitte App und Serverversion prüfen."
        FailureKind.NOT_CONFIGURED ->
            "Es ist noch kein Server eingerichtet. Bitte zuerst die Server-URL eintragen."
        FailureKind.UNKNOWN ->
            "Unbekannter Fehler. Bitte erneut versuchen."
    }

    /** The one action a screen should offer next to [messageFor]. */
    fun actionFor(failure: ApiFailure): String = when (failure.kind) {
        FailureKind.UNAUTHORIZED, FailureKind.MFA_REQUIRED -> "Anmelden"
        FailureKind.HOST_UNCONFIRMED -> "Host bestätigen"
        FailureKind.NOT_CONFIGURED, FailureKind.REDIRECT -> "Server einrichten"
        FailureKind.FORBIDDEN -> "Einstellungen"
        FailureKind.NETWORK, FailureKind.TIMEOUT, FailureKind.SERVER, FailureKind.RATE_LIMITED ->
            "Erneut versuchen"
        else -> "Zurück"
    }
}
