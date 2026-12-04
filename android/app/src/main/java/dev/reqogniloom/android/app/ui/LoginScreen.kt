package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer
import dev.reqogniloom.android.core.auth.LoginOutcome
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.UserFacingText
import kotlinx.coroutines.launch

@Composable
fun LoginScreen(
    container: AppContainer,
    onLoggedIn: () -> Unit,
    onChangeServer: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var username by remember { mutableStateOf(container.settings.username.orEmpty()) }
    var password by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var challenge by remember { mutableStateOf<String?>(null) }
    var enrollmentRequired by remember { mutableStateOf(false) }
    var mfaInput by remember { mutableStateOf("") }
    var useRecoveryCode by remember { mutableStateOf(false) }
    // A logout can fail to revoke the capture key; that is reported here
    // because the settings screen is already gone when it happens (ANDROID-01).
    val logoutWarning = remember { container.takeLogoutWarning() }
    val scope = rememberCoroutineScope()
    val serverUrl = container.serverUrl

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Anmelden", style = MaterialTheme.typography.headlineMedium)
        Text("Server: ${serverUrl?.value ?: "–"}", style = MaterialTheme.typography.bodySmall)
        if (serverUrl?.insecureHttp == true) {
            Text(
                "Achtung: unverschlüsseltes HTTP — nur für die lokale Entwicklung.",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
            )
        }

        // ANDROID-09: a blocked host binding sends the user here, so the
        // confirmation card must be reachable from here too.
        PendingHostBanner(container)

        logoutWarning?.let {
            Text(
                it,
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }

        val activeChallenge = challenge
        if (activeChallenge == null) {
            OutlinedTextField(
                value = username,
                onValueChange = { username = it },
                label = { Text("Benutzername") },
                singleLine = true,
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag("login-username"),
            )
            OutlinedTextField(
                value = password,
                onValueChange = { password = it },
                label = { Text("Passwort") },
                singleLine = true,
                visualTransformation = PasswordVisualTransformation(),
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag("login-password"),
            )

            Button(
                onClick = {
                    scope.launch {
                        busy = true
                        message = null
                        when (val result = container.auth.login(username.trim(), password)) {
                            is ApiResult.Success -> when (val outcome = result.value) {
                                is LoginOutcome.LoggedIn -> {
                                    container.settings.username = username.trim()
                                    password = ""
                                    onLoggedIn()
                                }

                                is LoginOutcome.SecondFactorRequired -> {
                                    // Password accepted, but no session exists yet.
                                    challenge = outcome.challenge
                                    enrollmentRequired = outcome.enrollment
                                    password = ""
                                    mfaInput = ""
                                    message = if (outcome.enrollment) {
                                        "Für dieses Konto muss zuerst ein zweiter Faktor " +
                                            "eingerichtet werden. Bitte im Web erledigen und " +
                                            "danach erneut anmelden."
                                    } else {
                                        null
                                    }
                                }
                            }

                            is ApiResult.Failure ->
                                message = UserFacingText.messageFor(result.error)
                        }
                        busy = false
                    }
                },
                enabled = !busy && username.isNotBlank() && password.isNotEmpty(),
                modifier = Modifier.testTag("login-submit"),
            ) { Text(if (busy) "Anmelden …" else "Anmelden") }
        } else {
            Text(
                "Zwei-Faktor-Bestätigung",
                style = MaterialTheme.typography.titleMedium,
            )

            if (enrollmentRequired) {
                Text(
                    "Ein zweiter Faktor muss zuerst im Web eingerichtet werden. " +
                        "Danach ist die Anmeldung hier mit dem Code möglich.",
                    style = MaterialTheme.typography.bodySmall,
                )
            } else {
                OutlinedTextField(
                    value = mfaInput,
                    onValueChange = { mfaInput = it },
                    label = {
                        Text(if (useRecoveryCode) "Wiederherstellungscode" else "Code")
                    },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(
                        keyboardType = if (useRecoveryCode) {
                            KeyboardType.Text
                        } else {
                            KeyboardType.Number
                        },
                    ),
                    modifier = Modifier
                        .fillMaxWidth()
                        .testTag("login-mfa-code"),
                )

                Button(
                    onClick = {
                        scope.launch {
                            busy = true
                            message = null
                            val code = mfaInput.trim()
                            val result = container.auth.completeMfa(
                                challenge = activeChallenge,
                                code = if (useRecoveryCode) null else code,
                                recoveryCode = if (useRecoveryCode) code else null,
                            )
                            when (result) {
                                is ApiResult.Success -> {
                                    container.settings.username = username.trim()
                                    challenge = null
                                    mfaInput = ""
                                    onLoggedIn()
                                }

                                is ApiResult.Failure -> {
                                    message = UserFacingText.messageFor(result.error)
                                    mfaInput = ""
                                    // A used/expired challenge cannot be retried:
                                    // fall back to the password step.
                                    if (result.error.code == "MFA_CHALLENGE_INVALID") {
                                        challenge = null
                                    }
                                }
                            }
                            busy = false
                        }
                    },
                    enabled = !busy && mfaInput.isNotBlank(),
                    modifier = Modifier.testTag("login-mfa-submit"),
                ) { Text(if (busy) "Prüfen …" else "Bestätigen") }

                TextButton(
                    onClick = {
                        useRecoveryCode = !useRecoveryCode
                        mfaInput = ""
                    },
                ) {
                    Text(
                        if (useRecoveryCode) {
                            "Code aus der Authenticator-App verwenden"
                        } else {
                            "Wiederherstellungscode verwenden"
                        },
                    )
                }
            }

            TextButton(
                onClick = {
                    challenge = null
                    mfaInput = ""
                    message = null
                },
            ) { Text("Zurück zur Anmeldung") }
        }

        message?.let {
            Text(
                it,
                color = MaterialTheme.colorScheme.error,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
            )
        }

        TextButton(onClick = onChangeServer) { Text("Server ändern") }
    }
}
