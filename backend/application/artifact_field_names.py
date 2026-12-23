"""Artifact-level system field names shared by the write seam and the gateway.

Lives in its own leaf module (no imports) so ``reaction_rules.writes`` can use
the constant without pulling ``artifact_attribute_gateway`` into the module
graph — that edge made ``writes`` join the application import SCC (R2S-009).
"""
from __future__ import annotations

#: The Artifact-level system field names, in wire order — what a transport must
#: forward in addition to the carrier-backed names. Re-exported by
#: :mod:`application.artifact_attribute_gateway`.
ARTIFACT_SYSTEM_FIELD_NAMES: tuple[str, ...] = (
    "owner",
    "reporter",
    "priority",
    "stakeholder",
)

__all__ = ["ARTIFACT_SYSTEM_FIELD_NAMES"]
