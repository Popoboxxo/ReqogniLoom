package dev.reqogniloom.android.app

import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.UserFacingText
import dev.reqogniloom.android.core.queue.QueueEngine
import dev.reqogniloom.android.core.speech.SpeechTranscriber
import dev.reqogniloom.android.core.speech.TranscriptResult
import dev.reqogniloom.android.feature.capture.CaptureOutcome
import dev.reqogniloom.android.feature.capture.CaptureRepository
import dev.reqogniloom.android.feature.car.CarCaptureGateway
import dev.reqogniloom.android.feature.car.CarCaptureRequest
import dev.reqogniloom.android.feature.car.CarCaptureResult
import dev.reqogniloom.android.feature.car.CarInterviewGateway
import dev.reqogniloom.android.feature.car.CarInterviewSnapshot
import dev.reqogniloom.android.feature.car.CarTurnResult
import dev.reqogniloom.android.feature.car.CarVoiceInput
import dev.reqogniloom.android.feature.interview.InterviewRepository
import dev.reqogniloom.android.feature.interview.TurnOutcome

/**
 * Car → phone adapters. They take *lazy* providers on purpose: installing them in
 * `Application.onCreate` must not open the SQLCipher queue (that would block the
 * main thread on every cold start).
 */
class RepositoryCarCaptureGateway(
    private val repository: () -> CaptureRepository,
) : CarCaptureGateway {

    override suspend fun capture(request: CarCaptureRequest): CarCaptureResult =
        when (
            val outcome = repository().submit(
                request.text,
                source = request.source,
                client = request.client,
            )
        ) {
            is CaptureOutcome.Created -> CarCaptureResult.Saved(outcome.count, "Erstellt")
            is CaptureOutcome.Skipped ->
                CarCaptureResult.Rejected("Kein Vorschlag: ${outcome.reason}")
            is CaptureOutcome.Queued -> CarCaptureResult.Queued(outcome.pending)
            is CaptureOutcome.Rejected ->
                CarCaptureResult.Rejected(UserFacingText.messageFor(outcome.failure))
            is CaptureOutcome.CaptureKeyRejected ->
                // Never a session-expiry wording on the car surface: only the
                // agent key has to be renewed (ANDROID-03).
                CarCaptureResult.Rejected(
                    "Capture-Schlüssel abgelehnt — am Schreibtisch neu einrichten.",
                )
        }

    override suspend fun pending(): Int = repository().pendingCount()
}

class RepositoryCarInterviewGateway(
    private val repository: () -> InterviewRepository,
    private val workspaceId: () -> String?,
) : CarInterviewGateway {

    override suspend fun resume(): CarInterviewSnapshot? {
        val workspace = workspaceId() ?: return null
        return when (val result = repository().resumeOrStart(workspace)) {
            is ApiResult.Success -> CarInterviewSnapshot(
                question = result.value.lastQuestion,
                buffered = repository().pendingTurns(),
                limit = QueueEngine.MAX_INTERVIEW_TURNS,
            )
            is ApiResult.Failure -> null
        }
    }

    override suspend fun answer(text: String): CarTurnResult =
        when (val outcome = repository().send(text)) {
            is TurnOutcome.Online -> CarTurnResult.Online(outcome.reply, outcome.buffered)
            is TurnOutcome.Buffered -> CarTurnResult.Buffered(outcome.buffered, outcome.limit)
            is TurnOutcome.BufferFull ->
                CarTurnResult.Failed("Puffer voll (${outcome.limit}) — weiter, wenn online.")
            is TurnOutcome.ConflictStops ->
                CarTurnResult.Failed("Konflikt — am Schreibtisch prüfen.")
            is TurnOutcome.Failed ->
                // Never render the server's raw text on the driver display
                // (plan P1.5, ANDROID-16).
                CarTurnResult.Failed(UserFacingText.messageFor(outcome.failure))
        }
}

class TranscriberCarVoiceInput(
    private val transcriber: SpeechTranscriber,
) : CarVoiceInput {
    override suspend fun listen(): String? = when (val result = transcriber.transcribe()) {
        is TranscriptResult.Success -> result.text
        is TranscriptResult.Failure -> null
    }
}
