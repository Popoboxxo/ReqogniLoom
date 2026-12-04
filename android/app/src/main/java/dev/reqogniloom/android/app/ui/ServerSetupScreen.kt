package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer
import dev.reqogniloom.android.core.network.ServerUrl
import kotlinx.coroutines.launch

/**
 * AC-1: freely configurable server URL with an understandable message on a bad
 * URL and no crash. Validation happens in [ServerUrl]; this screen only renders.
 */
@Composable
fun ServerSetupScreen(
    container: AppContainer,
    onSaved: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var raw by remember { mutableStateOf(container.serverUrl?.value.orEmpty()) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text("ReqogniLoom", style = MaterialTheme.typography.headlineMedium)
        Text("Server einrichten", style = MaterialTheme.typography.titleMedium)
        Text(
            "Die App verbindet sich mit deiner eigenen Instanz. Beim ersten " +
                "Verbinden werden Host und Zertifikat gebunden.",
            style = MaterialTheme.typography.bodySmall,
        )

        OutlinedTextField(
            value = raw,
            onValueChange = {
                raw = it
                error = null
            },
            label = { Text("Server-URL") },
            placeholder = { Text("https://reqlo.example.com") },
            singleLine = true,
            modifier = Modifier.testTag("server-url"),
        )

        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }

        Button(
            onClick = {
                val parsed = ServerUrl.parse(raw)
                if (parsed.isFailure) {
                    error = parsed.exceptionOrNull()?.message ?: "Ungültige URL."
                } else {
                    // Clearing key + queue opens the encrypted database, so it
                    // must not run on the main thread (ANDROID-12).
                    scope.launch {
                        container.setServerUrl(parsed.getOrThrow())
                        onSaved()
                    }
                }
            },
            modifier = Modifier.testTag("server-save"),
        ) { Text("Speichern") }
    }
}
