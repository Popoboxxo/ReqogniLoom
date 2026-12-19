package dev.reqogniloom.android.core.auth

import android.content.SharedPreferences

/**
 * A value is stored but cannot be decrypted (corrupt payload, invalidated
 * Keystore key). Deliberately distinct from `null` ("nothing stored"): a trust
 * decision must fail closed on the former, while the latter is a legitimate
 * first-contact state.
 */
class SecureStoreUnreadableException(
    val key: String,
    cause: Throwable,
) : IllegalStateException("The secure value for '$key' cannot be read", cause)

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

    /**
     * Like [get], but a value that exists yet cannot be read raises
     * [SecureStoreUnreadableException] instead of being reported as absent.
     *
     * Trust decisions (host binding) must use this: an unreadable store
     * degrading to "nothing bound" would fail open for every host.
     */
    fun getStrict(key: String): String? = get(key)
}

/** SharedPreferences with every value encrypted by [SecretCipher]. */
class EncryptedPreferenceStore(
    private val preferences: SharedPreferences,
    private val cipher: SecretCipher,
) : SecureKeyValueStore {

    override fun get(key: String): String? = try {
        getStrict(key)
    } catch (e: SecureStoreUnreadableException) {
        // Tolerant by contract: non-security consumers treat unreadable data
        // like absent data (fresh login, defaults, ...).
        null
    }

    override fun getStrict(key: String): String? {
        val stored = preferences.getString(key, null) ?: return null
        return try {
            cipher.decrypt(stored)
        } catch (e: Exception) {
            throw SecureStoreUnreadableException(key, e)
        }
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
