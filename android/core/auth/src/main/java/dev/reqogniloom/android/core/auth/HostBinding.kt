package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.HostGate
import okhttp3.HttpUrl

/**
 * The endpoint and certificate fingerprint the user confirmed (spec §7.2).
 *
 * [port] and [scheme] are part of the identity on purpose: the same hostname on
 * another port or over plain HTTP is a different trust decision, and the gate
 * compares them before a single byte leaves the device (ANDROID-04). They are
 * `null` for bindings written by older app versions; a missing part is simply
 * not compared.
 */
data class HostBinding(
    val host: String,
    val fingerprintSha256: String?,
    val port: Int? = null,
    val scheme: String? = null,
)

sealed interface BindingDecision {
    /** Nothing bound yet — first contact (trust on first use). */
    data object Unbound : BindingDecision

    data object Match : BindingDecision

    data class HostChanged(val boundHost: String, val presentedHost: String) : BindingDecision

    data class FingerprintChanged(val boundFingerprint: String?, val presented: String?) :
        BindingDecision
}

/** Pure comparison rules; [HostBindingStore] only persists the outcome. */
object HostBindingPolicy {

    fun evaluate(
        binding: HostBinding?,
        presentedHost: String,
        presentedFingerprint: String?,
        presentedPort: Int? = null,
        presentedScheme: String? = null,
    ): BindingDecision {
        if (binding == null) return BindingDecision.Unbound
        if (!binding.host.equals(presentedHost, ignoreCase = true)) {
            return BindingDecision.HostChanged(binding.host, presentedHost)
        }
        // Same name, different endpoint: still a change the user must confirm.
        if (binding.port != null && presentedPort != null && binding.port != presentedPort) {
            return BindingDecision.HostChanged(binding.host, presentedHost)
        }
        if (
            binding.scheme != null &&
            presentedScheme != null &&
            !binding.scheme.equals(presentedScheme, ignoreCase = true)
        ) {
            return BindingDecision.HostChanged(binding.host, presentedHost)
        }
        // An unpinned or unreported fingerprint cannot disagree.
        if (binding.fingerprintSha256 == null || presentedFingerprint == null) {
            return BindingDecision.Match
        }
        return if (binding.fingerprintSha256.equals(presentedFingerprint, ignoreCase = true)) {
            BindingDecision.Match
        } else {
            BindingDecision.FingerprintChanged(binding.fingerprintSha256, presentedFingerprint)
        }
    }
}

/**
 * Persists the binding and the "blocked until confirmed" flag.
 *
 * Fail-closed semantics: once a mismatch is seen, every request is refused
 * ([BoundHostGate]) until [confirm] is called. The mismatch is detected on the
 * TLS handshake of a request that was itself already sent — a documented
 * trust-on-first-use limitation; the certificate is never silently re-pinned.
 */
class HostBindingStore(private val store: SecureKeyValueStore) {

    /**
     * The persisted binding, or `null` when nothing was ever bound.
     *
     * A stored-but-unreadable binding raises [SecureStoreUnreadableException]
     * instead of reading as `null`: `null` means "first contact, trust on first
     * use", which must never be the fallback for a broken store.
     */
    fun current(): HostBinding? {
        val host = store.getStrict(KEY_HOST) ?: return null
        return HostBinding(
            host = host,
            fingerprintSha256 = store.getStrict(KEY_FINGERPRINT),
            port = store.getStrict(KEY_PORT)?.toIntOrNull(),
            scheme = store.getStrict(KEY_SCHEME),
        )
    }

    fun isBlocked(): Boolean = store.getStrict(KEY_BLOCKED) == "1"

    /**
     * The pending change, if any. Tolerant on purpose: it only feeds the
     * confirmation banner, and an unreadable store has nothing the user could
     * confirm. The gate decision never depends on it.
     */
    fun pending(): HostBinding? = try {
        readPending()
    } catch (e: SecureStoreUnreadableException) {
        null
    }

    private fun readPending(): HostBinding? {
        if (!isBlocked()) return null
        val host = store.getStrict(KEY_PENDING_HOST) ?: return null
        return HostBinding(
            host = host,
            fingerprintSha256 = store.getStrict(KEY_PENDING_FINGERPRINT),
            port = store.getStrict(KEY_PENDING_PORT)?.toIntOrNull(),
            scheme = store.getStrict(KEY_PENDING_SCHEME),
        )
    }

