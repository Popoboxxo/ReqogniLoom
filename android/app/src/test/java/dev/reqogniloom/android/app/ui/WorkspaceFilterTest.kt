package dev.reqogniloom.android.app.ui

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WorkspaceFilterTest {

    @Test
    fun `blank query matches everything`() {
        assertTrue(WorkspaceFilter.matches("e2e-isolated", ""))
        assertTrue(WorkspaceFilter.matches("e2e-isolated", "   "))
    }

    @Test
    fun `matching is case-insensitive and substring based`() {
        assertTrue(WorkspaceFilter.matches("e2e-isolated-1796", "E2E"))
        assertTrue(WorkspaceFilter.matches("e2e-isolated-1796", "1796"))
        assertFalse(WorkspaceFilter.matches("e2e-isolated-1796", "prod"))
    }

    @Test
    fun `surrounding whitespace in the query is ignored`() {
        assertTrue(WorkspaceFilter.matches("Portal", "  portal "))
    }
}
