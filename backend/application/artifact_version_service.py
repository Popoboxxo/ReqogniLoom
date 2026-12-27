"""COMP-AS-0xx ArtifactVersionService — the single content-revision store.

Datenmodell-Konsolidierung Phase 5 (spec §6, Decision D-4). Replaces
DiagramVersion, IcdVersion and GlossaryTermVersion with one append-only
snapshot table shared by every artifact type, and gives the eight types that
had *no* retrievable history (ADR-AS-019 single-row model, issue #213) a real
one for the first time.

Not to be confused with :mod:`audit`, which stays an append-only *operation*
trail (who did what, when), or with :mod:`baseline`, which snapshots a whole
workspace at a point in time. This module answers "what did this one artifact
look like at revision N".
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from django.apps import apps
from django.db import transaction
from django.db.models import Max

from application.base import NotFoundError, ServiceBase
from application.reaction_rules.writes import note_revision
from auth_tenancy.context import AuthContext
from link_types.catalog import normalize_artifact_type
from persistence.models import Artifact, ArtifactVersion


def json_safe(value: Any) -> Any:
    """Return *value* in a form the ``payload`` JSONField can store."""
    if isinstance(value, date):  # includes datetime
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def snapshot_fields(entity: Any, item_type: str) -> dict[str, Any]:
    """Build a revision payload for *item_type*.

    Two sources: the type's own columns, listed in
    ``artifact_diff_service._ENTITY_FIELDS`` (so stored and diffed fields are
    the same set by construction), and the Artifact envelope —
    ``custom_fields``, ``owner``, ``reporter``, ``priority``, ``stakeholder`` —
    read from the backing Artifact through the baseline's capture (one query).

    Unknown types return ``{}``: recording nothing is correct for a type that
    the diff engine cannot render anyway.

    Args:
        entity:    The ORM row (or any object exposing the named attributes).
        item_type: Key into ``_ENTITY_FIELDS``, e.g. ``"Requirement"``.

    Returns:
        JSON-safe mapping of field name -> current value. Missing attributes
        read as ``None`` rather than raising, so a partially-populated object
        still yields a well-shaped snapshot.
    """
    # Imported lazily: artifact_diff_service imports application.models, which
    # pulls in the whole service package — a module-level import here would
    # make the version store depend on the diff engine's import graph.
    from application.artifact_diff_service import _ENTITY_FIELDS
    from baseline.state_capture import capture_envelope_fields

    fields = _ENTITY_FIELDS.get(item_type)
    if not fields:
        return {}
    payload = {name: json_safe(getattr(entity, name, None)) for name in fields}
    payload.update(
        capture_envelope_fields(
            getattr(entity, "artifact_id", None),
            getattr(entity, "tenant_id", None),
        )
    )
    return payload


def lineage_anchor_artifact_id(
    model: Any,
    lineage_id: UUID | None = None,
    *,
    workspace_id: UUID | None = None,
) -> UUID | None:
    """Return the ``artifact_id`` of a lineage's first version.

    Goal and MainGoal are immutable-row-per-version: every edit writes a new
    row *and a new Artifact* (``goal_service.create_version``). Anchoring their
    revisions on the ``sequence_number == 1`` row's Artifact makes the whole
    lineage readable through the same ``list_revisions``/``diff`` pair as every
    other artifact type, instead of N artifacts holding one revision each.

    The two types scope their lineage differently, so exactly one of the two
    scoping arguments applies:

    * ``Goal`` groups versions by ``lineage_id`` (per-lineage sequence).
    * ``MainGoal`` has no ``lineage_id`` column at all — its lineage *is* the
      workspace, and ``sequence_number`` is unique per workspace
      (``uq_main_goal_workspace_sequence``).

    Args:
        model:        ``Goal`` or ``MainGoal`` model class.
        lineage_id:   The lineage to anchor on (Goal).
        workspace_id: The owning workspace (MainGoal).

    Returns:
        The anchor Artifact id, or ``None`` if the scope has no version 1
        (possible only for pre-lineage legacy rows).
    """
    if lineage_id is None and workspace_id is None:
        return None
    filters: dict[str, Any] = {"sequence_number": 1}
    if lineage_id is not None:
        filters["lineage_id"] = lineage_id
    if workspace_id is not None:
        filters["workspace_id"] = workspace_id
    return (
        model.objects.filter(**filters)
        .order_by("id")
        .values_list("artifact_id", flat=True)
        .first()
    )


def refresh_head_revision(
    artifact_id: UUID,
    ctx: AuthContext,
    *,
    fields: Mapping[str, Any] | None = None,
    amend_revision: int | None = None,
) -> None:
    """Bring the head revision up to date with the Artifact envelope.

    For writers that change ``custom_fields``/``owner``/... on the Artifact
    outside a type's own service (``ArtifactAttributeGateway.write``,
    ``ArtifactService.update_artifact``). Call it after that write. No-op when
    there is no history or the head already carries the current envelope.

    * ``Goal``/``MainGoal``: the row's own lineage revision is amended in
      place, because the next number belongs to the next lineage version.
    * ``Icd``/``Diagram``: a revision is appended and the row's
      ``current_revision`` counter advances with it.
    * Everything else: a revision is appended.

    Args:
        fields: Columns of the type that changed as well. Names the type does
            not version are ignored.
        amend_revision: A revision the caller's own transaction has recorded.
            If it is the head, it is completed in place instead of appending.
    """
    from baseline.state_capture import capture_envelope_fields

    service = ArtifactVersionService()
    service._set_tenant_context(ctx)
    with transaction.atomic():
        artifact = Artifact.objects.filter(pk=artifact_id).first()
        if artifact is None:
            return
        item_type = normalize_artifact_type(artifact.artifact_type)
        counter_row = None
        head_filter: dict[str, Any] = {"artifact_id": artifact_id}

        if item_type in ("Goal", "MainGoal"):
            # Lazy: application.models pulls in the whole service package.
            from application.models import Goal, MainGoal

            model = Goal if item_type == "Goal" else MainGoal
            row = model.objects.filter(artifact_id=artifact_id).first()
            if row is None:
                return
            scope = (
                {"lineage_id": row.lineage_id}
                if item_type == "Goal"
                else {"workspace_id": row.workspace_id}
            )
            head_filter = {
                "artifact_id": lineage_anchor_artifact_id(model, **scope),
                "revision": row.sequence_number,
            }
        elif item_type in ("Icd", "Diagram"):
            # Same lock order as the managers: the row first.
            counter_row = (
                apps.get_model(item_type.lower(), item_type)
                .unscoped.select_for_update()
                .filter(artifact_id=artifact_id)
                .first()
            )
        else:
            Artifact.objects.select_for_update().filter(pk=artifact_id).first()

        head = ArtifactVersion.objects.filter(**head_filter).order_by("-revision").first()
        if head is None:
            return
        envelope = capture_envelope_fields(artifact_id, artifact.tenant_id)
        for name, value in (fields or {}).items():
            if name in head.payload:
                envelope[name] = json_safe(value)
        if all(k in head.payload and head.payload[k] == v for k, v in envelope.items()):
            return
        payload = {**head.payload, **envelope}

        if item_type in ("Goal", "MainGoal") or head.revision == amend_revision:
            ArtifactVersion.objects.filter(pk=head.pk).update(payload=payload)
            return
        revision = None
        if counter_row is not None:
            revision = max(counter_row.current_revision, head.revision) + 1
            type(counter_row).unscoped.filter(pk=counter_row.pk).update(
                current_revision=revision
            )
        service.record(artifact_id, payload, ctx, revision=revision)


class ArtifactVersionService(ServiceBase):
    """Append-only content revisions for any Artifact."""

    @transaction.atomic
    def record(
        self,
        artifact_id: UUID,
        payload: dict[str, Any],
        ctx: AuthContext,
        *,
        change_reason: str = "",
        revision: int | None = None,
    ) -> int:
        """Append a new revision and return its number.

        The next number is allocated while holding a row lock on the Artifact,
        so two concurrent writers cannot both compute the same value and hit
        the ``uq_artifact_version_revision`` constraint.

        Args:
            artifact_id:   Artifact whose content is being snapshotted.
            payload:       Full field snapshot (not a delta).
            ctx:           Resolved AuthContext.
            change_reason: Optional reason, mirrored from the write request.
            revision:      Explicit revision number. Leave ``None`` to
                auto-allocate ``MAX(revision) + 1`` — the behaviour every
                in-place type relies on. The immutable-row-per-version types
                (Goal, MainGoal) pass their own ``sequence_number`` instead,
                because their revision numbering is owned by the lineage and
                must stay in that namespace.

        Returns:
            The new revision number (1 for the first snapshot).

        Raises:
            NotFoundError: no such Artifact in this tenant.
        """
        self._set_tenant_context(ctx)

        artifact = (
            Artifact.objects.select_for_update().filter(pk=artifact_id).first()
        )
        if artifact is None:
            raise NotFoundError(f"Artifact {artifact_id} not found")

        if revision is None:
            current_max = (
                ArtifactVersion.objects.filter(artifact_id=artifact_id).aggregate(
                    highest=Max("revision")
                )["highest"]
                or 0
            )
            revision = current_max + 1

        ArtifactVersion.objects.create(
            tenant=artifact.tenant,
            artifact=artifact,
            revision=revision,
            payload=payload,
            change_reason=change_reason,
        )
        note_revision(artifact_id, revision)
        return revision

    def list_revisions(
        self, artifact_id: UUID, ctx: AuthContext
    ) -> list[dict[str, Any]]:
        """List an artifact's revisions oldest-first.

        Returns the same entry shape the diff API already publishes for
        Diagram (``version``/``label``/``modified_at``/``content_available``),
        so ``ArtifactDiffService`` can serve one format for every type.

        #272: ``is_creation_baseline`` is stated explicitly — every row here is
        a real stored revision, never the synthetic v0 row (producer contract,
        spec section 7.4.2).
        """
        self._set_tenant_context(ctx)
        rows = ArtifactVersion.objects.filter(artifact_id=artifact_id).order_by(
            "revision"
        )
        return [
            {
                "version": row.revision,
                "label": f"v{row.revision}",
                "modified_at": row.created_at.isoformat() if row.created_at else None,
                # Every row is a stored snapshot — always retrievable.
                "content_available": True,
                "is_creation_baseline": False,
            }
            for row in rows
        ]

    def get_payload(
        self, artifact_id: UUID, revision: int, ctx: AuthContext
    ) -> dict[str, Any] | None:
        """Return the stored snapshot for *revision*, or ``None`` if absent."""
        self._set_tenant_context(ctx)
        row = ArtifactVersion.objects.filter(
            artifact_id=artifact_id, revision=revision
        ).first()
        return row.payload if row is not None else None


__all__ = [
    "ArtifactVersionService",
    "lineage_anchor_artifact_id",
    "refresh_head_revision",
    "snapshot_fields",
]
