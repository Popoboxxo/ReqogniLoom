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
 *
 * The language comes from the device/workspace locale, not from a hardcoded
 * `Locale.GERMAN` (A11Y-13), and it is applied only after the engine reported
 * [TextToSpeech.SUCCESS] — the setter is a no-op before that.
 */
internal class CarTts(private val carContext: CarContext) {

    private val locale: Locale = carContext.resources.configuration.locales[0]
        ?: Locale.getDefault()

    @Volatile
    private var ready = false

    private var engine: TextToSpeech? = null

    init {
        runCatching {
            engine = TextToSpeech(carContext.applicationContext) { status ->
                if (status == TextToSpeech.SUCCESS) {
                    ready = true
                    engine?.language = locale
                }
            }
        }
    }

    fun announce(text: String) {
        if (text.isBlank()) return
        val tts = engine ?: return
        runCatching {
            if (ready) tts.language = locale
            tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "reqogniloom-car")
        }
    }

    /** Releases the engine binding; called on the screen's ON_DESTROY (ANDROID-15). */
    fun shutdown() {
        runCatching { engine?.shutdown() }
        engine = null
        ready = false
    }
}
