package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.HostGate
import okhttp3.HttpUrl

/** The host and certificate fingerprint the user confirmed (spec §7.2). */
data class HostBinding(
    val host: String,
    val fingerprintSha256: String?,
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
    ): BindingDecision {
        if (binding == null) return BindingDecision.Unbound
        if (!binding.host.equals(presentedHost, ignoreCase = true)) {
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

    fun current(): HostBinding? {
        val host = store.get(KEY_HOST) ?: return null
        return HostBinding(host = host, fingerprintSha256 = store.get(KEY_FINGERPRINT))
    }

    fun isBlocked(): Boolean = store.get(KEY_BLOCKED) == "1"

    fun pending(): HostBinding? {
        if (!isBlocked()) return null
        val host = store.get(KEY_PENDING_HOST) ?: return null
        return HostBinding(host = host, fingerprintSha256 = store.get(KEY_PENDING_FINGERPRINT))
    }

    /** Called after every successful handshake. */
    fun observe(host: String, fingerprintSha256: String?) {
        when (val decision = HostBindingPolicy.evaluate(current(), host, fingerprintSha256)) {
            BindingDecision.Unbound -> bind(HostBinding(host, fingerprintSha256))
            BindingDecision.Match -> Unit
            is BindingDecision.HostChanged,
            is BindingDecision.FingerprintChanged,
            -> {
                store.put(KEY_PENDING_HOST, host)
                if (fingerprintSha256 == null) {
                    store.remove(KEY_PENDING_FINGERPRINT)
                } else {
                    store.put(KEY_PENDING_FINGERPRINT, fingerprintSha256)
                }
                store.put(KEY_BLOCKED, "1")
            }
        }
    }

    /** Explicit user confirmation of the pending host/fingerprint. */
    fun confirm(): HostBinding? {
        val pending = pending() ?: return current()
        bind(pending)
        clearPending()
        return pending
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
    }

    private fun clearBinding() {
        store.remove(KEY_HOST)
        store.remove(KEY_FINGERPRINT)
    }

    private fun clearPending() {
        store.remove(KEY_BLOCKED)
        store.remove(KEY_PENDING_HOST)
        store.remove(KEY_PENDING_FINGERPRINT)
    }

    private companion object {
        const val KEY_HOST = "host_binding.host"
        const val KEY_FINGERPRINT = "host_binding.fingerprint"
        const val KEY_BLOCKED = "host_binding.blocked"
        const val KEY_PENDING_HOST = "host_binding.pending_host"
        const val KEY_PENDING_FINGERPRINT = "host_binding.pending_fingerprint"
    }
}

/** [HostGate] backed by the persisted binding. */
class BoundHostGate(private val store: HostBindingStore) : HostGate {
    override fun isAllowed(url: HttpUrl): Boolean = !store.isBlocked()
}
