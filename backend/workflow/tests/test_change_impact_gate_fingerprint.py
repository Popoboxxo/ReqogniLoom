"""S5.2b — the gate fingerprint re-check over the stored frontier.

The gate never re-walks the graph: it recomputes ``gate_fingerprint`` from the
run's ``visited_node_ids`` plus their incident edges, the current catalog and
the current policy. These tests pin the two axes that must invalidate it —
content edits and a suspect flip on a **non-root** frontier node — and the
fail-closed case of a capture row that vanished.
"""
from __future__ import annotations

import pytest

from application.change_impact_engine import ChangeImpactEngine
from application.tests._change_impact_engine_helpers import (
    add_affected_item,
    engine_env,
    make_artifact,
    make_link,
)
from persistence.models import Artifact
from persistence.tests.factories import make_requirement

pytestmark = pytest.mark.django_db


def _root_and_frontier(env):
    """Return ``(root, requirement)``: root is the change-set root, the
    requirement is a non-root frontier node one hop away."""
    requirement = make_requirement(env.workspace)
    root = make_artifact(env, "root")
    make_link(env, requirement.artifact, root, "derives-from")
    add_affected_item(env, root)
    return root, requirement


def test_fresh_run_rechecks_as_fresh() -> None:
    with engine_env() as env:
        _root_and_frontier(env)
        run = env.engine.analyze(env.cr.id, env.ctx)

        assert run.gate_fingerprint
        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is True


def test_content_edit_on_a_non_root_frontier_node_is_stale() -> None:
    with engine_env() as env:
        _root, requirement = _root_and_frontier(env)
        run = env.engine.analyze(env.cr.id, env.ctx)

        requirement.title = "edited after the run"
        requirement.save(update_fields=["title"])

        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is False


def test_suspect_flip_on_a_non_root_frontier_node_is_stale() -> None:
    with engine_env() as env:
        _root, requirement = _root_and_frontier(env)
        run = env.engine.analyze(env.cr.id, env.ctx)

        requirement.suspect = True
        requirement.save(update_fields=["suspect"])

        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is False


def test_missing_capture_row_is_stale() -> None:
    with engine_env() as env:
        _root, requirement = _root_and_frontier(env)
        run = env.engine.analyze(env.cr.id, env.ctx)

        Artifact.unscoped.filter(id=requirement.artifact_id).delete()

        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is False


def test_empty_stored_fingerprint_is_stale() -> None:
    with engine_env() as env:
        _root_and_frontier(env)
        run = env.engine.analyze(env.cr.id, env.ctx)
        run.gate_fingerprint = ""

        assert ChangeImpactEngine().recheck_gate_fingerprint(run) is False
