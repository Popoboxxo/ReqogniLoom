package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.StoredCookie
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionStoreTest {

    @Test
    fun `cookie storage round-trips url and header`() {
        val backing = InMemorySecureStore()
        val storage = EncryptedCookieStorage(backing)

        storage.save(
            listOf(
                StoredCookie("https://reqlo.example.com/api/v1", "reqogniloom_access=a; path=/api/v1"),
                StoredCookie("https://reqlo.example.com/", "csrftoken=c; path=/"),
            ),
        )

        val loaded = storage.load()
        assertEquals(2, loaded.size)
        assertEquals("reqogniloom_access=a; path=/api/v1", loaded[0].header)

        storage.clear()
        assertTrue(storage.load().isEmpty())
    }

    @Test
    fun `csrfToken returns the newest copy`() {
        val backing = InMemorySecureStore()
        val storage = EncryptedCookieStorage(backing)
        storage.save(
            listOf(
                StoredCookie("https://reqlo.example.com/", "csrftoken=old; path=/"),
                StoredCookie("https://reqlo.example.com/", "csrftoken=new; path=/"),
            ),
        )

        // The oldest copy was sent on refresh and answered 403 — the newest wins
        // (ANDROID-06).
        assertEquals("new", storage.csrfToken())
    }

    @Test
    fun `a corrupt blob reads as empty instead of crashing the app start`() {
        val backing = InMemorySecureStore()
        backing.put("session.cookies", "{not json")
        val storage = EncryptedCookieStorage(backing)

        assertTrue(storage.load().isEmpty())
    }

    @Test
    fun `capture credential round-trips and never prints the key`() {
        val store = CaptureKeyStore(InMemorySecureStore())
        val credential = CaptureCredential(
            keyId = "key-1",
            plaintext = "reqlo_secret_value",
            expiresAtMillis = 2_000_000_000_000,
            workspaceId = "ws-1",
        )

        store.save(credential)
        val loaded = store.load()

        assertEquals(credential, loaded)
        val printed = loaded.toString()
        assertFalse(printed.contains("reqlo_secret_value"))
        assertTrue(printed.contains("<redacted>"))
    }

    @Test
    fun `an expired credential is reported as expired`() {
        val credential = CaptureCredential("k", "reqlo_x", expiresAtMillis = 1_000, workspaceId = "w")

        assertTrue(credential.isExpired(nowMillis = 1_001))
        assertFalse(credential.isExpired(nowMillis = 999))
    }

    @Test
    fun `settings keep the selected workspace and interview session`() {
        val settings = SettingsStore(InMemorySecureStore())

        settings.workspaceId = "ws-1"
        settings.workspaceName = "Portal"
        settings.interviewSessionId = "iv-1"

        assertEquals("ws-1", settings.workspaceId)
        assertEquals("Portal", settings.workspaceName)
        assertEquals("iv-1", settings.interviewSessionId)

        settings.interviewSessionId = null
        assertNull(settings.interviewSessionId)
    }
}
