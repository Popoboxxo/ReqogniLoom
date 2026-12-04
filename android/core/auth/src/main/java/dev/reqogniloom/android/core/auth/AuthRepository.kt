package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.IdentityResponse
import dev.reqogniloom.android.core.network.PersistentCookieJar
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

sealed interface SessionState {
    /** Not decided yet (app start, bootstrap running). */
    data object Unknown : SessionState

    data object LoggedOut : SessionState

    data class LoggedIn(val identity: IdentityResponse?) : SessionState
}

/** What a password login produced: a session, or the second step (ANDROID-02). */
sealed interface LoginOutcome {
    data object LoggedIn : LoginOutcome

    /**
     * The password was accepted but the server withheld the session: it answered
     * `mfa_required` (redeem [challenge] with a code) or
     * `mfa_enrollment_required` (an authenticator must be enrolled first, which
     * is a web/authenticator-app task).
     */
    data class SecondFactorRequired(
        val challenge: String,
        val methods: List<String> = emptyList(),
        val enrollment: Boolean = false,
    ) : LoginOutcome
}

/** Outcome of [AuthRepository.logout] — the UI has to show this (AC-11). */
data class LogoutOutcome(
    /** The capture key is gone server-side (or already was). */
    val captureKeyRevoked: Boolean = false,
    /** The revoke failed: the key is still valid **and still stored locally**. */
    val captureKeyRetained: Boolean = false,
    val revokeFailure: ApiFailure? = null,
    val logoutFailure: ApiFailure? = null,
)

/**
 * Owns the human session (plan P1.3 / P1.2).
 *
 * There is intentionally **no** token field here: the JWTs live in the httpOnly
 * cookies persisted by [PersistentCookieJar] (see its docstring for why).
 * "Refresh once, then log out" is enforced in [refresh] plus
 * [AuthenticatedCaller] — a call is retried at most once.
 */
