package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.CookieStorage
import dev.reqogniloom.android.core.network.StoredCookie
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * [CookieStorage] on top of the encrypted store: the httpOnly session cookies
 * (access, refresh, csrf) are persisted as one AES/GCM-encrypted JSON blob.
 */
class EncryptedCookieStorage(
    private val store: SecureKeyValueStore,
) : CookieStorage {

    private val json = Json { ignoreUnknownKeys = true }

    override fun load(): List<StoredCookie> {
        val raw = store.get(KEY) ?: return emptyList()
        return runCatching {
            json.decodeFromString(CookieEnvelope.serializer(), raw)
                .cookies
                .map { StoredCookie(url = it.url, header = it.header) }
        }.getOrDefault(emptyList())
    }

    override fun save(cookies: List<StoredCookie>) {
        val envelope = CookieEnvelope(
            cookies = cookies.map { CookieRecord(url = it.url, header = it.header) },
        )
        store.put(KEY, json.encodeToString(CookieEnvelope.serializer(), envelope))
    }

    override fun clear() {
        store.remove(KEY)
    }

    /**
     * The `csrftoken` cookie value, for the `X-CSRFToken` header. The **newest**
     * copy wins: after a refresh (or a rotation) the last stored value is the
     * one Django accepts (ANDROID-06).
     */
    fun csrfToken(): String? = load()
        .lastOrNull { it.header.startsWith("csrftoken=") }
        ?.header
        ?.removePrefix("csrftoken=")
        ?.substringBefore(';')
        ?.ifBlank { null }

    @Serializable
    private data class CookieEnvelope(val cookies: List<CookieRecord> = emptyList())

    @Serializable
    private data class CookieRecord(val url: String, val header: String)

    private companion object {
        const val KEY = "session.cookies"
    }
}

/** Server URL, selected workspace and the interview session to resume. */
class SettingsStore(private val store: SecureKeyValueStore) {

    var serverUrlRaw: String?
        get() = store.get(KEY_SERVER_URL)
        set(value) {
            if (value == null) store.remove(KEY_SERVER_URL) else store.put(KEY_SERVER_URL, value)
        }

    var workspaceId: String?
        get() = store.get(KEY_WORKSPACE_ID)
        set(value) {
            if (value == null) store.remove(KEY_WORKSPACE_ID) else store.put(KEY_WORKSPACE_ID, value)
        }

    var workspaceName: String?
        get() = store.get(KEY_WORKSPACE_NAME)
        set(value) {
            if (value == null) store.remove(KEY_WORKSPACE_NAME) else store.put(KEY_WORKSPACE_NAME, value)
        }

    /** Multi-kind interview session id (AC-6a: resume after an app restart). */
    var interviewSessionId: String?
        get() = store.get(KEY_INTERVIEW)
        set(value) {
            if (value == null) store.remove(KEY_INTERVIEW) else store.put(KEY_INTERVIEW, value)
        }

    /**
     * The last question the server asked. Kept locally so offline answers can be
     * written "zur letzten Frage" after a restart (AC-6b) — the app never
     * invents a question.
     */
    var interviewLastQuestion: String?
        get() = store.get(KEY_INTERVIEW_QUESTION)
        set(value) {
            if (value == null) {
                store.remove(KEY_INTERVIEW_QUESTION)
            } else {
                store.put(KEY_INTERVIEW_QUESTION, value)
            }
        }

    /** The signed-in username; used as the capture-key label (not a credential). */
    var username: String?
        get() = store.get(KEY_USERNAME)
        set(value) {
            if (value == null) store.remove(KEY_USERNAME) else store.put(KEY_USERNAME, value)
        }

    private companion object {
        const val KEY_SERVER_URL = "settings.server_url"
        const val KEY_WORKSPACE_ID = "settings.workspace_id"
        const val KEY_WORKSPACE_NAME = "settings.workspace_name"
        const val KEY_INTERVIEW = "settings.interview_session_id"
        const val KEY_INTERVIEW_QUESTION = "settings.interview_last_question"
        const val KEY_USERNAME = "settings.username"
    }
}
