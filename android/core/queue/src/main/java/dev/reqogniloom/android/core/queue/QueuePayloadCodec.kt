package dev.reqogniloom.android.core.queue

import kotlinx.serialization.json.Json

/** Serialisation of the two payload shapes stored in `QueueItem.payload`. */
object QueuePayloadCodec {

    private val json = Json { ignoreUnknownKeys = true }

    fun encodeCapture(payload: CapturePayload): String =
        json.encodeToString(CapturePayload.serializer(), payload)

    fun encodeTurn(payload: InterviewTurnPayload): String =
        json.encodeToString(InterviewTurnPayload.serializer(), payload)

    fun capture(item: QueueItem): CapturePayload? = runCatching {
        json.decodeFromString(CapturePayload.serializer(), item.payload)
    }.getOrNull()

    fun turn(item: QueueItem): InterviewTurnPayload? = runCatching {
        json.decodeFromString(InterviewTurnPayload.serializer(), item.payload)
    }.getOrNull()
}
