"""Runs the reaction rules of a written item and saves what they decide.

The counterpart of :mod:`application.reaction_rules.writes`, which calls it at
the end of a write, inside that write's transaction.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import is_dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from django.db.models import F, Model

from application.artifact_attribute_gateway import ARTIFACT_SYSTEM_FIELD_NAMES
from application.artifact_version_service import refresh_head_revision
from application.comment_service import CommentService
from application.reaction_rules.engine import (
    RuleOutcome,
    apply_on_transition,
    apply_on_write,
    rules_enabled,
)
from application.reaction_rules.envelope import record_warnings
from application.reaction_rules.writes import WrittenItem, artifact_of
from attribute_definitions.field_validation import FieldValidationError
from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for
from persistence.custom_fields import coerce_custom_fields
from persistence.errors import ValidationError
from persistence.models import Artifact

logger = logging.getLogger(__name__)


def _load(artifact_id: UUID, item_type: str) -> Any:
    """The item as stored now; the noted instances may each miss a part."""
    if item_type in ARTIFACT_TYPE_MODELS:
        entity = (
            model_for(item_type)
            .objects.select_related("artifact")
            .filter(artifact_id=artifact_id)
            .first()
        )
        if entity is not None:
            return entity
    artifact = Artifact.objects.filter(id=artifact_id).first()
    if artifact is None:
        return None
    # ``ArtifactService.create_artifact`` makes an Artifact without a typed row.
    return SimpleNamespace(
        id=artifact.id, artifact=artifact, version=None, _meta=Artifact._meta
    )


def run_rules(artifact_id: UUID, written: WrittenItem) -> None:
    """Evaluate the rules of a written item and save the result.

    Raises:
        RuleBlocked: a ``block`` rule refused the write.
        ValidationError: the client changed a computed attribute.
    """
    if not rules_enabled(
        written.ctx, written.instances[0], written.item_type, "write"
    ):
        return
    entity = _load(artifact_id, written.item_type)
    if entity is None:
        return  # deleted again within the same block
    try:
        outcome = apply_on_write(
            written.ctx,
            entity,
            written.item_type,
            written.changed,
            written.explicit,
        )
    except FieldValidationError as exc:
        raise ValidationError(str(exc)) from exc
    _store(entity, written, outcome)
    _enqueue_after_write(written.ctx, entity, written.item_type, written.changed, outcome)


def _enqueue_after_write(
    ctx: Any, entity: Any, item_type: str, changed: set[str], outcome: RuleOutcome
) -> None:
    try:
        from application.reaction_rules import jobs

        jobs.enqueue_after_write(ctx, entity, item_type, changed, outcome)
    except Exception:  # noqa: BLE001 — rules must not fail a successful write
        logger.exception("Could not enqueue reaction jobs after a write")


def run_transition_rules(
    ctx: Any,
    entity: Any,
    item_type: str,
    from_state: str,
    to_state: str,
) -> RuleOutcome:
    """Evaluate the ``transition`` rules of a workflow move and save the result.

    Registered as the workflow engine's transition hook (SPEC-reaction-rules
    6.6): runs inside the transition's transaction, so a ``RuleBlocked``
    rollback leaves the state unchanged and comments/changes persist atomically.

    Raises:
        RuleBlocked: a ``block`` rule refused the transition.
    """
    if not rules_enabled(ctx, entity, item_type, "transition"):
        return RuleOutcome()
    outcome = apply_on_transition(ctx, entity, item_type, from_state, to_state)
    written = WrittenItem(ctx=ctx, item_type=item_type, version_before=None)
    written.instances = [entity]
    _store(entity, written, outcome)
    try:
        from application.reaction_rules import jobs

        jobs.enqueue_after_transition(ctx, entity, item_type, from_state, to_state)
    except Exception:  # noqa: BLE001 — rules must not fail a successful transition
        logger.exception("Could not enqueue reaction jobs after a transition")
    return outcome


def _store(entity: Any, written: WrittenItem, outcome: RuleOutcome) -> None:
    """Save what the engine decided, as part of the write that caused it."""
    artifact, ctx = entity.artifact, written.ctx
    record_warnings(outcome.warnings)
    # Not ``ArtifactAttributeGateway.write``: it refuses ``editable="automation"``,
    # which is what a computed attribute is. The engine has validated the values.
    on_artifact: dict[str, Any] = {}
    columns: dict[str, Any] = {}
    extended: dict[str, Any] = {}
    for name, value in outcome.changes.items():
        if name in outcome.extended:
            extended[name] = value
        elif name in ARTIFACT_SYSTEM_FIELD_NAMES:
            on_artifact[name] = value
        else:
            columns[name] = value
    if extended:
        on_artifact["custom_fields"] = {
            **coerce_custom_fields(artifact.custom_fields),
            **extended,
        }
    if outcome.manual_overrides is not None:
        on_artifact["manual_overrides"] = outcome.manual_overrides
    if on_artifact:
        _assign(artifact, on_artifact)
        artifact.save(update_fields=[*on_artifact, "modified_at"])
    if columns:
        _assign(entity, columns)
        if written.derive is not None:
            for name in written.derive(entity, set(columns)):
                columns[name] = getattr(entity, name)
        entity.save(update_fields=_saved_names(entity, columns))
        columns |= _bump_version(entity, written.version_before)
    if outcome.changes:
        refresh_head_revision(
            artifact.id, ctx, fields=columns, amend_revision=written.revision
        )
    for instance in written.instances:
        _assign(artifact_of(instance), on_artifact)
        if not isinstance(instance, Artifact):
            _assign(instance, columns)
        # A DTO holds its own copy of the extended values.
        if "custom_fields" in on_artifact and is_dataclass(instance):
            if not isinstance(instance, Model):
                instance.custom_fields = on_artifact["custom_fields"]
    for comment in outcome.comments:
        CommentService().create_system_comment(
            artifact.id, comment, comment.rule_key, ctx
        )


def _assign(target: Any, values: Mapping[str, Any]) -> None:
    for name, value in values.items():
        setattr(target, name, value)


def _saved_names(entity: Model, columns: Iterable[str]) -> list[str]:
    known = {column.name for column in entity._meta.concrete_fields}
    # ``auto_now`` columns are only written when they are named.
    return [*columns, *(known & {"modified_at", "updated_at"})]


def _bump_version(entity: Model, version_before: int | None) -> dict[str, int]:
    """Count the write if only the rules changed the type's own columns."""
    if version_before is None or getattr(entity, "version", None) != version_before:
        return {}
    type(entity).objects.filter(pk=entity.pk).update(version=F("version") + 1)
    entity.refresh_from_db(fields=["version"])
    return {"version": entity.version}


__all__ = ["run_rules", "run_transition_rules"]
