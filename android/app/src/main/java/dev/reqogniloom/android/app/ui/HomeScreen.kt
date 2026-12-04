package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer

@Composable
fun HomeScreen(
    container: AppContainer,
    onCapture: () -> Unit,
    onInterview: () -> Unit,
    onSearch: () -> Unit,
    onSettings: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val workspace = container.settings.workspaceName ?: "kein Workspace gewählt"
    val pending by produceState(initialValue = 0) {
        value = container.captureRepository.pendingCount()
    }
    val credential = container.captureCredential()
    val captureKeyExpired = credential != null && container.captureKeyExpired()

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("ReqogniLoom", style = MaterialTheme.typography.headlineMedium)
        Text("Workspace: $workspace", style = MaterialTheme.typography.bodyMedium)
        Text(
            if (pending == 0) {
                "Nichts in der Warteschlange."
            } else {
                "$pending Eintrag/Einträge warten auf Verbindung."
            },
            style = MaterialTheme.typography.bodySmall,
        )

        if (credential == null) {
            Text(
                "Kein Capture-Schlüssel: Notizen werden nur lokal gespeichert.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        } else if (captureKeyExpired) {
            Text(
                "Capture-Schlüssel abgelaufen — in den Einstellungen erneuern.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.error,
            )
        }

        Button(
            onClick = onCapture,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("home-capture"),
        ) { Text("Sprachnotiz") }

        Button(
            onClick = onInterview,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("home-interview"),
        ) { Text("Interview fortsetzen") }

        Button(
            onClick = onSearch,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("home-search"),
        ) { Text("Suchen") }

        OutlinedButton(
            onClick = onSettings,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("home-settings"),
        ) { Text("Einstellungen") }
    }
}
