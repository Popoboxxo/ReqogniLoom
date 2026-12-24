"""
COMP-AS-014 RiskService — Risk CRUD with Score Calculation.

leaf_id : COMP-AS-014
req_id  : REQ-L1-029

Orchestrates:
  IF-AS-INT-002   TraceLinkService.create_trace_link
  IF-AS-INT-003   WorkflowFacade.transition (status transitions)
  IF-AS-INT-016   DomainEventBus → RiskCreated/Updated/Deleted (Outbox)
  IF-AS-EXT-OUT-007  application.models.Risk (Django ORM)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    Components/COMP-AS-014_RiskService/
      L3_COMP-AS-014_RiskService_Architecture.md

ADR-L3-RISK-01: Automatic risk score calculation (probability × impact).
ADR-L3-RISK-02: Enum probability/impact (low=1, medium=2, high=3).
ADR-L3-RISK-03: Score-range query support for SeMetrics integration.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from django.db.models import F, Q, QuerySet

from application.artifact_service import (
    _clean_custom_fields,
    has_field_changes,
    snapshot_versioned_fields,
)
from application.artifact_version_service import ArtifactVersionService, snapshot_fields
from application.base import NotFoundError, ServiceBase, ValidationError
from application.local_uid import generate_local_uid
from application.models import DomainEventOutbox, Risk
from application.optimistic_lock import (
    assert_expected_version,
    lock_for_version_check,
)
from application.reaction_rules.writes import (
    attribute_values,
    before_delete,
    note_write,
    rule_write,
    sent_names,
)
from auth_tenancy.context import AuthContext
from persistence.transactions import atomic_transaction
from workflow import state_reader

# Sentinel: "parameter omitted" vs "clear custom_fields to {}" (shared, see
# application.sentinels; R2C-002).
from application.sentinels import UNSET as _UNSET



logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass
class RiskDTO:
    """Read-oriented DTO returned by RiskService methods.

    leaf_id : COMP-AS-014
    req_id  : REQ-L1-029
    """

    id: UUID
    workspace_id: UUID
    tenant_id: UUID
    title: str
    description: str
    category: str
    probability: str
    impact: str
    risk_score: int
    severity: str | None
    owner: str
    mitigation_strategy: str
    status: str
    version: int

    @classmethod
    def from_orm(cls, risk: Risk, *, status: str = "") -> RiskDTO:
        """Build a DTO. ``status`` comes from the workflow engine (Phase 1)."""
        resolved_status = status
        return cls(
            id=risk.id,
            workspace_id=risk.workspace_id,
            tenant_id=risk.tenant_id,
            title=risk.title,
            description=risk.description,
            category=risk.category,
            probability=risk.probability,
            impact=risk.impact,
            risk_score=risk.risk_score,
            severity=risk.severity,
            owner=risk.owner_name,
            mitigation_strategy=risk.mitigation_strategy,
            status=resolved_status,
            version=risk.version,
        )


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


class RiskValidator:
    """Schema validation for Risk payloads (REQ-L3-RISK-002).

    leaf_id : COMP-AS-014
    req_id  : REQ-L1-029
    """

    VALID_PROBABILITIES = frozenset(Risk.Probability.values)
    VALID_IMPACTS = frozenset(Risk.Impact.values)
    VALID_CATEGORIES = frozenset(Risk.Category.values)
    # #1707: ``severity`` is a writable enum since beta.29. The service keeps
    # its own guard so the MCP/bulk paths (which do not go through the DRF
    # serializer) report one clear message instead of a DB integrity error.
    VALID_SEVERITIES = frozenset(Risk.Severity.values)
    # Datenmodell-Konsolidierung Phase 1: still used by transition_status()'s
    # target-state validation — unrelated to create-time status, which is
    # retired below (no longer a validate_create input).
    VALID_STATUSES = frozenset(Risk.RiskStatus.values)

    @classmethod
    def validate_create(
        cls,
        title: str,
        probability: str,
        impact: str,
        category: str = "technical",
    ) -> None:
        """Validate fields for Risk creation. Status is not an input (Phase 1)."""
        if not title:
            raise ValidationError("Risk title is required")
        if probability not in cls.VALID_PROBABILITIES:
            raise ValidationError(
                f"Risk probability '{probability}' invalid; "
                f"must be one of {sorted(cls.VALID_PROBABILITIES)}"
            )
        if impact not in cls.VALID_IMPACTS:
            raise ValidationError(
                f"Risk impact '{impact}' invalid; "
                f"must be one of {sorted(cls.VALID_IMPACTS)}"
            )
        if category not in cls.VALID_CATEGORIES:
            raise ValidationError(
                f"Risk category '{category}' invalid; "
                f"must be one of {sorted(cls.VALID_CATEGORIES)}"
            )


# ---------------------------------------------------------------------------
# RiskService
# ---------------------------------------------------------------------------


def _rescore(risk: Risk, computed: set[str]) -> set[str]:
    """Keep the score in line with a probability or impact set by a rule."""
    if not computed & {"probability", "impact"}:
        return set()
    risk.risk_score = risk.compute_score()
    return {"risk_score"}


class RiskService(ServiceBase):
    """COMP-AS-014 — Risk CRUD with automatic score calculation and TraceLinks.

    leaf_id : COMP-AS-014
    req_id  : REQ-L1-029
    """

    def __init__(
        self,
        trace_link_service=None,
    ) -> None:
        from application.trace_link_service import TraceLinkService

        self._trace_link_service = trace_link_service or TraceLinkService()

    # ---------- CRUD ----------

    @atomic_transaction
    @rule_write()
    def create_risk(
        self,
        workspace_id: UUID,
        title: str,
        probability: str,
        impact: str,
        ctx: AuthContext,
        description: str = "",
        category: str = "technical",
        owner: str = "",
        mitigation_strategy: str = "",
        uid: str | None = None,
        detection: int = 5,
        owner_user_id: UUID | None = None,
        custom_fields: dict | None = None,
        severity: str | None = None,
    ) -> Risk:
        """Create a Risk with automatic score calculation (REQ-L3-RISK-001/002/007).

        The initial state comes from the workflow definition, not from the
        caller (Datenmodell-Konsolidierung Phase 1).

        Args:
            workspace_id: Target workspace UUID.
            title: Risk title.
            probability: One of {"low", "medium", "high"}.
            impact: One of {"low", "medium", "high"}.
            ctx: Resolved AuthContext.
            description: Optional description.
            category: One of {"technical", "operational", "organizational", "business"}.
            owner: Optional owner identifier.
            mitigation_strategy: Optional mitigation description.
            detection: FMEA detection score, 1 (easy) .. 10 (impossible). Default 5
                (REQ-L1-029).
            owner_user_id: Optional User FK for structured risk assignment
                (REQ-L1-029), kept alongside the legacy free-text `owner` field.
            severity: Optional ``low|medium|high`` (#1707). It is the initial
                value only; the shipped ``risk_severity`` reaction rule computes
                it from probability x impact afterwards and treats a deviating
                value as a manual override (SPEC-reaction-rules 7.4). Omitted
                leaves it empty ("nicht bewertet") until the rule computes it.

        Returns:
            Persisted Risk ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        RiskValidator.validate_create(
            title=title, probability=probability, impact=impact, category=category
        )
        if not 1 <= detection <= 10:
            raise ValidationError(
                f"Risk detection '{detection}' invalid; must be between 1 and 10"
            )
        if severity is not None and severity not in RiskValidator.VALID_SEVERITIES:
            raise ValidationError(
                f"Risk severity '{severity}' invalid; "
                f"must be one of {sorted(RiskValidator.VALID_SEVERITIES)}"
            )

        # REQ-L2-TE-020: create the backing Artifact first so the Risk can
        # participate in the Artifact-to-Artifact TraceLink graph. Mirrors
        # AdrService.create_adr. Replaces the former UUID-identity hack.
        from persistence.models import Artifact, Tenant, Workspace

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        # H-101: scope the lookup to the caller's tenant explicitly (same
        # pattern as AdrService.create_adr / MilestoneService._workspace)
        # instead of relying on the thread-local RLS filter alone, and enforce
        # the workspace-wide item-level rule before anything is written -- the
        # coarse RBAC check above only says "may write somewhere", not "may
        # write in THIS workspace".
        workspace = Workspace.objects.filter(
            id=workspace_id, tenant_id=ctx.tenant_id
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        self._assert_item_write_permission(ctx, None, workspace_id=workspace_id)

        artifact = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Risk",
            custom_fields=_clean_custom_fields(custom_fields),
        )

        # Datenmodell-Konsolidierung Phase 1: `status` is no longer a create
        # parameter at all — WorkflowItemState.current_state (seeded below
        # from the workflow definition's initial_state) is the sole
        # authority. The model field's own default keeps the column non-null
        # until it is dropped (Task 12).
        risk = Risk(
            artifact=artifact,
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            title=title,
            description=description,
            category=category,
            probability=probability,
            impact=impact,
            owner_name=owner,
            mitigation_strategy=mitigation_strategy,
            # Issue #932: allocate the local readable uid when not supplied.
            uid=uid or generate_local_uid("Risk", workspace_id),
            detection=detection,
            owner_user_id=owner_user_id,
            created_by_name=str(ctx.user_id),
        )
        # Calculate score before save (ADR-L3-RISK-01). Severity is no longer
        # derived here: the tenant-wide ``risk_severity`` reaction rule owns it
        # (it runs at the end of this write and sees probability/impact). A
        # client value is written as given -- the rule keeps a deviating one
        # and records it as a manual override (SPEC-reaction-rules 7.4).
        score = risk.compute_score()
        risk.risk_score = score
        if severity is not None:
            risk.severity = severity
        risk.save()

        # Datenmodell-Konsolidierung Phase 5 (spec §6.1): every content write
        # appends a revision. create_risk takes no change_reason.
        ArtifactVersionService().record(
            risk.artifact_id, snapshot_fields(risk, "Risk"), ctx
        )

        # Initialize workflow state
        try:
            from workflow.services import initialize_workflow_states

            initialize_workflow_states(
                item_ids=[risk.id],
                item_type="Risk",
                workspace_id=workspace_id,
                ctx=ctx,
            )
        except Exception:  # noqa: BLE001 — best-effort workflow init; logged at debug
            logger.debug("RiskService: workflow init skipped for risk=%s", risk.id)

        # A parameter default is not a value somebody chose; a transport that
        # knows what the client sent says so in ``rule_write(sent=...)``.
        chosen = {
            "title": title,
            "description": description,
            "probability": probability,
            "impact": impact,
            "mitigation_strategy": mitigation_strategy,
            "custom_fields": custom_fields,
        }
        if category != "technical":
            chosen["category"] = category
        if detection != 5:
            chosen["detection"] = detection
        if severity is not None:
            chosen["severity"] = severity
        note_write(ctx, risk, "Risk", {}, sent_names(chosen), derive=_rescore)

        self._audit(ctx=ctx, operation="create", entity_type="Risk", entity_id=risk.id)
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.RISK_CREATED,
                entity_id=risk.id,
                workspace_id=workspace_id,
                payload={"title": title, "risk_score": score, "severity": risk.severity},
            )
        )
        return risk

    @atomic_transaction
    @rule_write()
    def update_risk(
        self,
        risk_id: UUID,
        ctx: AuthContext,
        title: str | None = None,
        description: str | None = None,
        probability: str | None = None,
        impact: str | None = None,
        category: str | None = None,
        owner: str | None = None,
        mitigation_strategy: str | None = None,
        change_reason: str | None = None,
        detection: int | None = None,
        owner_user_id: UUID | None = None,
        custom_fields: object = _UNSET,
        expected_version: int | None = None,
        severity: object = _UNSET,
    ) -> Risk:
        """Update a Risk, recomputing score when probability/impact change (REQ-L3-RISK-003).

        Args:
            risk_id: UUID of the Risk to update.
            ctx: Resolved AuthContext.
            title: New title (optional).
            description: New description (optional).
            probability: New probability (optional, recalculates score).
            impact: New impact (optional, recalculates score).
            category: New category (optional).
            owner: New owner (optional).
            mitigation_strategy: New mitigation text (optional).
            change_reason: Optional change rationale for audit.
            detection: New FMEA detection score, 1..10 (optional, REQ-L1-029).
            owner_user_id: New User FK for structured risk assignment (optional,
                REQ-L1-029).
            expected_version: Caller's last-seen ``version``. When supplied and
                stale, the update is refused with ``OptimisticLockError`` (409)
                instead of overwriting a concurrent edit. Omitting it keeps the
                previous last-writer-wins behaviour.
            severity: New ``low|medium|high`` (#1707), or ``None`` to clear it
                ("nicht bewertet"). Omitted keeps the stored value. The shipped
                ``risk_severity`` rule treats a deviating value as a manual
                override and never overwrites it (SPEC-reaction-rules 7.4).

        Returns:
            Updated Risk ORM instance.

        Raises:
            OptimisticLockError: *expected_version* does not match the stored one.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        risk = lock_for_version_check(
            Risk.objects.filter(id=risk_id, tenant_id=ctx.tenant_id), expected_version
        ).first()
        if risk is None:
            raise NotFoundError(f"Risk {risk_id} not found")

        # #1716: item-level rule check (read → 403, none → 404).
        self._assert_item_write_permission(
            ctx, risk.artifact_id, workspace_id=risk.workspace_id
        )

        assert_expected_version(risk, expected_version, entity_type="Risk")

        # #269 finding 5: snapshot BEFORE any assignment so the version bump
        # below can be gated on a real value change. Taken before the
        # score/severity recomputation too, so a recompute that lands on the
        # same values is correctly treated as a no-op.
        _before = snapshot_versioned_fields(risk)
        _attributes_before = attribute_values(risk)
        _custom_fields_changed = False

        if title is not None:
            risk.title = title
        if description is not None:
            risk.description = description
        if probability is not None:
            if probability not in RiskValidator.VALID_PROBABILITIES:
                raise ValidationError(f"Invalid probability '{probability}'")
            risk.probability = probability
        if impact is not None:
            if impact not in RiskValidator.VALID_IMPACTS:
                raise ValidationError(f"Invalid impact '{impact}'")
            risk.impact = impact
        if category is not None:
            if category not in RiskValidator.VALID_CATEGORIES:
                raise ValidationError(f"Invalid category '{category}'")
            risk.category = category
        if owner is not None:
            risk.owner_name = owner
        if mitigation_strategy is not None:
            risk.mitigation_strategy = mitigation_strategy
        if detection is not None:
            if not 1 <= detection <= 10:
                raise ValidationError(
                    f"Risk detection '{detection}' invalid; must be between 1 and 10"
                )
            risk.detection = detection
        if owner_user_id is not None:
            risk.owner_user_id = owner_user_id
        if severity is not _UNSET:
            if severity is None or severity == "":
                risk.severity = None
            else:
                if severity not in RiskValidator.VALID_SEVERITIES:
                    raise ValidationError(
                        f"Risk severity '{severity}' invalid; "
                        f"must be one of {sorted(RiskValidator.VALID_SEVERITIES)}"
                    )
                risk.severity = severity

        # REQ-L2-AS-037: custom_fields lives on the backing Artifact, so it is
        # outside the Risk snapshot and has to be compared separately. Legacy
        # rows created before REQ-L2-TE-020 may have no backing Artifact yet
        # (nullable FK) — reject rather than silently drop the write.
        if custom_fields is not _UNSET:
            if risk.artifact is None:
                raise ValidationError(
                    "Risk has no backing Artifact; custom_fields is unsupported "
                    "for this legacy record"
                )
            cleaned_custom_fields = _clean_custom_fields(custom_fields)
            _custom_fields_changed = (
                cleaned_custom_fields != (risk.artifact.custom_fields or {})
            )
            risk.artifact.custom_fields = cleaned_custom_fields
            risk.artifact.save(update_fields=["custom_fields", "modified_at"])

        # Recompute score whenever probability or impact changed (ADR-L3-RISK-01).
        # Severity is not touched here: the ``risk_severity`` reaction rule
        # computes it at the end of this write, keeps a manual override and
        # records a deviating client value as one (SPEC-reaction-rules 7.4).
        score = risk.compute_score()
        risk.risk_score = score
        # Atomic version increment (REQ-L3-PL001-002): save payload fields first,
        # then issue a single SQL UPDATE that increments version at the database
        # level — avoids the read-modify-write race condition of `version += 1`.
        # #269 finding 5: only a real value change is a new revision.
        risk.save()
        if has_field_changes(risk, _before) or _custom_fields_changed:
            Risk.objects.filter(id=risk.id).update(version=F("version") + 1)
            risk.refresh_from_db(fields=["version"])
            # Datenmodell-Konsolidierung Phase 5 (spec §6.1): recorded under
            # the same "this really changed something" gate as the version bump.
            ArtifactVersionService().record(
                risk.artifact_id,
                snapshot_fields(risk, "Risk"),
                ctx,
                change_reason=change_reason or "",
            )

        sent = {
            "title": title,
            "description": description,
            "probability": probability,
            "impact": impact,
            "category": category,
            "mitigation_strategy": mitigation_strategy,
            "detection": detection,
            "severity": severity,
        }
        note_write(
            ctx,
            risk,
            "Risk",
            _attributes_before,
            sent_names(
                {
                    **{name: value for name, value in sent.items() if value is not None},
                    "custom_fields": custom_fields,
                }
            ),
            derive=_rescore,
        )

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Risk",
            entity_id=risk_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.RISK_UPDATED,
                entity_id=risk_id,
                workspace_id=risk.workspace_id,
                payload={
                    "change_reason": change_reason,
                    "risk_score": score,
                    "severity": risk.severity,
                    "version": risk.version,
                },
            )
        )
        return risk

    @atomic_transaction
    def reset_manual_override(
        self,
        risk_id: UUID,
        attribute: str,
        ctx: AuthContext,
        change_reason: str | None = None,
    ) -> Risk:
        """Return one manually kept attribute to its rule-computed value.

        Thin service seam for REQ-L2-AS-049 AC-5 (Task-15 blocker): the
        reaction engine's ``reset_override`` clears the override marker,
        recomputes the value through its rule and writes the rule protocol;
        the canonical runner outcome seam persists the new column value and
        ``Artifact.manual_overrides``. The item-level write gate is the same
        as :meth:`update_risk` -- this accepts no client-supplied target value
        and opens no separate, weaker write path.

        Raises:
            NotFoundError: the Risk (in the caller's tenant) does not exist.
            PermissionDeniedError: without workspace/item write authority.
            ValidationError: missing *attribute*, a legacy row without an
                Artifact, or a blocking reaction rule (``RuleBlocked``).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        risk = (
            Risk.objects.select_related("artifact")
            .filter(id=risk_id, tenant_id=ctx.tenant_id)
            .first()
        )
        if risk is None:
            raise NotFoundError(f"Risk {risk_id} not found")

        # #1716: same item-level gate as update_risk/delete_risk.
        self._assert_item_write_permission(
            ctx, risk.artifact_id, workspace_id=risk.workspace_id
        )

        if not isinstance(attribute, str) or not attribute.strip():
            raise ValidationError("'attribute' is required.")
        attribute = attribute.strip()

        if risk.artifact is None:
            raise ValidationError(
                "Risk has no backing Artifact; manual overrides are unsupported "
                "for this legacy record"
            )

        # The engine decides and writes the rule protocol; the caller persists
        # (engine module docstring). Lazy imports avoid the engine <-> service
        # import cycle, as elsewhere in this service.
        from application.reaction_rules.engine import reset_override
        from application.reaction_rules.runner import _store as persist_outcome
        from application.reaction_rules.writes import WrittenItem

        outcome = reset_override(ctx, risk, attribute)

        written = WrittenItem(
            ctx=ctx,
            item_type="Risk",
            version_before=risk.version,
            instances=[risk],
        )
        persist_outcome(risk, written, outcome)

        self._audit(
            ctx=ctx,
            operation="update",
            entity_type="Risk",
            entity_id=risk_id,
            change_reason=change_reason,
        )
        return risk

    @atomic_transaction
    def delete_risk(
        self, risk_id: UUID, ctx: AuthContext, change_reason: str = ""
    ) -> None:
        """Soft-delete a Risk via the workflow engine (REQ-L3-RISK-004).

        GH-484: TraceLinks are no longer hard-deleted on soft-delete — they
        survive alongside the outdated Risk, symmetric with
        Requirement/ADR/Need/etc., so ``reactivate()`` (GH-443) restores the
        record with its links intact instead of silently losing them.

        Args:
            risk_id: UUID of the Risk to delete.
            ctx: Resolved AuthContext.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        risk = Risk.objects.filter(id=risk_id, tenant_id=ctx.tenant_id).first()
        if risk is None:
            raise NotFoundError(f"Risk {risk_id} not found")

        workspace_id = risk.workspace_id

        # #1716: same item-level gate as update — delete must not bypass it.
        self._assert_item_write_permission(
            ctx, risk.artifact_id, workspace_id=workspace_id
        )

        if risk.artifact_id is not None:
            before_delete(ctx, risk.artifact_id)

        # REQ-006/Phase 0: route soft-delete through the workflow engine's
        # outdate() escape hatch instead of hard-deleting the row.
        from workflow.services import outdate

        outdate(
            item_id=risk.id,
            item_type="Risk",
            workspace_id=workspace_id,
            ctx=ctx,
            # inert since Phase 4 — outdate() writes no history entry; the
            # reason is persisted on the AuditEntry below.
            reason=change_reason or "deleted via risk.delete",
        )

        self._audit(
            ctx=ctx,
            operation="delete",
            entity_type="Risk",
            entity_id=risk_id,
            change_reason=change_reason,
        )
        self._emit_event(
            self._make_event(
                event_type=DomainEventOutbox.EventType.RISK_DELETED,
                entity_id=risk_id,
                workspace_id=workspace_id,
            )
        )

    def get_risk(self, risk_id: UUID, ctx: AuthContext) -> Risk:
        """Fetch a single Risk (tenant-scoped, REQ-L3-RISK-010).

        Args:
            risk_id: UUID of the Risk to retrieve.
            ctx: Resolved AuthContext.

        Returns:
            Risk ORM instance.
        """
        self._set_tenant_context(ctx)
        risk = Risk.objects.filter(id=risk_id, tenant_id=ctx.tenant_id).first()
        if risk is None:
            raise NotFoundError(f"Risk {risk_id} not found")
        self._assert_item_read_permission(
            ctx, risk.artifact_id, workspace_id=risk.workspace_id
        )
        return risk

    def list_risks(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        include_deleted: bool = False,
        status: str | None = None,
        search: str | None = None,
    ) -> QuerySet[Risk]:
        """Return all Risks in *workspace_id* (tenant-scoped, REQ-L3-RISK-010).

        C3 / #1668: ``status`` filters by the workflow state (``"outdated"``
        routes to the soft-delete flag) and ``search`` matches title,
        description or uid case-insensitively.
        """
        self._set_tenant_context(ctx)
        qs = Risk.objects.filter(workspace_id=workspace_id, tenant_id=ctx.tenant_id)
        # SEC-01: hide artifacts an explicit item-level ``none`` rule denies.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        if not include_deleted and status != "outdated":
            # Datenmodell-Konsolidierung Phase 4 (D-3): soft-delete routes
            # through workflow.services.outdate(), which sets
            # Artifact.lifecycle_status and no longer writes an "outdated"
            # workflow state -- so this must read the flag seam, not
            # state_reader.item_ids_in_state, which would match nothing.
            from workflow.services import outdated_item_ids

            qs = qs.exclude(id__in=outdated_item_ids("Risk", tenant_id=ctx.tenant_id))
        if status:
            from workflow.services import item_ids_with_status

            qs = qs.filter(
                id__in=item_ids_with_status("Risk", status, tenant_id=ctx.tenant_id)
            )
        if search:
            qs = qs.filter(
                Q(title__icontains=search)
                | Q(description__icontains=search)
                | Q(uid__icontains=search)
            )
        # #1398: the REST DTO builder reads the backing Artifact (custom_fields
        # + owner/reporter system fields) and the relation of ``owner_user`` for
        # every row. Without eager loading each of those is its own query per
        # row, so a list response cost O(page_size) queries.
        # #1390/F2: ``risk_score`` is far from unique (it is a small-range
        # product), so equal keys would leave the paginator's LIMIT/OFFSET
        # windows unstable. The primary key is the unique tie-breaker.
        return qs.select_related(
            "artifact", "artifact__owner", "artifact__reporter", "owner_user"
        ).order_by("-risk_score", "-id")

    def list_risks_by_status(
        self, workspace_id: UUID, status: str, ctx: AuthContext
    ) -> list[Risk]:
        """Return Risks filtered by workflow *status* (REQ-L3-RISK-010).

        Args:
            workspace_id: Target workspace UUID.
            status: Workflow state name to match.
            ctx: Resolved AuthContext.

        Returns:
            Filtered list of Risk ORM instances ordered by risk_score descending.
        """
        self._set_tenant_context(ctx)
        # Phase 4 (D-3): *status* is caller-supplied and may be "outdated",
        # which now lives on Artifact.lifecycle_status rather than being a
        # workflow state -- item_ids_with_status routes it accordingly.
        from workflow.services import item_ids_with_status

        qs = Risk.objects.filter(
            workspace_id=workspace_id, tenant_id=ctx.tenant_id
        )
        # H-102 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies -- same filter and same position (right after the base
        # filter) as list_risks. Before this, the status query returned rows
        # the list endpoint already hid.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        qs = qs.filter(
            id__in=item_ids_with_status("Risk", status, tenant_id=ctx.tenant_id)
        )
        return list(qs.order_by("-risk_score", "-id"))

    def query_risks_by_severity(
        self, workspace_id: UUID, severity: str | None, ctx: AuthContext
    ) -> list[Risk]:
        """Query risks filtered by severity label (for SeMetrics integration).

        This method is the SeMetrics contract: SeMetrics calls
        ``query_risks_by_severity(workspace_id, severity, ctx)`` to retrieve
        risks grouped by their derived severity (ADR-L3-RISK-03).

        Signature (stable contract for SeMetrics):
            query_risks_by_severity(
                workspace_id: UUID,
                severity: str | None,   # "low" | "medium" | "high", None = not assessed
                ctx: AuthContext,
            ) -> List[Risk]

        ``severity`` empty (``None`` or ``""``) selects the *not assessed* rows
        (``severity IS NULL``) -- a Risk with an empty severity belongs to no
        label bucket, so without this case it would simply be unreachable here
        while ``list_risks`` still shows it. It never matches a real label.

        Args:
            workspace_id: Target workspace UUID.
            severity: One of {"low", "medium", "high"}, or empty for the
                unassessed rows.
            ctx: Resolved AuthContext.

        Returns:
            List of Risk ORM instances with the given severity, ordered by
            risk_score descending.
        """
        self._set_tenant_context(ctx)
        lookup: dict[str, object]
        if severity in (None, ""):
            lookup = {"severity__isnull": True}
        elif severity in Risk.Severity.values:
            lookup = {"severity": severity}
        else:
            raise ValidationError(
                f"Invalid severity '{severity}'; must be one of "
                f"{sorted(Risk.Severity.values)} or empty"
            )
        qs = Risk.objects.filter(
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            **lookup,
        )
        # H-102 / SEC-01: hide artifacts an explicit item-level ``none`` rule
        # denies -- the severity query must not be a side channel around the
        # list endpoint's read filter.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        return list(qs.order_by("-risk_score", "-id"))

    def query_risks_by_score_range(
        self, workspace_id: UUID, min_score: int, max_score: int, ctx: AuthContext
    ) -> list[Risk]:
        """Query risks by risk_score range (REQ-L3-RISK-010, ADR-L3-RISK-03).

        Args:
            workspace_id: Target workspace UUID.
            min_score: Minimum risk score (inclusive).
            max_score: Maximum risk score (inclusive).
            ctx: Resolved AuthContext.

        Returns:
            Filtered and score-ordered list of Risk ORM instances.
        """
        self._set_tenant_context(ctx)
        qs = Risk.objects.filter(
            workspace_id=workspace_id,
            tenant_id=ctx.tenant_id,
            risk_score__gte=min_score,
            risk_score__lte=max_score,
        )
        # H-102 / SEC-01: same item-level read filter as the other queries.
        qs = self._apply_item_read_filter(qs, ctx, workspace_id)
        return list(qs.order_by("-risk_score", "-id"))

    # ---------- Status Transition (REQ-L3-RISK-005, IF-AS-INT-003) ----------

    @atomic_transaction
    def transition_status(
        self,
        risk_id: UUID,
        target_status: str,
        ctx: AuthContext,
        change_reason: str | None = None,
        credential: str | None = None,
        expected_version: int | None = None,
    ) -> Risk:
        """Transition a Risk's workflow status (REQ-L3-RISK-005).

        Args:
            risk_id: UUID of the Risk.
            target_status: Target status from Risk.RiskStatus choices.
            ctx: Resolved AuthContext.
            change_reason: Optional reason for audit.
            expected_version: Caller's last-seen ``WorkflowItemState.version``.
                Forwarded to ``WorkflowFacade.transition`` so a concurrent
                transition answers 409 instead of silently overwriting the
                winner (AUD-2026-09-282). ``None`` keeps the historical
                last-writer-wins behaviour for callers that do not track it.

        Returns:
            Updated Risk ORM instance.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        risk = Risk.objects.filter(id=risk_id, tenant_id=ctx.tenant_id).first()
        if risk is None:
            raise NotFoundError(f"Risk {risk_id} not found")

        if target_status not in RiskValidator.VALID_STATUSES:
            raise ValidationError(
                f"Invalid Risk status '{target_status}'; "
                f"must be one of {sorted(RiskValidator.VALID_STATUSES)}"
            )

        # REQ-165/REQ-167: the WorkflowEngine is the SOLE authority for the
        # transition (IF-AS-INT-003). Role, change_reason and signature gates are
        # enforced by the engine; their errors propagate and abort this atomic
        # transaction instead of being swallowed (the previous bare
        # ``except Exception: pass`` silently flipped the status even when a gate
        # denied the move). A workflow transition is not a content edit, so
        # ``version`` is not bumped.
        from application.workflow_facade import WorkflowFacade

        WorkflowFacade().transition(
            item_id=risk_id,
            item_type="Risk",
            target_state=target_status,
            workspace_id=risk.workspace_id,
            ctx=ctx,
            change_reason=change_reason or "",
            credential=credential or "",
            expected_version=expected_version,
        )
        risk.refresh_from_db(fields=["version"])
        # Datenmodell-Konsolidierung Phase 1 (Task 12): the ``status`` column
        # is dropped, so it can no longer be refreshed or read as a fallback.
        # Set the in-memory (not persisted) ``.status`` from the engine so the
        # returned Risk instance still exposes the real current state, same
        # fallback convention as GoalService.transition_status. The engine
        # state is guaranteed to exist here (the transition above just
        # succeeded), so ``state_reader.initial_state`` never actually
        # triggers.
        risk.status = state_reader.current_state(
            "Risk", risk.id
        ) or state_reader.initial_state("Risk")

        # The transition audit entry is written authoritatively by the
        # WorkflowEngine (WorkflowFacade._audit, op="transition") inside the same
        # atomic transaction — a second service-level audit here would duplicate
        # that row (details are v1-ignored), so it is intentionally omitted.
        return risk

    # ---------- TraceLink management (REQ-L3-RISK-006, IF-AS-INT-002) ----------
    #
    # Risk TraceLinks are created through the generic
    # TraceLinkService.create_trace_link flow (source=Risk id, target=any
    # artifact the catalog allows, "mitigates"). TraceLinkService resolves the
    # Risk id to its backing Artifact id (fix #407), and
    # link_types.catalog.validate_link_pair is the *single* validation
    # authority.
    #
    # The former RiskService.create_tracelink method and its private link-type
    # frozenset were dead code with a second, divergent validation path
    # (F1.1-T1, finding R-F1-2): its vocabulary ("threatens", "mitigated-by",
    # "related-to") was never part of the workspace catalog, so every call that
    # passed the local check failed downstream. Vocabulary mapping:
    #
    #   mitigated-by                -> mitigates (direction Risk -> target;
    #                                  the reverse is the upstream label
    #                                  "wird gemindert durch")
    #   related-to                  -> references
    #   threatens / caused-by       -> references with `rationale` today;
    #                                  own built-ins (`threatens`) once
    #                                  ENT-F1 = b lands in PR-F2
    #
    # The generic surface is the user path (POST /api/v1/trace-links/ and the
    # traceability.* MCP tools); it was never reachable through this helper.


__all__ = [
    "RiskDTO",
    "RiskService",
]
