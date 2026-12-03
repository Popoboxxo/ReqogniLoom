package dev.reqogniloom.android.core.speech

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.os.Build
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import java.util.Locale
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine

/**
 * On-device recognition through `SpeechRecognizer` (spec E2 (a)).
 *
 * Strictness on purpose: only `createOnDeviceSpeechRecognizer` is used, and
 * only when the platform reports an on-device model. If no model exists the
 * call fails with [SpeechFailure.NO_ON_DEVICE_MODEL] instead of silently
 * falling back to a network recognizer — the app must never be the reason audio
 * leaves the device.
 *
 * Consequence, documented in the implementation note: on API < 31 (where the
 * on-device API does not exist) capture via voice is unavailable; typed capture
 * and the queue still work.
 */
class OnDeviceSpeechTranscriber(
    private val context: Context,
    private val locale: Locale = Locale.getDefault(),
) : SpeechTranscriber {

    // The capture screen requests RECORD_AUDIO before calling; lint cannot see
    // that through the SpeechTranscriber interface, so the check is suppressed
    // here with the call site owning the runtime grant.
    @SuppressLint("MissingPermission")
    override suspend fun transcribe(): TranscriptResult {
        // Referenced as the literal constant so lint's NewApi analysis folds it.
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) {
            return TranscriptResult.Failure(
                SpeechFailure.NO_ON_DEVICE_MODEL,
                "On-device-Erkennung braucht Android 12 oder neuer.",
            )
        }
        if (!SpeechRecognizer.isOnDeviceRecognitionAvailable(context)) {
            return TranscriptResult.Failure(
                SpeechFailure.NO_ON_DEVICE_MODEL,
                "Kein On-Device-Sprachmodell installiert. Bitte in den Android-Einstellungen laden.",
            )
        }

        return suspendCancellableCoroutine { continuation ->
            val recognizer = SpeechRecognizer.createOnDeviceSpeechRecognizer(context)

            fun finish(result: TranscriptResult) {
                runCatching { recognizer.destroy() }
                if (continuation.isActive) continuation.resume(result)
            }

            recognizer.setRecognitionListener(object : RecognitionListener {
                override fun onReadyForSpeech(params: android.os.Bundle?) = Unit
                override fun onBeginningOfSpeech() = Unit
                override fun onRmsChanged(rmsdB: Float) = Unit
                override fun onBufferReceived(buffer: ByteArray?) = Unit
                override fun onEndOfSpeech() = Unit
                override fun onEvent(eventType: Int, params: android.os.Bundle?) = Unit

                override fun onPartialResults(partialResults: android.os.Bundle?) = Unit

                override fun onResults(results: android.os.Bundle?) {
                    val text = results
                        ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                        ?.firstOrNull()
                        .orEmpty()
                    if (text.isBlank()) {
                        finish(
                            TranscriptResult.Failure(
                                SpeechFailure.NO_SPEECH,
                                "Keine Sprache erkannt.",
                            ),
                        )
                    } else {
                        finish(TranscriptResult.Success(text))
                    }
                }

                override fun onError(error: Int) {
                    finish(
                        TranscriptResult.Failure(
                            failureFor(error),
                            messageFor(error),
                        ),
                    )
                }
            })

            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(
                    RecognizerIntent.EXTRA_LANGUAGE_MODEL,
                    RecognizerIntent.LANGUAGE_MODEL_FREE_FORM,
                )
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, locale.toLanguageTag())
                putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
                putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
            }

            runCatching { recognizer.startListening(intent) }.onFailure {
                finish(
                    TranscriptResult.Failure(
                        SpeechFailure.UNKNOWN,
                        it.message ?: "Spracherkennung konnte nicht starten.",
                    ),
                )
            }

            continuation.invokeOnCancellation {
                runCatching { recognizer.cancel() }
                runCatching { recognizer.destroy() }
            }
        }
    }

    private fun failureFor(error: Int): SpeechFailure = when (error) {
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> SpeechFailure.PERMISSION_DENIED
        SpeechRecognizer.ERROR_NO_MATCH,
        SpeechRecognizer.ERROR_SPEECH_TIMEOUT,
        -> SpeechFailure.NO_SPEECH
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> SpeechFailure.BUSY
        SpeechRecognizer.ERROR_CLIENT -> SpeechFailure.CANCELLED
        else -> SpeechFailure.UNKNOWN
    }

    private fun messageFor(error: Int): String = when (failureFor(error)) {
        SpeechFailure.PERMISSION_DENIED -> "Mikrofon-Berechtigung fehlt."
        SpeechFailure.NO_SPEECH -> "Keine Sprache erkannt."
        SpeechFailure.BUSY -> "Die Spracherkennung ist belegt. Bitte kurz warten."
        SpeechFailure.CANCELLED -> "Aufnahme abgebrochen."
        SpeechFailure.NO_ON_DEVICE_MODEL -> "Kein On-Device-Sprachmodell verfügbar."
        SpeechFailure.UNKNOWN -> "Spracherkennung fehlgeschlagen (Code $error)."
    }
}