class AuthRepository(
    private val api: ReqogniLoomApi,
    private val cookieJar: PersistentCookieJar,
    private val captureKeys: CaptureKeyStore,
    /** Local wipe hook (queue + transcripts); the app layer owns the queue. */
    private val onWipeLocalData: suspend (reason: String) -> Unit = {},
) {

    private val _session = MutableStateFlow<SessionState>(SessionState.Unknown)
    val session: StateFlow<SessionState> = _session.asStateFlow()

    private val refreshMutex = Mutex()

    /** Restores the session after a process restart (AC-6a prerequisite). */
    suspend fun bootstrap() {
        when (val me = api.me()) {
            is ApiResult.Success -> _session.value = SessionState.LoggedIn(me.value)
            is ApiResult.Failure -> {
                val recovered = me.error.kind == FailureKind.UNAUTHORIZED && refresh()
                val retried = if (recovered) api.me() else null
                _session.value = when {
                    retried is ApiResult.Success -> SessionState.LoggedIn(retried.value)
                    // Offline start with a stored session: keep the user in the app
                    // so the queue and the local reading work instead of showing a
                    // login screen that cannot succeed (P1.5).
                    me.error.kind in OFFLINE_KINDS && cookieJar.hasSessionCookies() ->
                        SessionState.LoggedIn(null)

                    else -> SessionState.LoggedOut
                }
            }
        }
    }

    /**
     * Password login. A 2xx is **not** enough: an MFA account gets an
     * `mfa_*` body without cookie or token, so only a response without a
     * second-factor marker becomes [SessionState.LoggedIn] (ANDROID-02).
     */
    suspend fun login(username: String, password: String): ApiResult<LoginOutcome> =
        when (val result = api.login(username, password)) {
            is ApiResult.Failure -> {
                _session.value = SessionState.LoggedOut
                result
            }

            is ApiResult.Success -> {
                val body = result.value
                val challenge = body.mfaChallenge
                when {
                    body.secondFactorRequired && challenge != null -> {
                        // No session exists: staying LoggedOut is the honest state
                        // and keeps the root navigator on the login screen.
                        _session.value = SessionState.LoggedOut
                        ApiResult.Success(
                            LoginOutcome.SecondFactorRequired(
                                challenge = challenge,
                                methods = body.methods,
                                enrollment = body.mfaEnrollmentRequired,
                            ),
                        )
                    }

                    body.secondFactorRequired -> {
                        // mfa_* without a challenge: never invent a session.
                        _session.value = SessionState.LoggedOut
                        ApiResult.Failure(
                            ApiFailure(FailureKind.MALFORMED, message = "mfa_challenge missing"),
                        )
                    }

                    body.user == null -> {
                        // A body that is neither an identity nor a challenge cannot
                        // authenticate anyone (the DTO has defaults, so decoding
                        // alone does not prove a session — ANDROID-02).
                        _session.value = SessionState.LoggedOut
                        ApiResult.Failure(
                            ApiFailure(FailureKind.MALFORMED, message = "login body without user"),
                        )
                    }

                    else -> {
                        _session.value = SessionState.LoggedIn(body.identity())
                        ApiResult.Success(LoginOutcome.LoggedIn)
                    }
                }
            }
        }

    /** Second step of the two-step login; only this may turn an MFA login into a session. */
    suspend fun completeMfa(
        challenge: String,
        code: String? = null,
        recoveryCode: String? = null,
    ): ApiResult<Unit> = when (val result = api.loginMfa(challenge, code, recoveryCode)) {
        is ApiResult.Success -> {
            _session.value = SessionState.LoggedIn(result.value)
            ApiResult.Success(Unit)
        }

        is ApiResult.Failure -> {
            _session.value = SessionState.LoggedOut
            result
        }
    }

    /**
     * One refresh attempt; concurrent callers share it. Returns `false` when the
     * session is gone, in which case the state drops to [SessionState.LoggedOut].
     */
    suspend fun refresh(): Boolean = refreshMutex.withLock {
        when (val result = api.refresh()) {
            is ApiResult.Success -> {
                _session.value = SessionState.LoggedIn(result.value)
                true
            }
            is ApiResult.Failure -> {
                if (result.error.kind == FailureKind.UNAUTHORIZED) {
                    _session.value = SessionState.LoggedOut
                }
                false
            }
        }
    }

    /**
     * Local logout (AC-11): revoke the capture key while the human session still
     * exists, end the server session, then drop every local credential and wipe
     * the queue. The local wipe runs even when a server call fails — a stolen
     * device must not keep readable data because the network was down.
     *
     * The revoke goes through [AuthenticatedCaller]: after the access-token TTL
     * (1 h) a bare `DELETE /api-keys/{id}/` answers 401 and the 90-day agent key
     * would survive server-side while the app forgets it (ANDROID-01). When the
     * revoke still fails, the key is **kept locally** so a retry remains possible
     * and [LogoutOutcome] tells the UI.
     */
    suspend fun logout(): LogoutOutcome {
        val credential = captureKeys.load()
        var revoked = false
        var retained = false
        var revokeFailure: ApiFailure? = null

        if (credential != null) {
            if (credential.isExpired()) {
                // Dead server-side already; nothing to revoke, nothing to keep.
                captureKeys.clear()
                revoked = true
            } else {
                val result = AuthenticatedCaller { refresh() }
                    .call { api.revokeApiKey(credential.keyId) }
                when (result) {
                    is ApiResult.Success -> {
                        captureKeys.clear()
                        revoked = true
                    }

                    is ApiResult.Failure -> {
                        if (result.error.kind == FailureKind.NOT_FOUND) {
                            // Already gone on the server: no reason to keep it.
                            captureKeys.clear()
                            revoked = true
                        } else {
                            retained = true
                            revokeFailure = result.error
                        }
                    }
                }
            }
        }

        val serverResult = api.logout()

        cookieJar.clear()
        _session.value = SessionState.LoggedOut
        onWipeLocalData("logout")
        return LogoutOutcome(
            captureKeyRevoked = revoked,
            captureKeyRetained = retained,
            revokeFailure = revokeFailure,
            logoutFailure = (serverResult as? ApiResult.Failure)?.error,
        )
    }

    private companion object {
        val OFFLINE_KINDS = setOf(
            FailureKind.NETWORK,
            FailureKind.TIMEOUT,
            FailureKind.SERVER,
        )
    }
}

/**
 * Retries a call exactly once after a successful refresh. Used by the feature
 * repositories so the rule lives in one place (plan P1.3, step 3).
 */
class AuthenticatedCaller(
    private val refresh: suspend () -> Boolean,
) {
    suspend fun <T> call(block: suspend () -> ApiResult<T>): ApiResult<T> {
        val first = block()
        if (first is ApiResult.Failure && first.error.kind == FailureKind.UNAUTHORIZED) {
            if (refresh()) return block()
        }
        return first
    }
}
