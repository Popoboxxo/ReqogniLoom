package dev.reqogniloom.android.feature.search

import androidx.compose.foundation.clickable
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
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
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
fun SearchScreen(
    repository: SearchRepository,
    modifier: Modifier = Modifier,
) {
    val viewModel: SearchViewModel = viewModel(
        factory = viewModelFactory { initializer { SearchViewModel(repository) } },
    )
    val state by viewModel.state.collectAsState()

    Column(
        modifier = modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            "Suche",
            style = MaterialTheme.typography.headlineSmall,
            modifier = Modifier.semantics { heading() },
        )

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(
                value = state.query,
                onValueChange = viewModel::onQueryChanged,
                label = { Text("Suchbegriff") },
                modifier = Modifier
                    .weight(1f)
                    .testTag("search-query"),
            )
            Button(
                onClick = viewModel::search,
                enabled = !state.loading,
                modifier = Modifier.testTag("search-submit"),
            ) { Text("Suchen") }
        }

        Text(
            if (state.hits.isEmpty()) {
                "Keine Treffer"
            } else {
                "${state.hits.size} von ${state.totalCount} Treffern (max. 5)"
            },
            style = MaterialTheme.typography.labelMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )

        if (state.degraded) {
            Text(
                "Die semantische Suche ist eingeschränkt.",
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
        viewModel.message()?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
            )
        }

        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items(state.hits, key = { it.id }) { hit ->
                Card(
                    Modifier
                        .fillMaxWidth()
                        .clickable { viewModel.open(hit) },
                ) {
                    Column(Modifier.padding(12.dp)) {
                        Text(hit.title.ifBlank { hit.artifactType }, style = MaterialTheme.typography.titleSmall)
                        Text(
                            "${hit.artifactType} · ${hit.status}",
                            style = MaterialTheme.typography.labelSmall,
                        )
                        Text(hit.description, style = MaterialTheme.typography.bodySmall, maxLines = 2)
                    }
                }
            }
        }
    }

    state.selected?.let { hit ->
        AlertDialog(
            onDismissRequest = viewModel::closeDetail,
            title = { Text(hit.title.ifBlank { hit.artifactType }) },
            text = {
                Column {
                    Text("Typ: ${hit.artifactType}")
                    Text("Status: ${hit.status}")
                    if (hit.outdated) Text("Veraltet (outdated)")
                    Text(hit.description)
                }
            },
            confirmButton = {
                TextButton(onClick = viewModel::closeDetail) { Text("Schließen") }
            },
        )
    }
}
