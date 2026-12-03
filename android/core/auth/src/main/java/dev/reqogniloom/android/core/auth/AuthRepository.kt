package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.IdentityResponse
import dev.reqogniloom.android.core.network.PersistentCookieJar
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.network.map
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

    suspend fun login(username: String, password: String): ApiResult<Unit> {
        val result = api.login(username, password)
        _session.value = when (result) {
            is ApiResult.Success -> SessionState.LoggedIn(result.value)
            is ApiResult.Failure -> SessionState.LoggedOut
        }
        return result.map { }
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
     */
    suspend fun logout(): ApiResult<Unit> {
        val credential = captureKeys.load()
        if (credential != null && !credential.isExpired()) {
            api.revokeApiKey(credential.keyId)
        }
        val serverResult = api.logout()

        cookieJar.clear()
        captureKeys.clear()
        _session.value = SessionState.LoggedOut
        onWipeLocalData("logout")
        return serverResult
    }

    /** Remote-revoke path: capture fell back to the local queue, ask for re-enrollment. */
    suspend fun handleCaptureRejected() {
        captureKeys.clear()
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
