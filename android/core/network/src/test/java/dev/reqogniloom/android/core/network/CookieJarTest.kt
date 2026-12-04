package dev.reqogniloom.android.core.network

import okhttp3.Cookie
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CookieJarTest {

    private val storage = FakeCookieStorage()
    private val jar = PersistentCookieJar(storage)
    private val origin = "https://reqlo.example.com/api/v1".toHttpUrl()

    @Test
    fun `a saved cookie is replayed for a matching path`() {
        jar.saveFromResponse(origin, listOf(cookie("reqogniloom_access=a; path=/api/v1")))

        val sent = jar.loadForRequest("https://reqlo.example.com/api/v1/workspaces/".toHttpUrl())

        assertEquals(listOf("reqogniloom_access"), sent.map { it.name })
    }

    @Test
    fun `a cookie for another path is not sent`() {
        jar.saveFromResponse(origin, listOf(cookie("reqogniloom_access=a; path=/other")))

        val sent = jar.loadForRequest("https://reqlo.example.com/api/v1/workspaces/".toHttpUrl())

        assertTrue(sent.isEmpty())
    }

    @Test
    fun `saving the same name twice replaces the value`() {
        jar.saveFromResponse(origin, listOf(cookie("reqogniloom_access=old; path=/api/v1")))
        jar.saveFromResponse(origin, listOf(cookie("reqogniloom_access=new; path=/api/v1")))

        val sent = jar.loadForRequest(origin)
        assertEquals(1, sent.size)
        assertEquals("new", sent.single().value)
    }

    /**
     * ANDROID-06: login and refresh set the same cookies from different paths.
     * Identity is (name, domain, path), so the refresh must *replace* the login
     * cookie instead of adding a second copy.
     */
    @Test
    fun `a refresh replaces the login cookie instead of duplicating it`() {
        val login = "https://reqlo.example.com/api/v1/auth/login/".toHttpUrl()
        val refresh = "https://reqlo.example.com/api/v1/auth/refresh/".toHttpUrl()

        jar.saveFromResponse(login, listOf(cookie("reqogniloom_access=login; path=/api/v1")))
        jar.saveFromResponse(refresh, listOf(cookie("reqogniloom_access=refresh; path=/api/v1")))

        val sent = jar.loadForRequest(origin)
        assertEquals(1, sent.size)
        assertEquals("refresh", sent.single().value)
    }

    /**
     * A server-side delete (expired `Set-Cookie` on refresh) must remove the
     * cookie even though it was stored under another path (ANDROID-06).
     */
    @Test
    fun `an expired cookie removes the copy from another request path`() {
        val login = "https://reqlo.example.com/api/v1/auth/login/".toHttpUrl()
        val refresh = "https://reqlo.example.com/api/v1/auth/refresh/".toHttpUrl()

        jar.saveFromResponse(login, listOf(cookie("reqogniloom_access=a; path=/api/v1")))
        assertTrue(jar.hasSessionCookies())

        jar.saveFromResponse(
            refresh,
            listOf(
                cookie(
                    "reqogniloom_access=; path=/api/v1; " +
                        "expires=Thu, 01 Jan 1970 00:00:00 GMT",
                ),
            ),
        )

        assertFalse(jar.hasSessionCookies())
        assertTrue(jar.loadForRequest(origin).isEmpty())
    }

    @Test
    fun `an expired cookie is not replayed`() {
        jar.saveFromResponse(
            origin,
            listOf(cookie("reqogniloom_access=dead; path=/api/v1; expires=Thu, 01 Jan 1970 00:00:00 GMT")),
        )

        assertTrue(jar.loadForRequest(origin).isEmpty())
    }

    @Test
    fun `clear drops the session and hasSessionCookies reports it`() {
        assertFalse(jar.hasSessionCookies())

        jar.saveFromResponse(origin, listOf(cookie("reqogniloom_refresh=r; path=/api/v1")))
        assertTrue(jar.hasSessionCookies())

        jar.clear()
        assertFalse(jar.hasSessionCookies())
        assertTrue(jar.loadForRequest(origin).isEmpty())
    }

    private fun cookie(header: String): Cookie = Cookie.parse(origin, header)!!
}

private class FakeCookieStorage : CookieStorage {
    private var rows: List<StoredCookie> = emptyList()

    override fun load(): List<StoredCookie> = rows

    override fun save(cookies: List<StoredCookie>) {
        rows = cookies
    }

    override fun clear() {
        rows = emptyList()
    }
}
