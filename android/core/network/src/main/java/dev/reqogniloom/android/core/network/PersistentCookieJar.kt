package dev.reqogniloom.android.core.network

import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * One persisted `Set-Cookie` value together with the URL it came from.
 *
 * The header form (`cookie.toString()`) round-trips through
 * [Cookie.parse] losslessly, so the storage only has to keep two strings and
 * needs no knowledge of the cookie attributes.
 */
data class StoredCookie(val url: String, val header: String)

/**
 * Storage seam for [PersistentCookieJar]. The app layer implements it on top of
 * the Keystore-encrypted store; tests use an in-memory list.
 */
interface CookieStorage {
    fun load(): List<StoredCookie>
    fun save(cookies: List<StoredCookie>)
    fun clear()
}

/**
 * The session lives in httpOnly cookies (`reqogniloom_access`,
 * `reqogniloom_refresh`, `csrftoken`).
 *
 * Why a cookie jar instead of a Bearer token in the app: `POST /auth/refresh/`
 * reads the refresh token **only** from the cookie and returns **no** body
 * token (backend `rest_api/auth_views.py`, `RefreshView`). A native client that
 * keeps the access token in a field therefore has no working refresh path.
 * Storing the cookies through an encrypted [CookieStorage] keeps the same
 * property the spec asks for — the JWT-bearing material is AES/GCM-encrypted
 * with an Android-Keystore key at rest and never logged.
 */
class PersistentCookieJar(private val storage: CookieStorage) : CookieJar {

    override fun loadForRequest(url: HttpUrl): List<Cookie> {
        val now = System.currentTimeMillis()
        return storage.load().mapNotNull { stored ->
            val cookie = runCatching {
                stored.url.toHttpUrlOrNull()?.let { Cookie.parse(it, stored.header) }
            }.getOrNull() ?: return@mapNotNull null
            if (!cookie.matches(url)) return@mapNotNull null
            if (cookie.persistent && cookie.expiresAt <= now) return@mapNotNull null
            cookie
        }
    }

    override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        if (cookies.isEmpty()) return
        val now = System.currentTimeMillis()
        val current = storage.load().toMutableList()

        for (cookie in cookies) {
            // Identity is (name, domain, path) — OkHttp's own rule — not the URL
            // the cookie arrived on. Login and refresh both set the same session
            // cookies from different paths, so keying by URL kept a copy per
            // endpoint: a duplicated `Cookie:` header and an `X-CSRFToken` from
            // the *oldest* copy (ANDROID-06). The same key is what lets a
            // server-side delete (expired `Set-Cookie`) remove the cookie
            // regardless of which path it was stored under.
            current.removeAll { stored -> sameIdentity(stored, cookie) }
            val expired = cookie.persistent && cookie.expiresAt <= now
            if (!expired) {
                current.add(StoredCookie(url = url.toString(), header = cookie.toString()))
            }
        }
        storage.save(current)
    }

    /** Drops every credential — the local half of logout / remote wipe (AC-11). */
    fun clear() = storage.clear()

    /** True when a session cookie is stored (offline start must not look logged-out). */
    fun hasSessionCookies(): Boolean = storage.load().any { stored ->
        stored.header.startsWith("reqogniloom_refresh=") ||
            stored.header.startsWith("reqogniloom_access=")
    }

    private fun sameIdentity(stored: StoredCookie, cookie: Cookie): Boolean {
        val existing = runCatching {
            stored.url.toHttpUrlOrNull()?.let { Cookie.parse(it, stored.header) }
        }.getOrNull() ?: return false
        return existing.name.equals(cookie.name, ignoreCase = true) &&
            existing.domain.equals(cookie.domain, ignoreCase = true) &&
            existing.path == cookie.path
    }
}
