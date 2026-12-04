package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import dev.reqogniloom.android.app.AppContainer
import dev.reqogniloom.android.core.auth.SessionState
import dev.reqogniloom.android.feature.capture.CaptureScreen
import dev.reqogniloom.android.feature.interview.InterviewScreen
import dev.reqogniloom.android.feature.search.SearchScreen

private object Routes {
    const val SETUP = "setup"
    const val LOGIN = "login"
    const val HOME = "home"
    const val CAPTURE = "capture"
    const val INTERVIEW = "interview"
    const val SEARCH = "search"
    const val SETTINGS = "settings"
}

/**
 * Root switch on the persisted session: a restart keeps the session (P1.3), a
 * logout returns to login (AC-11) — both without a manual navigation call,
 * because the [SessionState] flow re-renders this composable.
 */
@Composable
fun AppNavHost(container: AppContainer) {
    val session by container.auth.session.collectAsState()

    LaunchedEffect(Unit) {
        if (session is SessionState.Unknown) container.auth.bootstrap()
    }

    when (session) {
        is SessionState.Unknown -> LoadingScreen()

        is SessionState.LoggedIn -> MainNav(container, startDestination = Routes.HOME)

        is SessionState.LoggedOut -> MainNav(
            container,
            startDestination = if (container.serverUrl == null) Routes.SETUP else Routes.LOGIN,
        )
    }
}

@Composable
private fun LoadingScreen() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Text("Sitzung wird geprüft …")
    }
}

@Composable
private fun MainNav(container: AppContainer, startDestination: String) {
    val navController = rememberNavController()

    NavHost(navController = navController, startDestination = startDestination) {
        composable(Routes.SETUP) {
            ServerSetupScreen(
                container = container,
                onSaved = {
                    navController.navigate(Routes.LOGIN) {
                        popUpTo(Routes.SETUP) { inclusive = true }
                    }
                },
            )
        }

        composable(Routes.LOGIN) {
            LoginScreen(
                container = container,
                onLoggedIn = { /* the session flow switches the root */ },
                onChangeServer = { navController.navigate(Routes.SETUP) },
            )
        }

        composable(Routes.HOME) {
            HomeScreen(
                container = container,
                onCapture = { navController.navigate(Routes.CAPTURE) },
                onInterview = { navController.navigate(Routes.INTERVIEW) },
                onSearch = { navController.navigate(Routes.SEARCH) },
                onSettings = { navController.navigate(Routes.SETTINGS) },
            )
        }

        composable(Routes.CAPTURE) {
            CaptureScreen(
                repository = container.captureRepository,
                transcriber = container.transcriber,
                onOpenSettings = { navController.navigate(Routes.SETTINGS) },
            )
        }

        composable(Routes.INTERVIEW) {
            val workspaceId = container.settings.workspaceId
            if (workspaceId == null) {
                MissingWorkspaceNotice()
            } else {
                InterviewScreen(
                    repository = container.interviewRepository,
                    workspaceId = workspaceId,
                )
            }
        }

        composable(Routes.SEARCH) {
            SearchScreen(repository = container.searchRepository)
        }

        composable(Routes.SETTINGS) {
            SettingsScreen(
                container = container,
                onLoggedOut = { /* the session flow switches the root */ },
            )
        }
    }
}

@Composable
private fun MissingWorkspaceNotice() {
    Text(
        "Bitte zuerst in den Einstellungen einen Workspace wählen.",
        modifier = Modifier.padding(24.dp),
    )
}
