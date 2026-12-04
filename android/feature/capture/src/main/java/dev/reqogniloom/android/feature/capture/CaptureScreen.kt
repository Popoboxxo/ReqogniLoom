package dev.reqogniloom.android.feature.capture

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import dev.reqogniloom.android.core.speech.SpeechTranscriber

@Composable
fun CaptureScreen(
    repository: CaptureRepository,
    transcriber: SpeechTranscriber,
    onOpenSettings: () -> Unit = {},
    modifier: Modifier = Modifier,
) {
    val viewModel: CaptureViewModel = viewModel(
        factory = viewModelFactory {
            initializer { CaptureViewModel(repository, transcriber) }
        },
    )
    val state by viewModel.state.collectAsState()
    val context = LocalContext.current
    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) viewModel.transcribe() else viewModel.onMicrophoneDenied()
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            "Sprachnotiz",
            style = MaterialTheme.typography.headlineSmall,
            modifier = Modifier.semantics { heading() },
        )
        Text(
            when (state.phase) {
                CapturePhase.RECORDING -> "Aufnahme läuft …"
                CapturePhase.SUBMITTING -> "Wird gesendet …"
                CapturePhase.DONE -> "Fertig"
                CapturePhase.QUEUED -> "Lokal gespeichert"
                CapturePhase.FAILED -> "Nicht übertragen"
                CapturePhase.IDLE -> "Text prüfen und senden"
            },
            style = MaterialTheme.typography.bodyMedium,
            // The phase changes without a focus move: TalkBack only announces
            // live regions, so the status must be one (A11Y-11).
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )

        OutlinedTextField(
            value = state.text,
            onValueChange = viewModel::onTextChanged,
            label = { Text("Transkript") },
            minLines = 3,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("capture-text"),
        )

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(
                onClick = {
                    val granted = ContextCompat.checkSelfPermission(
                        context,
                        Manifest.permission.RECORD_AUDIO,
                    ) == PackageManager.PERMISSION_GRANTED
                    if (granted) {
                        viewModel.transcribe()
                    } else {
                        permissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                    }
                },
                enabled = state.phase != CapturePhase.RECORDING &&
                    state.phase != CapturePhase.SUBMITTING,
                modifier = Modifier.testTag("capture-record"),
            ) { Text("Aufnehmen") }

            Button(
                onClick = viewModel::submit,
                enabled = state.text.isNotBlank() && state.phase != CapturePhase.SUBMITTING,
                modifier = Modifier.testTag("capture-submit"),
            ) { Text("Senden") }

            OutlinedButton(
                onClick = viewModel::saveForLater,
                enabled = state.text.isNotBlank() && state.phase != CapturePhase.SUBMITTING,
                modifier = Modifier.testTag("capture-later"),
            ) { Text("Später senden") }
        }

        state.notice?.let { notice ->
            Card(Modifier.fillMaxWidth()) {
                Text(
                    notice,
                    Modifier
                        .padding(12.dp)
                        // Errors/notices appear conditionally — announce them
                        // immediately instead of waiting for a focus change.
                        .semantics { liveRegion = LiveRegionMode.Assertive },
                )
            }
        }

        if (state.captureKeyRejected && !state.captureKeyReady) {
            OutlinedButton(
                onClick = onOpenSettings,
                modifier = Modifier.testTag("capture-renew-key"),
            ) { Text("Capture-Schlüssel neu einrichten") }
        }

        Text(
            "${state.pending} in der Warteschlange · ${state.conflicts.size} Konflikte" +
                if (state.captureKeyReady) "" else " · Capture-Schlüssel fehlt",
            style = MaterialTheme.typography.labelMedium,
        )

        if (state.conflicts.isEmpty()) {
            Spacer(Modifier.height(8.dp))
            Text(
                "Konflikte erscheinen hier und gehen nie verloren.",
                style = MaterialTheme.typography.bodySmall,
            )
        } else {
            Text(
                "Konflikte",
                style = MaterialTheme.typography.titleMedium,
                modifier = Modifier.semantics { heading() },
            )
            LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(state.conflicts, key = { it.id }) { item ->
                    ConflictRow(
                        text = item.text,
                        error = item.reason,
                        onResend = { viewModel.resend(item.id) },
                        onDiscard = { viewModel.discard(item.id) },
                    )
                }
            }
        }
    }
}

@Composable
private fun ConflictRow(
    text: String,
    error: String?,
    onResend: () -> Unit,
    onDiscard: () -> Unit,
) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                error ?: "Server hat den Eintrag abgelehnt",
                style = MaterialTheme.typography.titleSmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
            Text(text, style = MaterialTheme.typography.bodySmall, maxLines = 4)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onResend) { Text("Erneut senden") }
                OutlinedButton(onClick = onDiscard) { Text("Verwerfen") }
            }
        }
    }
}
