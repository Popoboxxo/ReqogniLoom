package dev.reqogniloom.android.feature.car

import android.content.Context
import android.content.Intent
import androidx.car.app.model.ListTemplate
import androidx.car.app.model.MessageTemplate
import androidx.car.app.model.PaneTemplate
import androidx.car.app.model.Template
import androidx.car.app.testing.TestCarContext
import androidx.test.core.app.ApplicationProvider
import org.junit.After
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * T1 harness (plan 2026-12-02, stage T1) with `androidx.car.app:app-testing` 1.7.0.
 *
 * The artifact has no `SessionController.Builder`; its model is
 * `TestCarContext.createCarContext(...)` → `CarAppService.onCreateSession()` →
 * `Session.setCarContextInternal(...)` → `Screen.onGetTemplate()`. Template
 * content/rules are asserted in [CarUxPolicyTest] and [CarTextTest]; this test
 * proves the Car App wiring and that the restriction gate selects the right
 * template family.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class CarTemplateTest {

    @After
    fun tearDown() {
        CarDependencies.installRestrictions(AlwaysRestricted)
    }

    @Test
    fun `the service creates a session whose first screen renders a car template`() {
        val template = firstTemplate()

        assertTrue(
            "expected a Car App template, got ${template::class.qualifiedName}",
            template is MessageTemplate || template is ListTemplate || template is PaneTemplate,
        )
    }

    @Test
    fun `a restricted host gets the one-tap template`() {
        CarDependencies.installRestrictions { true }

        assertTrue(firstTemplate() is MessageTemplate)
    }

    @Test
    fun `an unrestricted host gets the choice list`() {
        CarDependencies.installRestrictions { false }

        assertTrue(firstTemplate() is ListTemplate)
    }

    @Test
    fun `the host validator is exposed publicly`() {
        // An attached service: createHostValidator() reads the application info
        // (debuggable => ALLOW_ALL, release => the host allowlist, ANDROID-10).
        val service = Robolectric.buildService(ReqogniLoomCarAppService::class.java).create().get()

        assertNotNull(service.createHostValidator())
    }

    private fun firstTemplate(): Template {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val testCarContext = TestCarContext.createCarContext(context)

        val session = ReqogniLoomCarAppService().onCreateSession()
        session.setCarContextInternal(testCarContext)

        return session.onCreateScreen(Intent()).onGetTemplate()
    }
}