    /** Called after every successful handshake. */
    fun observe(
        host: String,
        fingerprintSha256: String?,
        port: Int? = null,
        scheme: String? = null,
    ) {
        val decision = try {
            HostBindingPolicy.evaluate(
                binding = current(),
                presentedHost = host,
                presentedFingerprint = fingerprintSha256,
                presentedPort = port,
                presentedScheme = scheme,
            )
        } catch (e: SecureStoreUnreadableException) {
            // The old binding cannot be decrypted. Treating that as "unbound"
            // would silently pin whatever host answered first; require an
            // explicit user confirmation instead (null = mismatch branch).
            null
        }
        when (decision) {
            null -> recordPendingChange(host, fingerprintSha256, port, scheme)
            BindingDecision.Unbound -> bind(HostBinding(host, fingerprintSha256, port, scheme))
            BindingDecision.Match -> Unit
            is BindingDecision.HostChanged,
            is BindingDecision.FingerprintChanged,
            -> recordPendingChange(host, fingerprintSha256, port, scheme)
        }
    }

    private fun recordPendingChange(
        host: String,
        fingerprintSha256: String?,
        port: Int?,
        scheme: String?,
    ) {
        store.put(KEY_PENDING_HOST, host)
        if (fingerprintSha256 == null) {
            store.remove(KEY_PENDING_FINGERPRINT)
        } else {
            store.put(KEY_PENDING_FINGERPRINT, fingerprintSha256)
        }
        putOptional(KEY_PENDING_PORT, port?.toString())
        putOptional(KEY_PENDING_SCHEME, scheme)
        store.put(KEY_BLOCKED, "1")
    }

    /** Explicit user confirmation of the pending host/fingerprint. */
    fun confirm(): HostBinding? {
        val pending = pending() ?: return currentOrNull()
        bind(pending)
        clearPending()
        return pending
    }

    /** [current] for UI paths that must not crash on an unreadable store. */
    private fun currentOrNull(): HostBinding? = try {
        current()
    } catch (e: SecureStoreUnreadableException) {
        null
    }

    /** Discards the pending change and keeps the old binding. */
    fun rejectPending() {
        clearPending()
    }

    fun reset() {
        clearBinding()
        clearPending()
    }

    private fun bind(binding: HostBinding) {
        store.put(KEY_HOST, binding.host)
        if (binding.fingerprintSha256 == null) {
            store.remove(KEY_FINGERPRINT)
        } else {
            store.put(KEY_FINGERPRINT, binding.fingerprintSha256)
        }
        putOptional(KEY_PORT, binding.port?.toString())
        putOptional(KEY_SCHEME, binding.scheme)
    }

    private fun clearBinding() {
        store.remove(KEY_HOST)
        store.remove(KEY_FINGERPRINT)
        store.remove(KEY_PORT)
        store.remove(KEY_SCHEME)
    }

    private fun clearPending() {
        store.remove(KEY_BLOCKED)
        store.remove(KEY_PENDING_HOST)
        store.remove(KEY_PENDING_FINGERPRINT)
        store.remove(KEY_PENDING_PORT)
        store.remove(KEY_PENDING_SCHEME)
    }

    private fun putOptional(key: String, value: String?) {
        if (value == null) store.remove(key) else store.put(key, value)
    }

    private companion object {
        const val KEY_HOST = "host_binding.host"
        const val KEY_FINGERPRINT = "host_binding.fingerprint"
        const val KEY_PORT = "host_binding.port"
        const val KEY_SCHEME = "host_binding.scheme"
        const val KEY_BLOCKED = "host_binding.blocked"
        const val KEY_PENDING_HOST = "host_binding.pending_host"
        const val KEY_PENDING_FINGERPRINT = "host_binding.pending_fingerprint"
        const val KEY_PENDING_PORT = "host_binding.pending_port"
        const val KEY_PENDING_SCHEME = "host_binding.pending_scheme"
    }
}

/**
 * [HostGate] backed by the persisted binding.
 *
 * Fail-closed: traffic is refused when the store is blocked, when the request
 * host is not the bound host (case-insensitive), when scheme/port differ from
 * the bound endpoint, or when the persisted binding cannot be read at all. The
 * one allowed exception is the very first contact (nothing bound yet — trust on
 * first use), which is what makes the handshake that records the binding
 * possible at all (ANDROID-04).
 */
class BoundHostGate(private val store: HostBindingStore) : HostGate {

    override fun isAllowed(url: HttpUrl): Boolean = try {
        allows(url)
    } catch (e: SecureStoreUnreadableException) {
        // An unreadable binding is not "nothing bound": refuse (fail closed).
        false
    }

    private fun allows(url: HttpUrl): Boolean {
        if (store.isBlocked()) return false
        val bound = store.current() ?: return true
        if (!bound.host.equals(url.host, ignoreCase = true)) return false
        if (bound.port != null && bound.port != url.port) return false
        if (bound.scheme != null && !bound.scheme.equals(url.scheme, ignoreCase = true)) return false
        return true
    }
}
