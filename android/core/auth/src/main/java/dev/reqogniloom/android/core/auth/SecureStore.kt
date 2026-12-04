package dev.reqogniloom.android.core.auth

import android.content.SharedPreferences

/**
 * Minimal key/value seam for everything that must be encrypted at rest.
 *
 * Deliberately not `EncryptedSharedPreferences` (deprecated in Jetpack
 * Security 1.1): the app owns the Keystore key and the value format, so a
 * security fix does not depend on a library's migration path.
 */
interface SecureKeyValueStore {
    fun get(key: String): String?
    fun put(key: String, value: String)
    fun remove(key: String)
    fun clear()
}

/** SharedPreferences with every value encrypted by [SecretCipher]. */
class EncryptedPreferenceStore(
    private val preferences: SharedPreferences,
    private val cipher: SecretCipher,
) : SecureKeyValueStore {

    override fun get(key: String): String? {
        val stored = preferences.getString(key, null) ?: return null
        return runCatching { cipher.decrypt(stored) }.getOrNull()
    }

    override fun put(key: String, value: String) {
        preferences.edit().putString(key, cipher.encrypt(value)).apply()
    }

    override fun remove(key: String) {
        preferences.edit().remove(key).apply()
    }

    override fun clear() {
        preferences.edit().clear().apply()
    }
}

/** In-memory store for tests and for the very first start before a Keystore key exists. */
class InMemorySecureStore : SecureKeyValueStore {
    private val values = mutableMapOf<String, String>()

    override fun get(key: String): String? = values[key]

    override fun put(key: String, value: String) {
        values[key] = value
    }

    override fun remove(key: String) {
        values.remove(key)
    }

    override fun clear() {
        values.clear()
    }
}
