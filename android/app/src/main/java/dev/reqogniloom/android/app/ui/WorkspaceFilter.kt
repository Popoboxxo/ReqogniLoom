package dev.reqogniloom.android.app.ui

/**
 * Case-insensitive workspace filter for the settings picker.
 *
 * E2E 2026-12-04: a dev tenant exposed 366 workspaces; an unfiltered list pushed
 * the capture-key section off-screen (and made the list unusable).
 */
object WorkspaceFilter {

    fun matches(name: String, query: String): Boolean {
        val needle = query.trim()
        return needle.isEmpty() || name.contains(needle, ignoreCase = true)
    }
}
