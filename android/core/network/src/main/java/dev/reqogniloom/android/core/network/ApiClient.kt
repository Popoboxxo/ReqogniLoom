package dev.reqogniloom.android.core.network

import io.ktor.client.HttpClient
import io.ktor.client.engine.okhttp.OkHttp
import io.ktor.client.plugins.HttpTimeout
import io.ktor.client.request.delete
import io.ktor.client.request.get
import io.ktor.client.request.post
import io.ktor.client.request.setBody
import io.ktor.client.statement.HttpResponse
import io.ktor.client.statement.bodyAsText
import io.ktor.http.ContentType
import io.ktor.http.URLBuilder
import io.ktor.http.contentType
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.SerializationStrategy
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient

/** Turns the configured OkHttp client into a Ktor client with fixed timeouts. */
object KtorClientFactory {
    fun create(okHttp: OkHttpClient): HttpClient = HttpClient(OkHttp) {
        engine { preconfigured = okHttp }
        install(HttpTimeout) {
            requestTimeoutMillis = 60_000
            connectTimeoutMillis = 15_000
            socketTimeoutMillis = 30_000
        }
        expectSuccess = false
    }
}

/**
 * One thin HTTP facade over `/api/v1`.
 *
 * It returns the body text and lets the typed API decode it, so exactly one
 * place ([ErrorMapping]) interprets status codes and the DTO choice stays with
 * the endpoint that owns it (plan P1.4).
 */
class ApiClient(
    private val baseProvider: () -> ServerUrl?,
    private val http: HttpClient,
) {

    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
        explicitNulls = false
    }

    suspend fun get(path: String, query: Map<String, String> = emptyMap()): ApiResult<String> {
        val url = buildUrl(path, query) ?: return notConfigured()
        return call { http.get(url) }
    }

    suspend fun post(path: String, body: String = "{}"): ApiResult<String> {
        val url = baseProvider()?.apiV1(path) ?: return notConfigured()
        return call {
            http.post(url) {
                contentType(ContentType.Application.Json)
                setBody(body)
            }
        }
    }

    suspend fun delete(path: String): ApiResult<String> {
        val url = baseProvider()?.apiV1(path) ?: return notConfigured()
        return call { http.delete(url) }
    }

    fun <T> decode(text: String, deserializer: DeserializationStrategy<T>): ApiResult<T> =
        try {
            ApiResult.Success(json.decodeFromString(deserializer, text))
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            ApiResult.Failure(ApiFailure(FailureKind.MALFORMED, cause = error))
        }

    fun <T> encode(serializer: SerializationStrategy<T>, value: T): String =
        json.encodeToString(serializer, value)

    private suspend fun call(block: suspend () -> HttpResponse): ApiResult<String> =
        try {
            val response = block()
            val body = response.bodyAsText()
            if (response.status.value in 200..299) {
                ApiResult.Success(body)
            } else {
                ApiResult.Failure(ErrorMapping.fromStatus(response.status.value, body))
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Throwable) {
            ApiResult.Failure(ErrorMapping.mapThrowable(error))
        }

    private fun notConfigured(): ApiResult.Failure =
        ApiResult.Failure(ApiFailure(FailureKind.NOT_CONFIGURED))

    private fun buildUrl(path: String, query: Map<String, String>): String? {
        val base = baseProvider() ?: return null
        val builder = URLBuilder(base.apiV1(path))
        query.forEach { (key, value) -> builder.parameters.append(key, value) }
        return builder.buildString()
    }
}
