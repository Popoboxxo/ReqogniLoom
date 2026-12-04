package dev.reqogniloom.android.feature.search

import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.reqogniloom.android.core.auth.AuthenticatedCaller
import dev.reqogniloom.android.core.auth.InMemorySecureStore
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiClient
import dev.reqogniloom.android.core.network.KtorClientFactory
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import okhttp3.OkHttpClient
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * A11Y-12: the first Compose UI test of a feature module. It pins the semantics
 * that TalkBack depends on — the route title is a heading, and the result line is
 * a live region (A11Y-11) — so a refactor that drops them fails here instead of
 * on a head unit.
 *
 * The screen renders without touching the network: [SearchViewModel] does nothing
 * until `search()` is called, so the repository is only constructed, never used.
 */
@RunWith(AndroidJUnit4::class)
class SearchScreenA11yTest {

    @get:Rule
    val compose = createComposeRule()

    private fun repository(): SearchRepository {
        val settings = SettingsStore(InMemorySecureStore())
        val http = OkHttpClient()
        val client = ApiClient({ null }, KtorClientFactory.create(http))
        val api = ReqogniLoomApi(user = client, capture = client)
        return SearchRepository(api, AuthenticatedCaller { false }, settings)
    }

    @Test
    fun theTitleIsAHeading() {
        compose.setContent { SearchScreen(repository = repository()) }

        compose.onNodeWithText("Suche")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Heading, Unit))
    }

    @Test
    fun theResultCountIsAPoliteLiveRegion() {
        compose.setContent { SearchScreen(repository = repository()) }

        compose.onNodeWithText("Keine Treffer").assert(
            SemanticsMatcher.expectValue(
                SemanticsProperties.LiveRegion,
                LiveRegionMode.Polite,
            ),
        )
    }
}
