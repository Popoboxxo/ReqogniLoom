"""D6: the capture type matrix covers every Artifact-backed type.

The matrix is code, not prose: ``CAPTURE_CREATE_TYPES`` plus
``CAPTURE_TYPE_GAPS`` must name exactly the types in
``persistence.artifact_backing.ARTIFACT_TYPE_MODELS``. Adding a new artifact type
without a capture decision (support it, or record why not) fails here instead of
silently missing from chat capture.
"""
from __future__ import annotations

from application.capture_service import CAPTURE_CREATE_TYPES, CAPTURE_TYPE_GAPS
from application.interview_artifact_adapters import ARTIFACT_CREATION_ADAPTERS
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS


def test_matrix_covers_every_artifact_backed_type() -> None:
    assert set(CAPTURE_CREATE_TYPES) | set(CAPTURE_TYPE_GAPS) == set(ARTIFACT_TYPE_MODELS)


def test_a_type_is_never_supported_and_a_gap_at_once() -> None:
    assert not set(CAPTURE_CREATE_TYPES) & set(CAPTURE_TYPE_GAPS)


def test_every_gap_carries_a_reason() -> None:
    assert all(reason.strip() for reason in CAPTURE_TYPE_GAPS.values())


def test_every_create_type_has_a_production_adapter() -> None:
    """A type the extraction may propose must be materialisable on accept."""
    assert set(CAPTURE_CREATE_TYPES) <= set(ARTIFACT_CREATION_ADAPTERS)


def test_the_create_types_are_unique() -> None:
    assert len(CAPTURE_CREATE_TYPES) == len(set(CAPTURE_CREATE_TYPES))
