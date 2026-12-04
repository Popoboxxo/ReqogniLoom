package dev.reqogniloom.android.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import dev.reqogniloom.android.app.AppContainer

/**
 * Host-change confirmation, rendered wherever the user can actually be when the
 * binding is blocked: the login screen and the settings screen.
 *
 * Before, the card existed only on the settings screen, which is reachable from
 * `HOME` only — while a blocked binding sends the user to `LOGIN`, and the shown
 * error said "confirm the host change" with no way to get there (ANDROID-09).
 */
@Composable
fun PendingHostBanner(
    container: AppContainer,
    modifier: Modifier = Modifier,
) {
    var pending by remember { mutableStateOf(container.pendingHostChange()) }
    val pendingHost = pending ?: return

    Card(
        modifier
            .fillMaxWidth()
            .testTag("pending-host-banner"),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                "Server oder Zertifikat haben sich geändert",
                style = MaterialTheme.typography.titleSmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive },
            )
            Text(
                "Neuer Host: ${pendingHost.host}. Ohne Bestätigung sendet die App nichts.",
                style = MaterialTheme.typography.bodySmall,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        container.confirmHostChange()
                        pending = container.pendingHostChange()
                    },
                    modifier = Modifier.testTag("pending-host-confirm"),
                ) { Text("Bestätigen") }
                OutlinedButton(
                    onClick = {
                        container.rejectHostChange()
                        pending = container.pendingHostChange()
                    },
                    modifier = Modifier.testTag("pending-host-reject"),
                ) { Text("Ablehnen") }
            }
        }
    }
}
