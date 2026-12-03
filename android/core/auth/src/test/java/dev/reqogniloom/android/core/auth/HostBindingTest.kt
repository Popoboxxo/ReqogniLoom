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
}
