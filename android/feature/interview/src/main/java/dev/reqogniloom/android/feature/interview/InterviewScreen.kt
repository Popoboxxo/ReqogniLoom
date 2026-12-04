package dev.reqogniloom.android.feature.interview

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory

@Composable
fun InterviewScreen(
    repository: InterviewRepository,
    workspaceId: String,
    modifier: Modifier = Modifier,
) {
    val viewModel: InterviewViewModel = viewModel(
        factory = viewModelFactory {
            initializer { InterviewViewModel(repository, workspaceId) }
        },
    )
    val state by viewModel.state.collectAsState()
    var answer by remember { mutableStateOf("") }
    var confirmFormalize by remember { mutableStateOf(false) }

    LaunchedEffect(workspaceId) { viewModel.resume() }

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            "Interview",
            style = MaterialTheme.typography.headlineSmall,
            modifier = Modifier.semantics { heading() },
        )
        Text(
            "Status: ${state.status.ifBlank { "–" }} · Puffer ${state.buffered}/${state.bufferLimit}",
            style = MaterialTheme.typography.labelMedium,
            // Answering changes this line without moving focus (A11Y-11).
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )

        if (state.loading) {
            Text("Session wird geladen …")
        }

        LazyColumn(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(state.messages) { message ->
                Card(Modifier.fillMaxWidth()) {
                    Text(
                        (if (message.fromUser) "Du: " else "Frage: ") + message.text,
                        Modifier.padding(12.dp),
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
            }
        }

        state.notice?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
            )
        }

        OutlinedTextField(
            value = answer,
            onValueChange = { answer = it },
            label = { Text("Antwort zur letzten Frage") },
            minLines = 2,
            modifier = Modifier
                .fillMaxWidth()
                .testTag("interview-answer"),
        )

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = {
                    viewModel.send(answer)
                    answer = ""
                },
                enabled = answer.isNotBlank(),
                modifier = Modifier.testTag("interview-send"),
            ) { Text("Senden") }

            OutlinedButton(onClick = viewModel::loadProposal) { Text("Vorschlag") }

            OutlinedButton(
                onClick = { confirmFormalize = true },
                enabled = !state.proposal.isNullOrEmpty() && !state.proposalIncomplete,
                modifier = Modifier.testTag("interview-formalize"),
            ) { Text("Formalisieren") }
        }

        if (state.proposalIncomplete) {
            Text(
                "Der Vorschlag ist noch unvollständig — es fehlen Pflichtfelder.",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        if (state.buffered > 0) {
            OutlinedButton(onClick = viewModel::drain) { Text("Jetzt synchronisieren") }
        }
    }

    if (confirmFormalize) {
        AlertDialog(
            onDismissRequest = { confirmFormalize = false },
            title = { Text("Artefakte anlegen?") },
            text = {
                Text(
                    "Der Vorschlag wird jetzt als Entwurf angelegt. " +
                        "Das ist nur am Schreibtisch und nur online möglich.",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmFormalize = false
                        viewModel.formalize()
                    },
                ) { Text("Anlegen") }
            },
            dismissButton = {
                TextButton(onClick = { confirmFormalize = false }) { Text("Abbrechen") }
            },
        )
    }
}
