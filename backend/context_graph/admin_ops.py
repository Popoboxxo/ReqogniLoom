"""Full rebuild facade for the Workspace Context Graph (Issue #377, Task 8).

Why this module still exists after Issue #2729:

- it is the stable import path used by the Celery task
  (``context_graph.tasks.rebuild_workspace_graph_task``) and the management
  command (``manage.py rebuild_context_graph``);
- the actual rebuild use case now lives behind
  :meth:`context_graph.port.ContextGraphPort.rebuild_workspace`, so an
  alternative graph backend can replace the whole iteration/projection
  strategy without editing the task or command.

The default Postgres adapter keeps the exact prior orchestration (iterate
every Artifact, re-run enabled generators via
``ContextGraphProjector._reproject_artifact``, per-artifact error isolation,
settings-row statistics) — it was moved, not redesigned.
"""
from __future__ import annotations

import logging
from uuid import UUID

from context_graph.port import RebuildOutcome, get_context_graph_port

logger = logging.getLogger(__name__)

#: Backwards-compatible name for callers/tests importing ``RebuildResult``
#: from this module. The port contract's canonical type is
#: :class:`context_graph.port.RebuildOutcome`; fields are identical.
RebuildResult = RebuildOutcome


def rebuild_workspace_graph(workspace_id: UUID) -> RebuildOutcome:
    """Rebuild the workspace graph through the active ContextGraphPort.

    The default Postgres implementation does NOT create a
    WorkspaceContextSettings row when one is missing — "missing row = feature
    off" for the scheduled/admin rebuild path; only the request-level manual
    rebuild seam (``context_service.trigger_manual_rebuild``) creates the row
    up front with safe defaults (#2725).
    """
    return get_context_graph_port().rebuild_workspace(UUID(str(workspace_id)))


__all__ = ["RebuildOutcome", "RebuildResult", "rebuild_workspace_graph"]
