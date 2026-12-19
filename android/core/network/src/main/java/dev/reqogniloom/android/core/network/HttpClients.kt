package dev.reqogniloom.android.core.network

import java.security.MessageDigest
import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.Response
import java.util.concurrent.TimeUnit

/** Decides whether traffic may go to [url] (host binding, plan P1.2). */
fun interface HostGate {
    fun isAllowed(url: HttpUrl): Boolean
}

/** Supplies the CSRF token from the `csrftoken` cookie for unsafe methods. */
fun interface CsrfTokenProvider {
    fun token(): String?
}

/** Reports the leaf certificate fingerprint the TLS handshake presented. */
fun interface FingerprintSink {
    fun onPeerCertificate(url: HttpUrl, sha256Hex: String)
}

class HostBindingInterceptor(private val gate: HostGate) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val url = chain.request().url
        if (!gate.isAllowed(url)) {
            // Fail-closed before a single byte leaves the device (spec §7.2).
            throw HostNotConfirmedException(
                "Host ${url.host} is not the bound host; explicit confirmation required.",
            )
        }
        return chain.proceed(chain.request())
    }
}

class CsrfInterceptor(private val provider: CsrfTokenProvider) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val safe = request.method == "GET" || request.method == "HEAD"
        val token = if (safe) null else provider.token()
        val mutated = if (token.isNullOrBlank()) {
            request
        } else {
            request.newBuilder().header("X-CSRFToken", token).build()
        }
        return chain.proceed(mutated)
    }
}

class ApiKeyInterceptor(private val apiKey: () -> String?) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val key = apiKey()
        if (key.isNullOrBlank()) return chain.proceed(chain.request())
        val request = chain.request().newBuilder().header("X-API-Key", key).build()
        return chain.proceed(request)
    }
}

/**
 * Records the SHA-256 of the leaf certificate after the handshake so the host
 * binding can be confirmed on the next call. This is trust-on-first-use, not
 * hard pinning: the spec asks for a warning plus explicit confirmation on a
 * change, not for a key-pinned trust store.
 */
class FingerprintInterceptor(private val sink: FingerprintSink) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val response = chain.proceed(chain.request())
        val certificate = response.handshake?.peerCertificates?.firstOrNull()
        if (certificate != null) {
            runCatching {
                val digest = MessageDigest.getInstance("SHA-256").digest(certificate.encoded)
                sink.onPeerCertificate(response.request.url, digest.toHex())
            }
        }
        return response
    }
}

private fun ByteArray.toHex(): String = joinToString("") { "%02x".format(it) }

/** Builders for the two credential-scoped OkHttp clients (never one shared client). */
object HttpClients {

    private const val CONNECT_TIMEOUT_S = 15L
    private const val READ_TIMEOUT_S = 30L

    /**
     * Cookie-authenticated client for everything human: search, interview,
     * API-key management, suggestion reads.
     *
     * [fingerprints] is mandatory on purpose (fail-closed): without a sink the
     * host binding never learns a certificate fingerprint and would have to
     * accept an unseen host, so a caller that forgets to wire it must not
     * compile.
     */
    fun userClient(
        cookieJar: PersistentCookieJar,
        csrf: CsrfTokenProvider,
        hostGate: HostGate,
        fingerprints: FingerprintSink,
    ): OkHttpClient = OkHttpClient.Builder()
        // OkHttp 4.12 keeps these as Java-style setters; the Kotlin properties
        // are `internal` (verified by the first real CI compile).
        .cookieJar(cookieJar)
        .addInterceptor(HostBindingInterceptor(hostGate))
        .addInterceptor(CsrfInterceptor(csrf))
        .addInterceptor(FingerprintInterceptor(fingerprints))
        .connectTimeout(CONNECT_TIMEOUT_S, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .callTimeout(READ_TIMEOUT_S * 2, TimeUnit.SECONDS)
        .retryOnConnectionFailure(false)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()

    /**
     * Capture-only client. It carries the agent capture key as `X-API-Key` and
     * **no** cookie jar: the key is used for `POST /suggestions/capture/` and
     * nothing else (spec §4.1, F21).
     *
     * [fingerprints] is mandatory here too (fail-closed): the 90-day agent key
     * is the stronger credential, so it must not travel to a host whose
     * certificate was never observed (ANDROID-05).
     */
    fun captureClient(
        apiKey: () -> String?,
        hostGate: HostGate,
        fingerprints: FingerprintSink,
    ): OkHttpClient = OkHttpClient.Builder()
        .addInterceptor(HostBindingInterceptor(hostGate))
        .addInterceptor(ApiKeyInterceptor(apiKey))
        .addInterceptor(FingerprintInterceptor(fingerprints))
        .connectTimeout(CONNECT_TIMEOUT_S, TimeUnit.SECONDS)
        .readTimeout(READ_TIMEOUT_S, TimeUnit.SECONDS)
        .callTimeout(READ_TIMEOUT_S * 2, TimeUnit.SECONDS)
        .retryOnConnectionFailure(false)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()
}
