package dev.reqogniloom.android.core.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerUrlTest {

    @Test
    fun `https origin is accepted and canonicalised`() {
        val url = ServerUrl.parse("https://reqlo.example.com/").getOrThrow()

        assertEquals("https://reqlo.example.com", url.value)
        assertEquals("reqlo.example.com", url.host)
        assertFalse(url.insecureLoopback)
        assertEquals(
            "https://reqlo.example.com/api/v1/auth/login/",
            url.apiV1("auth/login/"),
        )
    }

    @Test
    fun `scheme-less input gets https`() {
        val url = ServerUrl.parse("reqlo.example.com").getOrThrow()

        assertEquals("https://reqlo.example.com", url.value)
    }

    @Test
    fun `plain http is refused for a public host`() {
        val result = ServerUrl.parse("http://reqlo.example.com")

        assertTrue(result.isFailure)
        assertTrue(result.exceptionOrNull()?.message.orEmpty().contains("https"))
    }

    @Test
    fun `plain http stays allowed for the emulator host and is flagged`() {
        val url = ServerUrl.parse("http://10.0.2.2:8001").getOrThrow()

        assertTrue(url.insecureLoopback)
        assertEquals("http://10.0.2.2:8001", url.value)
        assertEquals(
            "http://10.0.2.2:8001/api/v1/search/",
            url.apiV1("search/"),
        )
    }

    @Test
    fun `a reverse-proxy path prefix is kept`() {
        val url = ServerUrl.parse("https://example.com/reqlo/").getOrThrow()

        assertEquals("https://example.com/reqlo", url.value)
        assertEquals(
            "https://example.com/reqlo/api/v1/workspaces/",
            url.apiV1("workspaces/"),
        )
    }

    @Test
    fun `blank, garbage and credentials are rejected`() {
        assertTrue(ServerUrl.parse("   ").isFailure)
        assertTrue(ServerUrl.parse("not a url").isFailure)
        assertTrue(ServerUrl.parse("https://user:secret@example.com").isFailure)
        assertTrue(ServerUrl.parse("https://example.com?x=1").isFailure)
    }
}
