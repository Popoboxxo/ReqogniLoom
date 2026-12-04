package dev.reqogniloom.android.core.network

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * A validated base URL of a ReqogniLoom server (AC-1: freely configurable,
 * understandable message on a wrong URL, never a crash).
 *
 * Rules:
 *  * `https` is always accepted. `http` is accepted for **any** host in a debug
 *    build ([allowInsecureHttp] defaults to `BuildConfig.DEBUG`, so a LAN dev
 *    stack such as `http://172.20.5.64:8001` works), while a release build
 *    accepts it only for loopback/emulator hosts (`localhost`, `127.0.0.1`,
 *    `10.0.2.2`) where the emulator E2E stack runs. `[::1]` is deliberately not
 *    on that list: the network security config cannot allow it, so accepting the
 *    URL would only produce an unexplained platform failure (ANDROID-19);
 *  * every accepted `http` URL is flagged [insecureHttp] and the UI shows a
 *    warning;
 *  * no query, no fragment, no user-info;
 *  * a path prefix is allowed (reverse proxy under `/reqlo`), a trailing slash
 *    is dropped;
 *  * a scheme-less input gets `https://` — a convenience, never a downgrade.
 */
class ServerUrl private constructor(
    private val url: HttpUrl,
    val insecureHttp: Boolean,
) {

    val host: String get() = url.host

    /** Canonical `scheme://host[:port][/path]` form, safe to persist. */
    val value: String
        get() = buildString {
            append(url.scheme).append("://").append(url.host)
            if (url.port != HttpUrl.defaultPort(url.scheme)) append(':').append(url.port)
            append(url.encodedPath.trimEnd('/'))
        }

    /** Full URL for an `/api/v1/...` path (no leading slash expected). */
    fun api(path: String): String = "${value.trimEnd('/')}/${path.trimStart('/')}"

    fun apiV1(path: String): String = api("api/v1/$path")

    override fun equals(other: Any?): Boolean = other is ServerUrl && other.value == value

    override fun hashCode(): Int = value.hashCode()

    override fun toString(): String = value

    companion object {

        private val LOOPBACK_HOSTS = setOf("localhost", "127.0.0.1", "10.0.2.2")

        /**
         * @param allowInsecureHttp accept `http://` for any host. Defaults to the
         *   build type (`BuildConfig.DEBUG`), so debug builds can reach a LAN dev
         *   stack and release builds stay HTTPS-only apart from the emulator
         *   exception. Tests pass it explicitly to cover both modes.
         */
        fun parse(
            raw: String,
            allowInsecureHttp: Boolean = BuildConfig.DEBUG,
        ): Result<ServerUrl> {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) {
                return Result.failure(IllegalArgumentException("Bitte eine Server-URL eingeben."))
            }
            val withScheme = if ("://" in trimmed) trimmed else "https://$trimmed"
            val url = withScheme.toHttpUrlOrNull()
                ?: return Result.failure(
                    IllegalArgumentException("Das ist keine gültige URL. Beispiel: https://reqlo.example.com"),
                )

            if (url.scheme != "https" && url.scheme != "http") {
                return Result.failure(
                    IllegalArgumentException("Nur http(s) wird unterstützt, nicht ${url.scheme}."),
                )
            }
            if (url.username.isNotEmpty() || url.password.isNotEmpty()) {
                return Result.failure(
                    IllegalArgumentException("Zugangsdaten gehören nicht in die Server-URL."),
                )
            }
            if (url.query != null || url.fragment != null) {
                return Result.failure(
                    IllegalArgumentException("Die Server-URL darf keine Parameter enthalten."),
                )
            }

            val loopback = url.host.lowercase() in LOOPBACK_HOSTS
            if (url.scheme == "http" && !loopback && !allowInsecureHttp) {
                return Result.failure(
                    IllegalArgumentException(
                        "Unverschlüsseltes HTTP ist nur für lokale Entwicklung erlaubt. " +
                            "Bitte https:// verwenden.",
                    ),
                )
            }

            // Drop query/fragment defensively, normalise the path.
            val cleaned = url.newBuilder()
                .query(null)
                .fragment(null)
                .build()
            return Result.success(ServerUrl(cleaned, insecureHttp = url.scheme == "http"))
        }
    }
}
