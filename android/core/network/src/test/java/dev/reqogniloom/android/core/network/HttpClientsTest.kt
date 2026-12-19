package dev.reqogniloom.android.core.network

import org.junit.Assert.assertTrue
import org.junit.Test

/** H-210: the fingerprint observation is part of every client, not an option. */
class HttpClientsTest {

    private val storage = object : CookieStorage {
        private var cookies: List<StoredCookie> = emptyList()

        override fun load(): List<StoredCookie> = cookies

        override fun save(cookies: List<StoredCookie>) {
            this.cookies = cookies
        }

        override fun clear() {
            cookies = emptyList()
        }
    }

    @Test
    fun `both clients observe the peer certificate`() {
        val sink = FingerprintSink { _, _ -> }

        val user = HttpClients.userClient(
            cookieJar = PersistentCookieJar(storage),
            csrf = CsrfTokenProvider { null },
            hostGate = HostGate { true },
            fingerprints = sink,
        )
        val capture = HttpClients.captureClient(
            apiKey = { null },
            hostGate = HostGate { true },
            fingerprints = sink,
        )

        assertTrue(user.interceptors.any { it is FingerprintInterceptor })
        assertTrue(capture.interceptors.any { it is FingerprintInterceptor })
    }
}
