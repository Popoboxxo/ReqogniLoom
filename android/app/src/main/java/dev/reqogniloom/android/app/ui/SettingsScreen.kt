package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.UserFacingText
import dev.reqogniloom.android.core.network.WorkspaceDto
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.launch

@Composable
fun SettingsScreen(
    container: AppContainer,
    onLoggedOut: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val scope = rememberCoroutineScope()
    var workspaces by remember { mutableStateOf<List<WorkspaceDto>>(emptyList()) }
    var message by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var credential by remember { mutableStateOf(container.captureCredential()) }
    var selectedWorkspace by remember { mutableStateOf(container.settings.workspaceId) }
    var workspaceFilter by remember { mutableStateOf("") }

    LaunchedEffect(Unit) {
        when (val result = container.workspaces()) {
            is ApiResult.Success -> {
                workspaces = result.value
                if (container.settings.workspaceId == null) {
                    result.value.firstOrNull()?.let {
                        selectedWorkspace = it.id
                        container.settings.workspaceId = it.id
                        container.settings.workspaceName = it.name
                    }
                }
            }
            is ApiResult.Failure -> message = UserFacingText.messageFor(result.error)
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("Einstellungen", style = MaterialTheme.typography.headlineMedium)
        Text("Server: ${container.serverUrl?.value ?: "–"}", style = MaterialTheme.typography.bodySmall)

        PendingHostBanner(container)

        // A queue that had to be recreated (lost passphrase / corrupt DB) must
        // not be silent (ANDROID-14).
        container.queueOpenWarning?.let {
            Text(
                it,
                color = MaterialTheme.colorScheme.error,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }

        Text("Capture-Schlüssel", style = MaterialTheme.typography.titleMedium)
        if (credential == null) {
            Text(
                "Nicht eingerichtet. Ohne Schlüssel wird jede Notiz nur lokal gespeichert.",
                style = MaterialTheme.typography.bodySmall,
            )
        } else {
            val until = Instant.ofEpochMilli(credential!!.expiresAtMillis)
                .atZone(ZoneId.systemDefault())
                .toLocalDate()
            Text("Aktiv bis $until · Workspace ${credential!!.workspaceId.take(8)}…")
        }

        Button(
            onClick = {
                val workspaceId = selectedWorkspace ?: return@Button
                scope.launch {
                    busy = true
                    message = null
                    when (
                        val result = container.enrollCaptureKey(
                            workspaceId = workspaceId,
                            userLabel = container.settings.username ?: "user",
                        )
                    ) {
                        is ApiResult.Success -> {
                            credential = result.value
                            message = "Capture-Schlüssel eingerichtet."
                        }
                        is ApiResult.Failure -> message = UserFacingText.messageFor(result.error)
                    }
                    busy = false
                }
            },
            enabled = !busy && selectedWorkspace != null,
            modifier = Modifier.testTag("settings-enroll"),
        ) { Text("Schlüssel einrichten") }

        if (credential != null) {
            OutlinedButton(
                onClick = {
                    scope.launch {
                        busy = true
                        message = null
                        when (val result = container.revokeCaptureKey()) {
                            is ApiResult.Success -> message = "Capture-Schlüssel widerrufen."
                            // A failed revoke keeps the key so it can be retried
                            // instead of leaving a valid key unusable (ANDROID-01).
                            is ApiResult.Failure ->
                                message = UserFacingText.messageFor(result.error)
                        }
                        credential = container.captureCredential()
                        busy = false
                    }
                },
                modifier = Modifier.testTag("settings-revoke"),
            ) { Text("Schlüssel widerrufen") }
        }

        message?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }

        // The picker comes AFTER the capture block on purpose: a tenant with many
        // workspaces must not push the key enrolment off-screen (E2E 2026-12-04).
        Text("Workspace", style = MaterialTheme.typography.titleMedium)
        if (workspaces.isEmpty()) {
            Text("Keine Workspaces geladen.", style = MaterialTheme.typography.bodySmall)
        } else {
            OutlinedTextField(
                value = workspaceFilter,
                onValueChange = { workspaceFilter = it },
                label = { Text("Workspace suchen") },
                singleLine = true,
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag("settings-workspace-filter"),
            )

            val matching = workspaces.filter { WorkspaceFilter.matches(it.name, workspaceFilter) }
            val selected = workspaces.firstOrNull { it.id == selectedWorkspace }
            val candidates = (listOfNotNull(selected) + matching).distinctBy { it.id }
            val shown = candidates.take(MAX_VISIBLE_WORKSPACES)
            val hidden = candidates.size - shown.size

            Text(
                "${workspaces.size} Workspaces · ${shown.size} angezeigt" +
                    if (hidden > 0) " ($hidden weitere — Filter nutzen)" else "",
                style = MaterialTheme.typography.bodySmall,
            )
            if (matching.isEmpty()) {
                Text("Kein Workspace passt zum Filter.", style = MaterialTheme.typography.bodySmall)
            }

            shown.forEach { workspace ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    RadioButton(
                        selected = selectedWorkspace == workspace.id,
                        onClick = {
                            val previous = selectedWorkspace
                            selectedWorkspace = workspace.id
                            container.settings.workspaceId = workspace.id
                            container.settings.workspaceName = workspace.name
                            if (previous != workspace.id) {
                                scope.launch {
                                    // The capture key is fenced to one workspace:
                                    // switching makes it useless, so drop it and
                                    // force re-enrolment (ANDROID-11).
                                    val current = container.captureCredential()
                                    if (current != null && current.workspaceId != workspace.id) {
                                        container.revokeCaptureKey()
                                        credential = container.captureCredential()
                                        message = "Workspace gewechselt — Capture-Schlüssel " +
                                            "bitte neu einrichten."
                                    }
                                }
                            }
                        },
                    )
                    Text(workspace.name)
                }
            }
        }

        OutlinedButton(
            onClick = {
                scope.launch {
                    // The outcome matters: a capture key that could not be revoked
                    // stays valid server-side, so the user is told on the login
                    // screen (which is where the session flow puts them next).
                    val outcome = container.logout()
                    message = if (outcome.captureKeyRetained) {
                        "Der Capture-Schlüssel konnte nicht widerrufen werden."
                    } else {
                        "Abgemeldet."
                    }
                    onLoggedOut()
                }
            },
            modifier = Modifier.testTag("settings-logout"),
        ) { Text("Abmelden (löscht Queue und Schlüssel)") }
    }
}

/** Bound for the picker list; the filter makes the rest reachable (E2E 2026-12-04). */
private const val MAX_VISIBLE_WORKSPACES = 25
