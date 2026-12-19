package dev.reqogniloom.android.core.auth

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HostBindingTest {

    private val store = HostBindingStore(InMemorySecureStore())

    @Test
    fun `first contact binds host and fingerprint`() {
        assertEquals(BindingDecision.Unbound, HostBindingPolicy.evaluate(null, "a", "f1"))

        store.observe("a.example.com", "f1")

        assertEquals(HostBinding("a.example.com", "f1"), store.current())
        assertFalse(store.isBlocked())
    }

    @Test
    fun `same host and fingerprint stays unblocked`() {
        store.observe("a.example.com", "f1")
        store.observe("a.example.com", "f1")

        assertFalse(store.isBlocked())
        assertNull(store.pending())
    }

    @Test
    fun `a changed certificate fingerprint blocks until confirmed`() {
        store.observe("a.example.com", "f1")

        store.observe("a.example.com", "f2")

        assertTrue(store.isBlocked())
        assertEquals("f2", store.pending()?.fingerprintSha256)
        // The old binding is still what a reject would keep.
        assertEquals("f1", store.current()?.fingerprintSha256)

        store.confirm()

        assertFalse(store.isBlocked())
        assertEquals("f2", store.current()?.fingerprintSha256)
    }

    @Test
    fun `a changed host is a host change, not a silent rebind`() {
        store.observe("a.example.com", "f1")

        store.observe("b.example.com", "f1")

        assertTrue(store.isBlocked())
        assertEquals("b.example.com", store.pending()?.host)
        assertEquals("a.example.com", store.current()?.host)
    }

    @Test
    fun `rejecting the pending change keeps the old binding`() {
        store.observe("a.example.com", "f1")
        store.observe("a.example.com", "f2")

        store.rejectPending()

        assertFalse(store.isBlocked())
        assertEquals("f1", store.current()?.fingerprintSha256)
    }

    @Test
    fun `an unreported fingerprint never blocks`() {
        store.observe("a.example.com", "f1")

        store.observe("a.example.com", null)

        assertFalse(store.isBlocked())
    }

    @Test
    fun `the gate refuses traffic while blocked`() {
        val gate = BoundHostGate(store)
        val url = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").build()
        assertTrue(gate.isAllowed(url))

        store.observe("a.example.com", "f1")
        store.observe("a.example.com", "f2")

        assertFalse(gate.isAllowed(url))
    }

    /** ANDROID-04: the gate has to look at the URL it is asked about. */
    @Test
    fun `the gate refuses a foreign host`() {
        val gate = BoundHostGate(store)
        store.observe("a.example.com", "f1", port = 443, scheme = "https")

        val bound = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").build()
        val foreign = okhttp3.HttpUrl.Builder().scheme("https").host("b.example.com").build()

        assertTrue(gate.isAllowed(bound))
        assertFalse(gate.isAllowed(foreign))
    }

    @Test
    fun `the gate compares the host case-insensitively`() {
        val gate = BoundHostGate(store)
        store.observe("A.Example.com", "f1", port = 443, scheme = "https")

        val lower = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").build()

        assertTrue(gate.isAllowed(lower))
    }

    @Test
    fun `the gate refuses another port or scheme on the same host`() {
        val gate = BoundHostGate(store)
        store.observe("a.example.com", "f1", port = 443, scheme = "https")

        val otherPort = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").port(8443)
            .build()
        val plainHttp = okhttp3.HttpUrl.Builder().scheme("http").host("a.example.com").port(443)
            .build()

        assertFalse(gate.isAllowed(otherPort))
        assertFalse(gate.isAllowed(plainHttp))
    }

    /**
     * H-14: entries that exist but cannot be decrypted any more (invalidated
     * Keystore key) must never read as "nothing bound yet".
     */
    @Test
    fun `an unreadable binding refuses every host instead of allowing them`() {
        val backing = UnreadableSecureStore()
        backing.seedUnreadable("host_binding.host", "a.example.com")
        val gate = BoundHostGate(HostBindingStore(backing))

        val bound = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").build()
        val foreign = okhttp3.HttpUrl.Builder().scheme("https").host("evil.example.com").build()

        // Before the fix the decrypt failure read as "unbound" -> true for every host.
        assertFalse(gate.isAllowed(bound))
        assertFalse(gate.isAllowed(foreign))
    }

    @Test
    fun `an unreadable blocked flag also refuses traffic`() {
        val backing = UnreadableSecureStore()
        backing.seedUnreadable("host_binding.blocked", "1")
        val gate = BoundHostGate(HostBindingStore(backing))

        val url = okhttp3.HttpUrl.Builder().scheme("https").host("a.example.com").build()

        assertFalse(gate.isAllowed(url))
    }

    @Test
    fun `observe on an unreadable store blocks instead of silently rebinding`() {
        val backing = UnreadableSecureStore()
        backing.seedUnreadable("host_binding.host", "a.example.com")
        val store = HostBindingStore(backing)

        store.observe("evil.example.com", "f1")

        assertTrue(store.isBlocked())
        assertEquals("evil.example.com", store.pending()?.host)

        // Confirmation is the explicit recovery path; afterwards the new binding is readable.
        store.confirm()

        assertFalse(store.isBlocked())
        assertEquals("evil.example.com", store.current()?.host)
    }

    /**
     * A store whose old entries exist but cannot be decrypted any more. New
     * writes encrypt with the current key and are readable again -- exactly how
     * an invalidated Keystore key behaves on a device.
     */
    private class UnreadableSecureStore : SecureKeyValueStore {
        private val values = mutableMapOf<String, String>()
        private val readable = mutableSetOf<String>()

        /** A value written with an older (now invalid) key. */
        fun seedUnreadable(key: String, value: String) {
            values[key] = value
            readable -= key
        }

        override fun get(key: String): String? = values[key]

        override fun getStrict(key: String): String? {
            val value = values[key] ?: return null
            if (key !in readable) {
                throw SecureStoreUnreadableException(key, IllegalStateException("old key"))
            }
            return value
        }

        override fun put(key: String, value: String) {
            values[key] = value
            readable += key
        }

        override fun remove(key: String) {
            values.remove(key)
            readable -= key
        }

        override fun clear() {
            values.clear()
            readable.clear()
        }
    }
}
