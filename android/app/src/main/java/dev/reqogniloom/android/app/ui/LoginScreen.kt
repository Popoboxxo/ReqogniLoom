package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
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
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer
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
        if (serverUrl?.insecureLoopback == true) {
            Text(
                "Achtung: unverschlüsseltes HTTP — nur für die lokale Entwicklung.",
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
            )
        }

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
                        is ApiResult.Success -> {
                            container.settings.username = username.trim()
                            password = ""
                            onLoggedIn()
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

        message?.let { Text(it, color = MaterialTheme.colorScheme.error) }

        TextButton(onClick = onChangeServer) { Text("Server ändern") }
    }
}
