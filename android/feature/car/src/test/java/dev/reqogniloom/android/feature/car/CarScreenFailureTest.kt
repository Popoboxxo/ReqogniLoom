package dev.reqogniloom.android.feature.car

import android.content.Context
import android.os.Looper
import androidx.car.app.OnDoneCallback
import androidx.car.app.model.MessageTemplate
import androidx.car.app.testing.TestCarContext
import androidx.test.core.app.ApplicationProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * H-116: an exception escaping a capture/answer coroutine left the car screen
 * on "Wird gespeichert …" forever (or crashed the app). The guarded launch must
 * turn it into the failure template instead.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class CarScreenFailureTest {

    @Before
    fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher())
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
        CarDependencies.clear()
    }

    @Test
    fun `a throwing capture gateway renders the failure template`() {
        CarDependencies.install(
            capture = object : CarCaptureGateway {
                override suspend fun capture(request: CarCaptureRequest): CarCaptureResult =
                    throw IllegalStateException("server unreachable")

                override suspend fun pending(): Int = 0
            },
            interview = null,
            voice = object : CarVoiceInput {
                override suspend fun listen(): String = "Notiz"
            },
        )
        val screen = CarCaptureScreen(carContext())

        clickPrimary(screen.onGetTemplate() as MessageTemplate)

        val rendered = screen.onGetTemplate() as MessageTemplate
        assertEquals(CarText.unexpectedFailure(), rendered.message.toString())
    }

    @Test
    fun `a throwing interview gateway renders the failure template`() {
        CarDependencies.install(
            capture = null,
            interview = object : CarInterviewGateway {
                override suspend fun resume(): CarInterviewSnapshot? = null

                override suspend fun answer(text: String): CarTurnResult =
                    throw IllegalStateException("offline")
            },
            voice = object : CarVoiceInput {
                override suspend fun listen(): String = "Antwort"
            },
        )
        val screen = CarInterviewScreen(carContext())

        // resume() returns null -> Asking is impossible; answer from the failed state.
        clickPrimary(screen.onGetTemplate() as MessageTemplate)

        val rendered = screen.onGetTemplate() as MessageTemplate
        assertEquals(CarText.unexpectedFailure(), rendered.message.toString())
    }

    private fun carContext(): TestCarContext =
        TestCarContext.createCarContext(ApplicationProvider.getApplicationContext<Context>())

    private fun clickPrimary(template: MessageTemplate) {
        template.actions.first().onClickDelegate?.sendClick(object : OnDoneCallback {})
        shadowOf(Looper.getMainLooper()).idle()
    }
}
