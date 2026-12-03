package dev.reqogniloom.android.core.auth

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * The agent capture key (spec §4.1). It is used for `suggestions/capture/` and
 * nothing else; the server rejects acceptance from an agent principal.
 *
 * [toString] is redacted on purpose: this object ends up in a `data class`
 * graph that a future log statement could print.
 */
@Serializable
data class CaptureCredential(
    val keyId: String,
    val plaintext: String,
    val expiresAtMillis: Long,
    val workspaceId: String,
) {
    fun isExpired(nowMillis: Long = System.currentTimeMillis()): Boolean =
        expiresAtMillis <= nowMillis

    override fun toString(): String =
        "CaptureCredential(keyId=$keyId, workspaceId=$workspaceId, " +
            "expiresAtMillis=$expiresAtMillis, plaintext=<redacted>)"
}

class CaptureKeyStore(private val store: SecureKeyValueStore) {

    private val json = Json { ignoreUnknownKeys = true }

    fun load(): CaptureCredential? {
        val raw = store.get(KEY) ?: return null
        return runCatching {
            json.decodeFromString(CaptureCredential.serializer(), raw)
        }.getOrNull()
    }

    fun save(credential: CaptureCredential) {
        store.put(KEY, json.encodeToString(CaptureCredential.serializer(), credential))
    }

    fun clear() {
        store.remove(KEY)
    }

    private companion object {
        const val KEY = "capture.credential"
    }
}
