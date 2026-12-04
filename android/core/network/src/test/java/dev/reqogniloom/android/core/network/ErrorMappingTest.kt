package dev.reqogniloom.android.core.network

import java.net.SocketTimeoutException
import javax.net.ssl.SSLHandshakeException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ErrorMappingTest {

    @Test
    fun `capture disabled answers CONFLICT with the server code preserves`() {
        val failure = ErrorMapping.fromStatus(
            409,
            """{"error":{"code":"CAPTURE_DISABLED","message":"capture is off in this workspace"}}""",
        )

        assertEquals(FailureKind.CONFLICT, failure.kind)
        assertEquals("CAPTURE_DISABLED", failure.code)
        assertEquals(409, failure.httpStatus)
        assertEquals(
            "Capture ist in diesem Workspace ausgeschaltet. Im Web aktivieren.",
            UserFacingText.messageFor(failure),
        )
    }

    @Test
    fun `mfa step up is distinguished from a plain 401`() {
        val mfa = ErrorMapping.fromStatus(
            401,
            """{"error":{"code":"MFA_STEP_UP_REQUIRED_FOR_KEY","message":"mfa"}}""",
        )
        val plain = ErrorMapping.fromStatus(401, """{"error":"authentication_required"}""")

        assertEquals(FailureKind.MFA_REQUIRED, mfa.kind)
        assertEquals(FailureKind.UNAUTHORIZED, plain.kind)
        assertEquals("authentication_required", plain.code)
    }

    @Test
    fun `validation details are collected from an object`() {
        val failure = ErrorMapping.fromStatus(
            400,
            """{"error":{"code":"VALIDATION_ERROR","message":"bad","details":{"text":"too long"}}}""",
        )

        assertEquals(FailureKind.VALIDATION, failure.kind)
        assertEquals("too long", failure.details["text"])
    }

    @Test
    fun `a DRF detail body still maps by status`() {
        val failure = ErrorMapping.fromStatus(403, """{"detail":"CSRF Failed: missing"}""")

        assertEquals(FailureKind.FORBIDDEN, failure.kind)
        assertEquals("CSRF Failed: missing", failure.message)
        assertNull(failure.code)
    }

    @Test
    fun `an unreadable body keeps the status mapping`() {
        val failure = ErrorMapping.fromStatus(503, "<html>gateway</html>")

        assertEquals(FailureKind.SERVER, failure.kind)
        assertNull(failure.code)
    }

    @Test
    fun `a redirect is its own kind instead of unknown`() {
        // Redirects are never followed (HttpClients), so a proxy answer must not
        // read as "unknown error" (ANDROID-19).
        val failure = ErrorMapping.fromStatus(302, null)

        assertEquals(FailureKind.REDIRECT, failure.kind)
        assertTrue(UserFacingText.messageFor(failure).contains("Umleitung"))
    }

    @Test
    fun `transport exceptions map to the kinds the UI distinguishes`() {
        assertEquals(
            FailureKind.HOST_UNCONFIRMED,
            ErrorMapping.mapThrowable(HostNotConfirmedException("changed")).kind,
        )
        assertEquals(FailureKind.TIMEOUT, ErrorMapping.mapThrowable(SocketTimeoutException()).kind)
        assertEquals(FailureKind.TLS, ErrorMapping.mapThrowable(SSLHandshakeException("bad")).kind)
        assertEquals(FailureKind.NETWORK, ErrorMapping.mapThrowable(java.io.IOException()).kind)
    }

    @Test
    fun `a rejected client label is explained as a version mismatch`() {
        val failure = ErrorMapping.fromStatus(
            400,
            """{"error":{"code":"VALIDATION_ERROR","message":"bad","details":{"client":["\"android\" is not a valid choice."]}}}""",
        )

        assertEquals(FailureKind.VALIDATION, failure.kind)
        assertTrue(UserFacingText.messageFor(failure).contains("Client-Label"))
    }

    @Test
    fun `field details nested in a list are unwrapped by field name`() {
        // Exact shape of the capture endpoint's 400 (E2E 2026-12-04).
        val failure = ErrorMapping.fromStatus(
            400,
            """{"error":{"code":"VALIDATION_ERROR","message":"Invalid capture request.","details":[{"client":["\"android\" is not a valid choice."]}],"request_id":null}}""",
        )

        assertTrue(failure.details.containsKey("client"))
        assertTrue(failure.details["client"].orEmpty().contains("not a valid choice"))
        assertTrue(UserFacingText.messageFor(failure).contains("Client-Label"))
    }

    @Test
    fun `a plain list of messages still yields index keys`() {
        val failure = ErrorMapping.fromStatus(
            400,
            """{"error":{"code":"VALIDATION_ERROR","details":["first","second"]}}""",
        )

        assertEquals("first", failure.details["0"])
        assertEquals("second", failure.details["1"])
    }

    @Test
    fun `a rate limited capture is explained as a budget, not a bug`() {
        val failure = ErrorMapping.fromStatus(
            429,
            """{"error":{"code":"CAPTURE_RATE_LIMITED","message":"quota"}}""",
        )

        assertEquals(FailureKind.RATE_LIMITED, failure.kind)
        assertTrue(UserFacingText.messageFor(failure).contains("Budget"))
    }
}
