package dev.reqogniloom.android.core.network

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Wire-level contract tests against the shapes pinned in the spec (§3.1–3.4)
 * and the backend serializers. MockWebServer runs the real OkHttp engine, so
 * the cookie jar, the CSRF header and the API-key header are exercised too.
 */
class ApiContractTest {

    private lateinit var server: MockWebServer
    private lateinit var storage: InMemoryCookieStorage
    private lateinit var api: ReqogniLoomApi

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        storage = InMemoryCookieStorage()
        api = buildApi()
    }

    @After
    fun tearDown() {
        server.shutdown()
    }

    @Test
    fun `capture sends the capture key, the client label and the idempotency key`() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(200).setBody(
                """
                {"created":["2f6e6c1e-8a5f-4f0e-9f0a-1c2d3e4f5a6b"],
                 "skipped":{"duplicate":0,"filtered":0,"invalid":0,"redacted":0},
                 "request_id":"req-1"}
                """.trimIndent(),
            ),
        )

        val result = api.capture(
            CaptureRequest(
                workspaceId = "1f0c2a10-0000-4000-8000-000000000001",
                text = "Das System muss die Sitzung nach 30 Minuten beenden.",
                client = "android",
                idempotencyKey = "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
            ),
        )

        assertTrue(result is ApiResult.Success)
        val captured = (result as ApiResult.Success).value
        assertEquals(1, captured.created.size)
        assertEquals(0, captured.skipped.total)

        val request = server.takeRequest()
        assertEquals("POST", request.method)
        assertEquals("/api/v1/suggestions/capture/", request.path)
        assertEquals("reqlo-test-capture-key", request.getHeader("X-API-Key"))
        assertNull(request.getHeader("Cookie")) // no session on the capture path

        val body = Json.parseToJsonElement(request.body.readUtf8()).jsonObject
        assertEquals("android", body["client"]!!.jsonPrimitive.content)
        assertEquals(
            "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
            body["idempotency_key"]!!.jsonPrimitive.content,
        )
        assertEquals(
            "1f0c2a10-0000-4000-8000-000000000001",
            body["workspace_id"]!!.jsonPrimitive.content,
        )
    }

    @Test
    fun `login stores the session cookies and refresh re-sends them with the csrf header`() =
        runBlocking {
            server.enqueue(
                MockResponse().setResponseCode(200)
                    .addHeader("Set-Cookie", "reqogniloom_access=access-1; Path=/api/v1; HttpOnly")
                    .addHeader("Set-Cookie", "reqogniloom_refresh=refresh-1; Path=/api/v1; HttpOnly")
                    .addHeader("Set-Cookie", "csrftoken=csrf-1; Path=/")
                    .setBody("""{"user":{"id":"u-1","username":"alice"},"roles":["editor"]}"""),
            )
            val login = api.login("alice", "secret")
            assertTrue(login is ApiResult.Success)
            assertEquals("alice", (login as ApiResult.Success).value.user?.username)

            server.enqueue(
                MockResponse().setResponseCode(200)
                    .setBody("""{"user":{"id":"u-1"},"roles":["editor"]}"""),
            )
            val refreshed = api.refresh()
            assertTrue(refreshed is ApiResult.Success)

            val loginRequest = server.takeRequest()
            assertEquals("/api/v1/auth/login/", loginRequest.path)

            val refreshRequest = server.takeRequest()
            assertEquals("POST", refreshRequest.method)
            assertEquals("/api/v1/auth/refresh/", refreshRequest.path)
            assertEquals("csrf-1", refreshRequest.getHeader("X-CSRFToken"))
            val cookieHeader = refreshRequest.getHeader("Cookie").orEmpty()
            assertTrue(cookieHeader.contains("reqogniloom_refresh=refresh-1"))
            assertTrue(cookieHeader.contains("csrftoken=csrf-1"))
        }

    @Test
    fun `an mfa login body is not a session and the second step posts the challenge`() =
        runBlocking {
            server.enqueue(
                MockResponse().setResponseCode(200).setBody(
                    """{"mfa_required":true,"mfa_challenge":"signed-chal","methods":["totp"]}""",
                ),
            )

            val login = api.login("alice", "secret")
            assertTrue(login is ApiResult.Success)
            val body = (login as ApiResult.Success).value
            // 200 but no cookie and no user: the client must not treat this as a
            // session (ANDROID-02).
            assertTrue(body.secondFactorRequired)
            assertEquals("signed-chal", body.mfaChallenge)
            assertNull(body.user)
            assertNull(storage.load().firstOrNull { it.header.startsWith("reqogniloom_access=") })

            server.enqueue(
                MockResponse().setResponseCode(200)
                    .addHeader("Set-Cookie", "reqogniloom_access=access-2; Path=/api/v1; HttpOnly")
                    .setBody("""{"user":{"id":"u-1","username":"alice"}}"""),
            )
            val second = api.loginMfa("signed-chal", code = "123456")
            assertTrue(second is ApiResult.Success)
            assertEquals("alice", (second as ApiResult.Success).value.user?.username)

            server.takeRequest() // login
            val mfaRequest = server.takeRequest()
            assertEquals("/api/v1/auth/login/mfa/", mfaRequest.path)
            val mfaBody = Json.parseToJsonElement(mfaRequest.body.readUtf8()).jsonObject
            assertEquals("signed-chal", mfaBody["mfa_challenge"]!!.jsonPrimitive.content)
            assertEquals("123456", mfaBody["code"]!!.jsonPrimitive.content)
            assertNull("recovery_code must stay absent", mfaBody["recovery_code"])
        }

    @Test
    fun `a 409 is a typed conflict and never an exception`() = runBlocking {
        server.enqueue(
            MockResponse().setResponseCode(409).setBody(
                """{"error":{"code":"PRODUCER_CONTEXT_REQUIRED","message":"no key"}}""",
            ),
        )

        val result = api.capture(
            CaptureRequest(
                workspaceId = "1f0c2a10-0000-4000-8000-000000000001",
                text = "Notiz",
                client = "android",
            ),
        )

        assertTrue(result is ApiResult.Failure)
        val failure = (result as ApiResult.Failure).error
        assertEquals(FailureKind.CONFLICT, failure.kind)
        assertEquals("PRODUCER_CONTEXT_REQUIRED", failure.code)
    }

    @Test
    fun `search always asks for at most five hits`() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(200).setBody("""{"results":[]}"""))

        api.search("1f0c2a10-0000-4000-8000-000000000001", "Sitzung")

        val request = server.takeRequest()
        val url = request.requestUrl!!
        assertEquals("/api/v1/search/", url.encodedPath)
        assertEquals("5", url.queryParameter("limit"))
        assertEquals("Sitzung", url.queryParameter("q"))
    }

    private fun buildApi(): ReqogniLoomApi {
        val base = ServerUrl.parse(server.url("/").toString()).getOrThrow()
        val gate = HostGate { true }
        val jar = PersistentCookieJar(storage)

        val userHttp = HttpClients.userClient(
            cookieJar = jar,
            csrf = CsrfTokenProvider { storage.csrfToken() },
            hostGate = gate,
            fingerprints = FingerprintSink { _, _ -> },
        )
        val captureHttp = HttpClients.captureClient(
            apiKey = { "reqlo-test-capture-key" },
            hostGate = gate,
            fingerprints = FingerprintSink { _, _ -> },
        )
        return ReqogniLoomApi(
            user = ApiClient({ base }, KtorClientFactory.create(userHttp)),
            capture = ApiClient({ base }, KtorClientFactory.create(captureHttp)),
        )
    }
}

private class InMemoryCookieStorage : CookieStorage {
    private var cookies: List<StoredCookie> = emptyList()

    override fun load(): List<StoredCookie> = cookies

    override fun save(cookies: List<StoredCookie>) {
        this.cookies = cookies
    }

    override fun clear() {
        cookies = emptyList()
    }

    fun csrfToken(): String? = cookies.firstOrNull { it.header.startsWith("csrftoken=") }
        ?.header
        ?.substringAfter('=')
        ?.substringBefore(';')
}
