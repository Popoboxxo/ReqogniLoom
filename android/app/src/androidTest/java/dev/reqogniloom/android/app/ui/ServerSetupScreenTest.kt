package dev.reqogniloom.android.app.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.reqogniloom.android.app.AppContainer
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * AC-1 on a real device: an invalid server URL shows the readable message and the
 * app does not crash. (The screen is pure UI; the container only touches
 * preferences — no network, no queue.)
 */
@RunWith(AndroidJUnit4::class)
class ServerSetupScreenTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun anInvalidUrlShowsTheMessageAndDoesNotCrash() {
        val context = ApplicationProvider.getApplicationContext<android.content.Context>()
        val container = AppContainer(context)

        compose.setContent {
            ReqogniLoomTheme {
                ServerSetupScreen(container = container, onSaved = {})
            }
        }

        compose.onNodeWithTag("server-url").performTextInput("not a url")
        compose.onNodeWithTag("server-save").performClick()

        compose.onNodeWithText(
            "Das ist keine gültige URL. Beispiel: https://reqlo.example.com",
        ).assertIsDisplayed()
    }
}
