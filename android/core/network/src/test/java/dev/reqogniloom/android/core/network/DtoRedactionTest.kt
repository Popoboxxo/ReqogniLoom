package dev.reqogniloom.android.core.network

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** H-15: a credential must never reach a log line through a data class toString(). */
class DtoRedactionTest {

    private fun assertRedacted(secret: String, printed: String) {
        assertFalse("toString leaked a credential: $printed", printed.contains(secret))
        assertTrue("toString should mark the redaction: $printed", printed.contains("<redacted>"))
    }

    @Test
    fun `the login request does not print the password`() {
        val request = LoginRequest(username = "alice", password = "s3cr3t-pw")

        assertRedacted("s3cr3t-pw", request.toString())
        assertTrue(request.toString().contains("alice"))
    }

    @Test
    fun `the mfa request does not print the one-time code or the recovery code`() {
        val request =
            LoginMfaRequest(mfaChallenge = "challenge-1", code = "123456", recoveryCode = "abcd-efgh")
        val printed = request.toString()

        assertRedacted("123456", printed)
        assertFalse(printed.contains("abcd-efgh"))
        assertTrue(printed.contains("challenge-1"))
    }

    @Test
    fun `the identity response does not print the body token`() {
        val identity =
            IdentityResponse(user = UserDto(id = "u1", username = "alice"), token = "jwt.body.token")

        assertRedacted("jwt.body.token", identity.toString())
    }

    @Test
    fun `the login response does not print the body token`() {
        val response = LoginResponse(user = UserDto(id = "u1"), token = "jwt.body.token")

        assertRedacted("jwt.body.token", response.toString())
    }

    @Test
    fun `a created api key does not print its plaintext`() {
        val key = CreatedApiKeyDto(id = "k1", name = "agent", plaintext = "reqlo_super_secret")

        assertRedacted("reqlo_super_secret", key.toString())
        assertTrue(key.toString().contains("agent"))
    }

    @Test
    fun `an absent token still prints as null`() {
        assertTrue(IdentityResponse().toString().contains("token=null"))
    }
}
