package dev.reqogniloom.android.feature.car

import android.content.Intent

/**
 * Assistant fallback (plan P4.4 / AC-12): the Assistant hands a transcript to the
 * same capture contract, labelled `android_auto`. Registration with Google's
 * Assistant is out of scope on the test box (no Google account); this is the
 * contract plus its test, not a claimed end-to-end Assistant integration.
 */
object CarAssistantFallback {

    const val ACTION_CAPTURE = "dev.reqogniloom.android.action.ASSISTANT_CAPTURE"

    /** The transcript the Assistant passed, or `null` for a blank/missing extra. */
    fun extractText(intent: Intent?): String? {
        val raw = intent?.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()
            ?: intent?.getStringExtra(Intent.EXTRA_TEXT)
        return raw?.trim()?.takeIf { it.isNotEmpty() }
    }

    /** Uses the same capture gateway as the car screen, with the assistant source. */
    suspend fun capture(text: String, gateway: CarCaptureGateway): CarCaptureResult {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) {
            return CarCaptureResult.Rejected("Kein Text übergeben.")
        }
        return gateway.capture(
            CarCaptureRequest(
                text = trimmed,
                client = CarCaptureRequest.CLIENT_ASSISTANT,
                source = "assistant",
            ),
        )
    }
}
