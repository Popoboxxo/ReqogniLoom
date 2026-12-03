package dev.reqogniloom.android.core.auth

import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Real-device proof for the Keystore half of AC-11/§7.3: the session material is
 * encrypted with an AES/GCM key that lives in the Android Keystore, and every
 * encryption uses a fresh IV.
 *
 * Runs only in the instrumented suite (`:core:auth:connectedDebugAndroidTest`);
 * the JVM suite uses the in-memory stores instead.
 */
@RunWith(AndroidJUnit4::class)
class KeystoreSecretCipherTest {

    @Test
    fun ciphertextDiffersFromPlaintextAndUsesAFreshIv() {
        val cipher = KeystoreSecretCipher()
        val plaintext = "reqlo_session_token_42"

        val first = cipher.encrypt(plaintext)
        val second = cipher.encrypt(plaintext)

        assertNotEquals(plaintext, first)
        assertNotEquals("AES/GCM must not reuse the IV", first, second)
        assertEquals(plaintext, cipher.decrypt(first))
        assertEquals(plaintext, cipher.decrypt(second))
    }
}
