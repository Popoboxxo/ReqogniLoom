package dev.reqogniloom.android.core.network

import java.io.IOException
import java.io.InterruptedIOException
import java.net.SocketTimeoutException
import javax.net.ssl.SSLException
import kotlinx.serialization.SerializationException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

/** Thrown by [HostBindingInterceptor] when traffic would go to an unconfirmed host. */
class HostNotConfirmedException(message: String) : IOException(message)

/**
 * Maps HTTP status + error envelope + transport exception to [ApiFailure].
 *
 * Envelope shapes seen in this backend:
 *  * `{"error": {"code": "...", "message": "...", "details": {...}}}`
 *  * `{"error": "CANCELLED"}` (auth middleware)
 *  * `{"detail": "..."}` (DRF / CSRF)
 *
 * Unknown bodies never throw: an unreadable error body still yields the status
 * mapping.
 */
object ErrorMapping {

    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    fun fromStatus(status: Int, body: String?): ApiFailure {
        val envelope = runCatching { body?.let { json.parseToJsonElement(it) } }.getOrNull()
        val fields = readEnvelope(envelope)

        val kind = when {
            status == 400 -> FailureKind.VALIDATION
            status == 401 && fields.code?.startsWith("MFA_") == true -> FailureKind.MFA_REQUIRED
            status == 401 -> FailureKind.UNAUTHORIZED
            status == 403 -> FailureKind.FORBIDDEN
            status == 404 -> FailureKind.NOT_FOUND
            status == 409 -> FailureKind.CONFLICT
            status == 429 -> FailureKind.RATE_LIMITED
            status in 500..599 -> FailureKind.SERVER
            // Redirects are never followed (HttpClients), so this is a proxy or
            // captive-portal answer and needs its own error text (ANDROID-19).
            status in 300..399 -> FailureKind.REDIRECT
            status in 200..299 -> FailureKind.MALFORMED
            else -> FailureKind.UNKNOWN
        }

        return ApiFailure(
            kind = kind,
            httpStatus = status,
            code = fields.code,
            message = fields.message,
            details = fields.details,
        )
    }

    fun mapThrowable(error: Throwable): ApiFailure = when (error) {
        is HostNotConfirmedException -> ApiFailure.hostUnconfirmed(error)
        is SocketTimeoutException, is InterruptedIOException -> ApiFailure.timeout(error)
        is SSLException -> ApiFailure.tls(error)
        is SerializationException -> ApiFailure.malformed(error)
        is IOException -> ApiFailure.network(error)
        else -> ApiFailure.unknown(error)
    }

    private data class Envelope(
        val code: String? = null,
        val message: String? = null,
        val details: Map<String, String> = emptyMap(),
    )

    private fun readEnvelope(body: JsonElement?): Envelope {
        val root = body as? JsonObject ?: return Envelope()
        val error = root["error"]
        val detail = (root["detail"] as? JsonPrimitive)?.contentOrNull
        val topCode = (root["code"] as? JsonPrimitive)?.contentOrNull
        val topMessage = (root["message"] as? JsonPrimitive)?.contentOrNull

        return when (error) {
            is JsonObject -> Envelope(
                code = (error["code"] as? JsonPrimitive)?.contentOrNull,
                message = (error["message"] as? JsonPrimitive)?.contentOrNull ?: detail,
                details = readDetails(error["details"]),
            )
            is JsonPrimitive -> Envelope(code = error.contentOrNull, message = detail)
            else -> Envelope(code = topCode, message = topMessage ?: detail)
        }
    }

    private fun readDetails(element: JsonElement?): Map<String, String> = when (element) {
        is JsonObject -> element.mapValues { (_, value) -> flatten(value) }

        // The capture endpoint reports field errors as a LIST of one-key objects:
        // [{"client": ["…"]}] — index keys would hide the field name (E2E 2026-12-04).
        is JsonArray -> buildMap {
            element.forEachIndexed { index, item ->
                if (item is JsonObject) {
                    item.forEach { (field, value) -> put(field, flatten(value)) }
                } else {
                    put(index.toString(), flatten(item))
                }
            }
        }

        else -> emptyMap()
    }

    private fun flatten(element: JsonElement): String = when (element) {
        is JsonPrimitive -> element.contentOrNull.orEmpty()
        is JsonArray -> element.joinToString("; ") { flatten(it) }
        is JsonObject -> (element["message"] as? JsonPrimitive)?.contentOrNull
            ?: element.toString()
        else -> element.toString()
    }
}
