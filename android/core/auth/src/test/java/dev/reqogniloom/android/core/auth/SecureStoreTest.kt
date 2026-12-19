package dev.reqogniloom.android.core.auth

import android.content.SharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * H-14: a stored value that cannot be decrypted must not read as "absent".
 * Tolerant consumers keep their fallback; trust decisions get an error.
 */
class SecureStoreTest {

    private class PrefixCipher : SecretCipher {
        override fun encrypt(plaintext: String): String = "enc($plaintext)"

        override fun decrypt(ciphertext: String): String =
            ciphertext.removePrefix("enc(").removeSuffix(")")
    }

    private class FailingDecryptCipher : SecretCipher {
        override fun encrypt(plaintext: String): String = "enc($plaintext)"

        override fun decrypt(ciphertext: String): String =
            throw IllegalStateException("keystore key invalidated")
    }

    @Test
    fun `an undecryptable value is an error for strict reads and null for tolerant ones`() {
        val preferences = FakePreferences()
        val store = EncryptedPreferenceStore(preferences, FailingDecryptCipher())
        preferences.values["host_binding.host"] = "iv:corrupt"

        // Tolerant consumers (session data) keep the old fallback behaviour ...
        assertNull(store.get("host_binding.host"))

        // ... but a trust decision must see "unreadable", never "absent".
        val error = runCatching { store.getStrict("host_binding.host") }.exceptionOrNull()

        assertTrue(error is SecureStoreUnreadableException)
        assertEquals("host_binding.host", (error as SecureStoreUnreadableException).key)
    }

    @Test
    fun `a stored value round-trips through the strict read`() {
        val preferences = FakePreferences()
        val store = EncryptedPreferenceStore(preferences, PrefixCipher())

        store.put("k", "v")

        assertEquals("enc(v)", preferences.values["k"])
        assertEquals("v", store.getStrict("k"))
        assertNull(store.getStrict("missing"))
    }

    /** In-memory [SharedPreferences]: the only stub methods ever called are implemented. */
    private class FakePreferences : SharedPreferences {
        val values = mutableMapOf<String, String>()

        override fun getAll(): MutableMap<String, *> = values.toMutableMap()

        override fun getString(key: String, defValue: String?): String? = values[key] ?: defValue

        override fun getStringSet(
            key: String,
            defValues: MutableSet<String>?,
        ): MutableSet<String>? = defValues

        override fun getInt(key: String, defValue: Int): Int = defValue

        override fun getLong(key: String, defValue: Long): Long = defValue

        override fun getFloat(key: String, defValue: Float): Float = defValue

        override fun getBoolean(key: String, defValue: Boolean): Boolean = defValue

        override fun contains(key: String): Boolean = values.containsKey(key)

        override fun edit(): SharedPreferences.Editor = Editor()

        override fun registerOnSharedPreferenceChangeListener(
            listener: SharedPreferences.OnSharedPreferenceChangeListener?,
        ) = Unit

        override fun unregisterOnSharedPreferenceChangeListener(
            listener: SharedPreferences.OnSharedPreferenceChangeListener?,
        ) = Unit

        private inner class Editor : SharedPreferences.Editor {
            private val pending = mutableMapOf<String, String?>()
            private var clearFirst = false

            override fun putString(key: String, value: String?): SharedPreferences.Editor =
                apply { pending[key] = value }

            override fun putStringSet(
                key: String,
                values: MutableSet<String>?,
            ): SharedPreferences.Editor = this

            override fun putInt(key: String, value: Int): SharedPreferences.Editor = this

            override fun putLong(key: String, value: Long): SharedPreferences.Editor = this

            override fun putFloat(key: String, value: Float): SharedPreferences.Editor = this

            override fun putBoolean(key: String, value: Boolean): SharedPreferences.Editor = this

            override fun remove(key: String): SharedPreferences.Editor =
                apply { pending[key] = null }

            override fun clear(): SharedPreferences.Editor = apply { clearFirst = true }

            override fun commit(): Boolean {
                if (clearFirst) values.clear()
                pending.forEach { (key, value) ->
                    if (value == null) values.remove(key) else values[key] = value
                }
                pending.clear()
                clearFirst = false
                return true
            }

            override fun apply() {
                commit()
            }
        }
    }
}
