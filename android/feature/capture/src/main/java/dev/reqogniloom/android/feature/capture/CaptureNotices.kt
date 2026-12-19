package dev.reqogniloom.android.feature.capture

import dev.reqogniloom.android.core.network.UserFacingText

/**
 * User-facing capture notices, kept out of the ViewModel so the wording — and the
 * distinction between "offline" and "no capture key" — is unit-testable.
 *
 * E2E finding 2026-12-04: a capture with a missing key was announced as
 * "Offline gespeichert … Wird bei Verbindung übertragen", although the device was
 * online. The reason is now part of the outcome.
 */
object CaptureNotices {

    fun created(count: Int): String =
        "$count Vorschlag/Vorschläge erstellt. Bitte im Web bestätigen — die App entscheidet nichts."

    fun skipped(reason: String): String =
        "Kein Vorschlag: $reason. Der Text bleibt erhalten."

    fun queued(pending: Int, reason: QueueReason): String = when (reason) {
        QueueReason.OFFLINE ->
            "Offline gespeichert ($pending in der Warteschlange). " +
                "Wird bei Verbindung genau einmal übertragen."

        QueueReason.CAPTURE_KEY_MISSING ->
            "Lokal gespeichert ($pending in der Warteschlange), weil der Capture-Schlüssel fehlt. " +
                "In den Einstellungen einrichten — danach wird die Notiz übertragen."

        QueueReason.MANUAL ->
            "Für später gespeichert ($pending in der Warteschlange)."
    }

    fun rejected(failure: dev.reqogniloom.android.core.network.ApiFailure): String =
        UserFacingText.messageFor(failure)

    /**
     * The server refused the *capture key* (401). Deliberately not the session
     * wording: the human session is fine, only the agent key must be renewed
     * (ANDROID-03).
     */
    fun captureKeyRejected(): String =
        "Der Capture-Schlüssel wurde abgelehnt. Bitte in den Einstellungen neu " +
            "einrichten — der Text bleibt erhalten und geht nicht verloren."

    /**
     * An unexpected local error (queue/database) while submitting. H-208: it
     * must end SUBMITTING and must not claim the note was sent or saved.
     */
    fun unexpectedFailure(): String =
        "Speichern fehlgeschlagen (unerwarteter Fehler). Der Text bleibt erhalten."
}
