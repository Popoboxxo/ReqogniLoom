package dev.reqogniloom.android.feature.car

import androidx.car.app.CarContext
import androidx.car.app.Screen
import androidx.car.app.model.Action
import androidx.car.app.model.ItemList
import androidx.car.app.model.ListTemplate
import androidx.car.app.model.LongMessageTemplate
import androidx.car.app.model.MessageTemplate
import androidx.car.app.model.Pane
import androidx.car.app.model.PaneTemplate
import androidx.car.app.model.Row
import androidx.car.app.model.Template

/** Start screen: capture, resume interview, and (when allowed) the pending count. */
class CarHomeScreen(carContext: CarContext) : CarScreen(carContext) {

    override fun onGetTemplate(): Template {
        if (!plan.showRows) {
            // AC-9: restricted → TTS + one primary tap + "Später", no list.
            return MessageTemplate.Builder(CarText.prompt(0))
                .setTitle(CarText.TITLE)
                .setHeaderAction(Action.APP_ICON)
                .addAction(action(CarText.HOME_CAPTURE) {
                    screenManager.push(CarCaptureScreen(carContext))
                })
                .addAction(laterAction())
                .build()
        }

        // PaneTemplate rows may not carry click listeners (the 1.7.0 validator
        // rejects them: "A click listener is not allowed on the row"). A small
        // choice list is the supported template; AC-8 still caps it at two rows.
        val list = ItemList.Builder()
            .addItem(
                Row.Builder()
                    .setTitle(CarText.HOME_CAPTURE)
                    .setOnClickListener { screenManager.push(CarCaptureScreen(carContext)) }
                    .build(),
            )
            .addItem(
                Row.Builder()
                    .setTitle(CarText.HOME_INTERVIEW)
                    .setOnClickListener { screenManager.push(CarInterviewScreen(carContext)) }
                    .build(),
            )
            .build()

        return ListTemplate.Builder()
            .setTitle(CarText.TITLE)
            .setHeaderAction(Action.APP_ICON)
            .setSingleList(list)
            .build()
    }
}

/** Capture: one primary tap triggers on-device STT, then the shared capture path. */
class CarCaptureScreen(carContext: CarContext) : CarScreen(carContext) {

    private sealed interface State {
        data object Idle : State
        data object Listening : State
        data object Working : State
        data class Done(val result: CarCaptureResult) : State
        data class Failed(val message: String) : State
    }

    private var state: State = State.Idle
    private var pending: Int = 0

    init {
        launchGuarded(onFailure = { state = State.Failed(it) }) {
            pending = CarDependencies.capture?.pending() ?: 0
            invalidate()
        }
    }

    override fun onGetTemplate(): Template = when (val current = state) {
        State.Idle -> message(
            CarText.prompt(pending),
            primary = CarText.CAPTURE,
            onPrimary = ::startCapture,
            withLater = true,
        )

        State.Listening -> message(CarText.listening())

        State.Working -> message(CarText.working())

        is State.Done -> LongMessageTemplate.Builder(CarText.result(current.result))
            .setTitle(CarText.doneTitle())
            .setHeaderAction(Action.APP_ICON)
            .addAction(action(CarText.FINISH) { screenManager.pop() })
            .build()

        is State.Failed -> message(
            current.message,
            primary = CarText.CAPTURE,
            onPrimary = ::startCapture,
            withLater = true,
        )
    }

    private fun startCapture() {
        val gateway = CarDependencies.capture
        val voice = CarDependencies.voice
        if (gateway == null || voice == null) {
            state = State.Failed(CarText.notConfigured())
            invalidate()
            return
        }

        state = State.Listening
        announce(CarText.listening())
        invalidate()

        launchGuarded(onFailure = { state = State.Failed(it) }) {
            val text = voice.listen()
            if (text == null) {
                state = State.Failed(CarText.noSpeech())
                announce(CarText.noSpeech())
                invalidate()
                return@launchGuarded
            }

            state = State.Working
            invalidate()
            val result = gateway.capture(CarCaptureRequest(text))
            state = State.Done(result)
            announce(CarText.result(result))
            invalidate()
        }
    }

    private fun message(
        text: String,
        primary: String? = null,
        onPrimary: (() -> Unit)? = null,
        withLater: Boolean = false,
    ): Template {
        val builder = MessageTemplate.Builder(text)
            .setTitle(CarText.TITLE)
            .setHeaderAction(Action.APP_ICON)
        if (primary != null && onPrimary != null) {
            builder.addAction(action(primary, onPrimary))
        }
        if (withLater) builder.addAction(laterAction())
        return builder.build()
    }
}

/** Interview: TTS reads the question, one tap answers, "Später" keeps the session. */
class CarInterviewScreen(carContext: CarContext) : CarScreen(carContext) {

    private sealed interface State {
        data object Loading : State
        data class Asking(val snapshot: CarInterviewSnapshot) : State
        data object Listening : State
        data class Done(val message: String) : State
        data class Failed(val message: String) : State
    }

    private var state: State = State.Loading
    private var spokenQuestion: String? = null

    init {
        launchGuarded(onFailure = { state = State.Failed(it) }) {
            val snapshot = CarDependencies.interview?.resume()
            state = if (snapshot == null) {
                State.Failed(CarText.notConfigured())
            } else {
                State.Asking(snapshot)
            }
            invalidate()
        }
    }

    override fun onGetTemplate(): Template = when (val current = state) {
        State.Loading -> message(CarText.working())

        is State.Asking -> {
            val text = CarText.interviewPrompt(current.snapshot)
            if (current.snapshot.question != null && spokenQuestion != current.snapshot.question) {
                spokenQuestion = current.snapshot.question
                announce(current.snapshot.question)
            }
            message(
                text,
                primary = CarText.ANSWER,
                onPrimary = ::answer,
                withLater = true,
            )
        }

        State.Listening -> message(CarText.listening())

        is State.Done -> LongMessageTemplate.Builder(current.message)
            .setTitle(CarText.TITLE)
            .setHeaderAction(Action.APP_ICON)
            .addAction(action(CarText.ANSWER, ::answer))
            .addAction(laterAction())
            .build()

        is State.Failed -> message(
            current.message,
            primary = CarText.ANSWER,
            onPrimary = ::answer,
            withLater = true,
        )
    }

    private fun answer() {
        val gateway = CarDependencies.interview
        val voice = CarDependencies.voice
        if (gateway == null || voice == null) {
            state = State.Failed(CarText.notConfigured())
            invalidate()
            return
        }

        state = State.Listening
        invalidate()

        launchGuarded(onFailure = { state = State.Failed(it) }) {
            val text = voice.listen()
            if (text == null) {
                state = State.Failed(CarText.noSpeech())
                announce(CarText.noSpeech())
                invalidate()
                return@launchGuarded
            }

            state = State.Done(CarText.turnResult(gateway.answer(text)))
            invalidate()
        }
    }

    private fun message(
        text: String,
        primary: String? = null,
        onPrimary: (() -> Unit)? = null,
        withLater: Boolean = false,
    ): Template {
        val builder = MessageTemplate.Builder(text)
            .setTitle(CarText.TITLE)
            .setHeaderAction(Action.APP_ICON)
        if (primary != null && onPrimary != null) {
            builder.addAction(action(primary, onPrimary))
        }
        if (withLater) builder.addAction(laterAction())
        return builder.build()
    }
}

/** Shared session entry; kept public so the app-testing harness can construct it. */
class ReqogniLoomCarSession : androidx.car.app.Session() {
    override fun onCreateScreen(intent: android.content.Intent): Screen = CarHomeScreen(carContext)
}
