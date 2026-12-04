package dev.reqogniloom.android.feature.car

import android.speech.tts.TextToSpeech
import androidx.car.app.CarContext
import java.util.Locale

/**
 * Speech output on the AAOS surface.
 *
 * `androidx.car.app:app:1.7.0` does **not** expose a TTS API (verified: no
 * `createTtsAnnouncement`, no `Tts`/`Announce` classes in the AAR). The car host
 * speaks template text itself where it chooses to; for app-authored prompts the
 * app uses the platform TTS engine, which on AAOS plays through the car audio.
 * This is *not* verified for projection (DHU is blocked on the test box).
 */
internal class CarTts(private val carContext: CarContext) {

    private val engine: TextToSpeech? = runCatching {
        TextToSpeech(carContext.applicationContext, null)
    }.getOrNull()

    fun announce(text: String) {
        if (text.isBlank()) return
        val tts = engine ?: return
        runCatching {
            tts.language = Locale.GERMAN
            tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "reqogniloom-car")
        }
    }
}
