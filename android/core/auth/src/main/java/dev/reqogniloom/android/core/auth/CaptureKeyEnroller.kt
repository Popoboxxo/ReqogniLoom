package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.network.map
import java.time.Instant
import java.time.temporal.ChronoUnit

/**
 * Enrolment of the user-bound capture key (plan P2.2, spec §4.1).
 *
 * Rules enforced here:
 *  * created **only** through the human session (`api.createCaptureKey` uses
 *    the cookie client) — never with the capture key itself (F21);
 *  * `principal_type=agent` + `capture_enabled=true` + write scope, so the
 *    server refuses acceptance from this credential;
 *  * one workspace fence, short runtime, name carries the device label;
 *  * a viewer gets a 403 from the server (agent keys need a write scope) and the
 *    UI explains that instead of pretending capture works.
 */
class CaptureKeyEnroller(
    private val api: ReqogniLoomApi,
    private val store: CaptureKeyStore,
) {

    suspend fun enroll(
        workspaceId: String,
        userLabel: String,
        nowMillis: Long = System.currentTimeMillis(),
    ): ApiResult<CaptureCredential> {
        // Re-enrolment must not orphan the previous key: a workspace switch, an
        // expiry or a "set it up again" left a second 90-day agent key with
        // capture rights behind (ANDROID-11). Best effort — a failed revoke is
        // not a reason to block the new (working) key, and `logout()` reports
        // the ones that still exist.
        store.load()?.let { previous -> api.revokeApiKey(previous.keyId) }

        val expiresAt = Instant.ofEpochMilli(nowMillis)
            .plus(EXPIRY_DAYS, ChronoUnit.DAYS)
            .toString()

        val created = api.createCaptureKey(
            name = "android-capture-$userLabel",
            workspaceIds = listOf(workspaceId),
            expiresAtIso8601 = expiresAt,
            agentLabel = "ReqogniLoom Android ($userLabel)",
        )

        return created.map { dto ->
            val credential = CaptureCredential(
                keyId = dto.id,
                plaintext = dto.plaintext,
                expiresAtMillis = Instant.parse(expiresAt).toEpochMilli(),
                workspaceId = workspaceId,
            )
            store.save(credential)
            credential
        }
    }

    /**
     * Revokes the server-side key and forgets it locally. A failed revoke keeps
     * the credential so it can be retried (and so `logout()` still knows the
     * `keyId`); only a 404 means the key is gone for good (ANDROID-01).
     */
    suspend fun revoke(): ApiResult<Unit> {
        val credential = store.load() ?: return ApiResult.Success(Unit)
        val result = api.revokeApiKey(credential.keyId)
        val gone = result is ApiResult.Success ||
            (result is ApiResult.Failure && result.error.kind == FailureKind.NOT_FOUND)
        if (gone) store.clear()
        return result
    }

    /**
     * Forgets the key **without** a server call: the server already rejected it
     * (401 on the capture path), so there is nothing left to revoke and the app
     * must offer re-enrolment instead of retrying (ANDROID-03).
     */
    fun invalidateLocal() = store.clear()

    fun current(): CaptureCredential? = store.load()

    fun isExpired(nowMillis: Long = System.currentTimeMillis()): Boolean =
        store.load()?.isExpired(nowMillis) ?: true

    companion object {
        /** Spec §4.1: short runtime, re-enrolment is the expected path. */
        const val EXPIRY_DAYS = 90L
    }
}
