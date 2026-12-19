package dev.reqogniloom.android.feature.car

/**
 * All driver-visible strings in one place. Texts are short on purpose: no long
 * paragraphs, no lists, no questions the app cannot answer offline.
 */
object CarText {

    const val TITLE = "ReqogniLoom"
    const val LATER = "Später"
    const val CAPTURE = "Aufnehmen"
    const val ANSWER = "Antworten"
    const val FINISH = "Fertig"
    const val HOME_CAPTURE = "Sprachnotiz"
    const val HOME_INTERVIEW = "Interview fortsetzen"
    const val HOME_PENDING = "Offene Notizen"

    fun prompt(pending: Int): String = if (pending <= 0) {
        "Notiz aufnehmen. Ein Tipp startet die Aufnahme, danach wird der Text gespeichert."
    } else {
        "Notiz aufnehmen. $pending Eintrag/Einträge warten auf Verbindung."
    }

    fun listening(): String = "Ich höre zu …"

    fun working(): String = "Wird gespeichert …"

    fun noSpeech(): String = "Keine Sprache erkannt. Bitte erneut versuchen."

    fun unexpectedFailure(): String = "Etwas ist schiefgelaufen. Bitte erneut versuchen."

    fun notConfigured(): String =
        "Die App ist noch nicht eingerichtet. Bitte am Schreibtisch anmelden."

    fun result(result: CarCaptureResult): String = when (result) {
        is CarCaptureResult.Saved -> when (result.created) {
            1 -> "1 Vorschlag notiert. Prüfen am Schreibtisch."
            else -> "${result.created} Vorschläge notiert. Prüfen am Schreibtisch."
        }

        is CarCaptureResult.Queued ->
            "Lokal gespeichert (${result.pending} in der Warteschlange)."

        is CarCaptureResult.Rejected -> "Nicht übertragen: ${result.message}"
    }

    fun interviewPrompt(snapshot: CarInterviewSnapshot?): String = when {
        snapshot?.question != null -> snapshot.question
        snapshot != null && snapshot.buffered > 0 ->
            "Keine neue Frage offline. ${snapshot.buffered}/${snapshot.limit} Antworten " +
                "gepuffert — weiter, wenn online."

        else -> "Keine Interview-Session. Bitte am Schreibtisch starten."
    }

    fun turnResult(result: CarTurnResult): String = when (result) {
        is CarTurnResult.Online -> result.question ?: "Antwort übertragen."
        is CarTurnResult.Buffered ->
            "Antwort gepuffert (${result.buffered}/${result.limit}). " +
                "Die nächste Frage kommt erst online."
        is CarTurnResult.Failed -> "Nicht übertragen: ${result.message}"
    }

    fun doneTitle(): String = "Notiert"

    fun errorTitle(): String = "Nicht übertragen"
}
