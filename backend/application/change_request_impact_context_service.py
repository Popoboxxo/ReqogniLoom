"""COMP-AS-021 ChangeRequestImpactContextService — the approver read of a CR.

Spec 2026-11-28 (Change-Artefakt-Wirkketten) §4.7 / plan slice S2 (P1-3):
one read operation that answers "what does this change request actually touch?"
for an approver — header, change set with ``lock_version``/``revision``/status,
the effective impact policy with its source, the latest analysis run, findings
with their effect chains, impact statistics, requirement coverage, test
evidence, gated audit findings, the configuration baseline and a typed warning
list.

Design notes (ADR-01, single entry point):

* **No duplicated domain logic.** The change set comes from
  :meth:`application.change_request_service.ChangeRequestService.list_affected_items`,
  coverage from ``traceability.coverage_calculator.CoverageCalculator``, the
  audit section from ``application.audit_service.AuditService`` (behind a
  short-lived cache), drift from ``application.baseline_facade.BaselineFacade``
  and the policy from ``application.change_impact_policy.resolved_policy``.
* **Workspace membership is a hard fence** (spec §4.7, AC-22). Tenant scoping
  alone is not enough: a CR of a *foreign workspace in the same tenant* answers
  ``NotFoundError`` (404), and every run/finding/chain query additionally
  filters ``run__workspace_id == cr.workspace_id``.
* **Item-level reads** are applied to every affected item and finding artifact;
  hidden rows are dropped from the DTO and counted once in the ``item_hidden``
  warning. ``impact_stats``, ``findings_count`` and ``coverage`` are computed
  from the *visible* projection only (spec §4.7: counters must not become an
  existence oracle).
* **Audit section is gated** (spec §4.7): only Approver/Admin get
  ``audit_findings``; everyone else gets ``[]`` plus ``audit_section_hidden``.
  The SE-Auditor runs at most once per :data:`AUDIT_CACHE_TTL_SECONDS` per
  workspace (module-level TTL cache) and is filtered to the CR's artifact set —
  never a workspace-wide run per request.
* **Staleness is the gate's verdict, never a second algorithm.**
  ``latest_analysis.stale`` is derived from the run's ``gate_fingerprint``
  through
  :meth:`application.change_impact_engine.ChangeImpactEngine.recheck_gate_fingerprint`
  — the same batch re-check over the stored frontier the gate uses. Only a
  ``completed`` run carries a fingerprint; a mismatch, an incomplete capture or
  any error reads as ``stale`` (fail-closed), see :meth:`_stale_verdict`.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any
from uuid import UUID

from django.core.cache import cache
from django.db.models import Max

from application.base import NotFoundError, ServiceBase, ValidationError
from application.change_impact_summary import latest_completed_run
from application.change_request_service import ChangeRequestService

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------

#: Version of the ``impact_context`` DTO (spec §4.7, plan S2.8).
CONTRACT_VERSION: int = 1

#: Hard cap on ``affected_items`` in one response (spec §4.6 "Caps").
MAX_AFFECTED_ITEMS: int = 200

#: Findings pagination: default and ceiling (project envelope).
DEFAULT_FINDINGS_PAGE_SIZE: int = 25
MAX_FINDINGS_PAGE_SIZE: int = 100

#: Example chains kept per finding (``change_impact_policy.MAX_PATHS_PER_FINDING``
#: is the engine's cap; this is the read-side guard so a legacy row cannot
#: widen the payload).
MAX_CHAINS_PER_FINDING: int = 3

#: TTL of the cached SE-Auditor report per workspace (spec §4.7 "Scope und
#: Kosten": the audit is *not* recomputed on every CR read).
AUDIT_CACHE_TTL_SECONDS: int = 300

#: Warning codes — the closed enum of spec §4.7. Additive only: a code is never
#: renamed or removed.
WARNING_IMPACT_ANALYSIS_STALE = "impact_analysis_stale"
WARNING_IMPACT_ANALYSIS_NOT_AVAILABLE = "impact_analysis_not_available"
WARNING_GRAPH_TRUNCATED = "graph_truncated"
WARNING_FINDINGS_TRUNCATED = "findings_truncated"
WARNING_AUDIT_SECTION_HIDDEN = "audit_section_hidden"
WARNING_ITEM_HIDDEN = "item_hidden"
WARNING_POLICY_CLAMPED = "policy_clamped"
WARNING_FINDING_OUTDATED = "finding_outdated"
WARNING_CHANGE_SET_ITEM_WITHOUT_TRACE = "change_set_item_without_trace"
WARNING_NO_BASELINE = "no_baseline"
WARNING_TRUNCATED_SCOPE = "truncated_scope"
WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE = "semantic_neighbors_unavailable"
WARNING_RELATED_MEMORY_UNAVAILABLE = "related_memory_unavailable"
WARNING_RELATED_DECISIONS_UNAVAILABLE = "related_decisions_unavailable"

WARNING_CODES: frozenset[str] = frozenset(
    {
        WARNING_IMPACT_ANALYSIS_STALE,
        WARNING_IMPACT_ANALYSIS_NOT_AVAILABLE,
        WARNING_GRAPH_TRUNCATED,
        WARNING_FINDINGS_TRUNCATED,
        WARNING_AUDIT_SECTION_HIDDEN,
        WARNING_ITEM_HIDDEN,
        WARNING_POLICY_CLAMPED,
        WARNING_FINDING_OUTDATED,
        WARNING_CHANGE_SET_ITEM_WITHOUT_TRACE,
        WARNING_NO_BASELINE,
        WARNING_TRUNCATED_SCOPE,
        WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE,
        WARNING_RELATED_MEMORY_UNAVAILABLE,
        WARNING_RELATED_DECISIONS_UNAVAILABLE,
    }
)

#: Caps on the memory/context enrichment sections (#2747).
MAX_SEMANTIC_NEIGHBORS: int = 20
MAX_RELATED_MEMORY: int = 10
MAX_RELATED_DECISIONS: int = 10
#: Upper bound on rows scanned from ``MemoryEntry`` before keyword filtering.
MEMORY_SCAN_LIMIT: int = 200
#: Maximum characters of a memory entry surfaced in ``related_memory``.
MEMORY_EXCERPT_CHARS: int = 500

#: Roles allowed to see the gated ``audit_findings`` section (spec §4.7).
_AUDIT_ROLES: frozenset[str] = frozenset({"approver", "admin"})

#: Title-bearing column per artifact type, probed in order (``GlossaryTerm``
#: has ``term``, most types have ``title``).
_TITLE_FIELD_CANDIDATES: tuple[str, ...] = ("title", "term", "name")


def _warning(code: str, detail: str | None = None) -> dict[str, Any]:
    """Build one enum warning object (``{"code", "detail"}``, spec §4.7)."""
    assert code in WARNING_CODES, f"Unknown warning code {code!r}"
    return {"code": code, "detail": detail}


def _as_uuid(value: Any) -> UUID | None:
    """Return *value* as a ``UUID``, or ``None`` when it is not one."""
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            return None
    return None


def _as_float(value: Any) -> float:
    """Return *value* (Decimal/int/float/None) as a plain ``float``."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return 0.0


def _iso(value: Any) -> str | None:
    """Return *value* as an ISO-8601 string, or ``None``."""
    return value.isoformat() if value is not None else None


class ChangeRequestImpactContextService(ServiceBase):
    """Build the approver-facing impact context of one Change Request."""

    def __init__(
        self,
        *,
        change_request_service: ChangeRequestService | None = None,
    ) -> None:
        self._change_requests = change_request_service or ChangeRequestService()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def build(
        self,
        cr_id: UUID,
        ctx: Any,
        *,
        findings_page: int = 1,
        findings_page_size: int = DEFAULT_FINDINGS_PAGE_SIZE,
    ) -> dict[str, Any]:
        """Return the ``impact_context`` DTO (spec §4.7, ``contract_version`` 1).

        Args:
            cr_id: UUID of the Change Request.
            ctx: Resolved ``AuthContext``.
            findings_page: 1-based page of the embedded findings section.
            findings_page_size: Findings per page (1 .. 100).

        Returns:
            The DTO with ``contract_version``, ``change_request``,
            ``affected_items``, ``policy``, ``latest_analysis``, ``findings``,
            ``findings_count``, ``findings_page``, ``findings_page_size``,
            ``findings_truncated``, ``graph_truncated``, ``impact_stats``,
            ``coverage``, ``test_evidence``, ``audit_findings``, ``baseline``,
            ``enrichment`` and ``warnings``.

        Raises:
            NotFoundError: Unknown CR, or a CR outside the caller's tenant or
                workspace membership (no existence oracle).
            ValidationError: Invalid pagination input.
        """
        page, page_size = self._normalise_paging(findings_page, findings_page_size)

        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx)
        roles = self._assert_workspace_membership(cr, ctx)

        warnings: list[dict[str, Any]] = []

        # -- change set -------------------------------------------------
        affected_rows = self._change_requests.list_affected_items(cr.id, ctx)
        total_affected_rows = len(affected_rows)
        affected_rows = affected_rows[:MAX_AFFECTED_ITEMS]
        if total_affected_rows > MAX_AFFECTED_ITEMS:
            warnings.append(
                _warning(
                    WARNING_TRUNCATED_SCOPE,
                    f"change set truncated to {MAX_AFFECTED_ITEMS} of "
                    f"{total_affected_rows} affected items",
                )
            )

        # -- analysis run + findings ------------------------------------
        # The analysis bundle (findings, truncation, freshness verdict) is the
        # latest *completed* run, not the newest attempt: a later failed or
        # in-flight run must not invalidate a valid analysis (spec §4.5 check 6,
        # the ``latest_completed_run`` rule). The newest attempt stays visible
        # through the ``impact_run`` resource.
        run = latest_completed_run(cr.id)
        finding_rows = self._load_findings(run)

        # -- one bulk metadata lookup over the union ---------------------
        candidate_ids: list[str] = [str(row.item_id) for row in affected_rows]
        candidate_ids += [str(f.artifact_id) for f in finding_rows]
        candidate_ids += [
            str(hop.get("artifact_id"))
            for f in finding_rows
            for chain in f.chains.all()
            for hop in (chain.path or [])
            if hop.get("artifact_id")
        ]
        metadata = self._artifact_metadata(candidate_ids)

        visible_ids = self._visible_artifact_ids(
            list(metadata), ctx, workspace_id=cr.workspace_id, roles=roles
        )
        # Hidden rows are counted over the *projected* set (change set +
        # findings), not over chain hops: a hop is a path label, not an item
        # the caller could have been shown independently.
        projected_ids = {str(row.item_id) for row in affected_rows} | {
            str(f.artifact_id) for f in finding_rows
        }
        hidden_count = len(projected_ids - visible_ids)

        affected_items = [
            self._affected_item_dto(row, metadata)
            for row in affected_rows
            if str(row.item_id) in visible_ids
        ]
        affected_items = [item for item in affected_items if item is not None]

        outdated_findings = [
            f for f in finding_rows if str(f.artifact_id) not in metadata
        ]
        visible_findings = [
            f for f in finding_rows if str(f.artifact_id) in visible_ids
        ]

        total_findings = len(visible_findings)
        start = (page - 1) * page_size
        page_rows = visible_findings[start : start + page_size]

        finding_dtos = [
            self._finding_dto(f, metadata) for f in page_rows
        ]

        # -- sections ----------------------------------------------------
        analysis_section, analysis_warnings = self._analysis_section(
            run, page, page_size, total_findings
        )
        warnings.extend(analysis_warnings)

        impact_stats, unlinked_count = self._impact_stats(
            affected_items, visible_findings
        )
        if unlinked_count:
            warnings.append(
                _warning(
                    WARNING_CHANGE_SET_ITEM_WITHOUT_TRACE,
                    f"{unlinked_count} change-set item(s) carry no trace link.",
                )
            )

        coverage, coverage_test_cases = self._coverage_section(
            cr, affected_items
        )
        test_evidence = self._test_evidence_section(
            cr, coverage_test_cases, ctx
        )

        audit_findings = self._audit_section(
            cr, ctx, visible_ids, roles, warnings
        )

        baseline = self._baseline_section(cr, ctx, visible_ids, warnings)

        enrichment_roots = {
            str(item["artifact_id"]) for item in affected_items
        } | {str(finding.artifact_id) for finding in visible_findings}
        enrichment = self._enrichment_section(
            cr, ctx, enrichment_roots, roles, warnings
        )

        if hidden_count:
            warnings.append(
                _warning(
                    WARNING_ITEM_HIDDEN,
                    f"{hidden_count} item(s) hidden by item-level read rules.",
                )
            )
        if outdated_findings:
            warnings.append(
                _warning(
                    WARNING_FINDING_OUTDATED,
                    f"{len(outdated_findings)} finding(s) point at a deleted "
                    "artifact.",
                )
            )

        policy = self._policy_section(cr, ctx)

        return {
            "contract_version": CONTRACT_VERSION,
            "change_request": self._change_request_header(cr),
            "affected_items": affected_items,
            "policy": policy,
            "latest_analysis": analysis_section,
            "findings": finding_dtos,
            "findings_count": total_findings,
            "findings_page": page,
            "findings_page_size": page_size,
            "findings_truncated": start + len(page_rows) < total_findings,
            "graph_truncated": bool(run.truncated) if run is not None else False,
            "impact_stats": impact_stats,
            "coverage": coverage,
            "test_evidence": test_evidence,
            "audit_findings": audit_findings,
            "baseline": baseline,
            "enrichment": enrichment,
            "warnings": warnings,
        }

    def list_findings(
        self,
        cr_id: UUID,
        ctx: Any,
        *,
        page: int = 1,
        page_size: int = DEFAULT_FINDINGS_PAGE_SIZE,
        disposition: str | None = None,
    ) -> dict[str, Any]:
        """Return one page of the visible findings of the latest completed run.

        The envelope follows the project pagination shape
        ``{count, next, previous, page_size, max_page_size, results}`` plus
        ``page``. ``count`` is the *filtered total* of the visible projection
        (never the raw run), and ``next``/``previous`` are page numbers —
        this surface is not the DRF list endpoint, so no absolute URLs are
        invented (the REST action documents the same shape verbatim).

        Args:
            cr_id: UUID of the Change Request.
            ctx: Resolved ``AuthContext``.
            page: 1-based page number.
            page_size: Rows per page (1 .. 100).
            disposition: Optional filter on the *finding* disposition
                (``open``/``accepted``/``mitigated``/``rejected``/``waived``).

        Raises:
            NotFoundError: Unknown CR, or a CR outside the caller's tenant or
                workspace membership.
            ValidationError: Invalid pagination input or an unknown
                ``disposition``.
        """
        page, page_size = self._normalise_paging(page, page_size)
        allowed_dispositions = {
            choice for choice in ("open", "accepted", "mitigated", "rejected", "waived")
        }
        if disposition is not None and disposition not in allowed_dispositions:
            raise ValidationError(
                "disposition must be one of: "
                + ", ".join(sorted(allowed_dispositions))
            )

        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx)
        roles = self._assert_workspace_membership(cr, ctx)

        run = latest_completed_run(cr.id)
        finding_rows = self._load_findings(run)

        metadata = self._artifact_metadata(
            [str(f.artifact_id) for f in finding_rows]
        )
        visible_ids = self._visible_artifact_ids(
            list(metadata), ctx, workspace_id=cr.workspace_id, roles=roles
        )

        rows = [f for f in finding_rows if str(f.artifact_id) in visible_ids]
        if disposition is not None:
            rows = [f for f in rows if f.disposition == disposition]

        total = len(rows)
        start = (page - 1) * page_size
        window = rows[start : start + page_size]

        return {
            "count": total,
            "next": page + 1 if start + page_size < total else None,
            "previous": page - 1 if page > 1 else None,
            "page": page,
            "page_size": page_size,
            "max_page_size": MAX_FINDINGS_PAGE_SIZE,
            "results": [self._finding_dto(f, metadata) for f in window],
        }

    def get_run(
        self, cr_id: UUID, run_id: UUID, ctx: Any
    ) -> dict[str, Any]:
        """Return one analysis run of a Change Request (read-only).

        The run of another CR or workspace answers ``NotFoundError`` — the
        ``run.workspace_id`` / ``change_request_id`` fence is part of the
        lookup, not a post-hoc check.

        ``policy`` is deliberately **not** fabricated: a run stores the
        ``policy_hash`` it was produced under, not the typed values, so the
        current effective policy would be a false claim about the past run.
        """
        self._set_tenant_context(ctx)
        cr = self._load_change_request(cr_id, ctx)
        self._assert_workspace_membership(cr, ctx)

        from persistence.models import ChangeImpactRun

        run = (
            ChangeImpactRun.objects.filter(
                id=run_id,
                change_request_id=cr.id,
                workspace_id=cr.workspace_id,
            )
            .select_related("baseline")
            .first()
        )
        if run is None:
            raise NotFoundError(
                f"ChangeImpactRun {run_id} not found for ChangeRequest {cr_id}"
            )
        return self.run_dto(run)

    # ------------------------------------------------------------------
    # Fences
    # ------------------------------------------------------------------

    def _load_change_request(self, cr_id: UUID, ctx: Any) -> Any:
        """Load the CR tenant-scoped, translating a bad id into 404."""
        try:
            return self._change_requests.get_change_request(cr_id, ctx)
        except (NotFoundError, ValueError) as exc:
            raise NotFoundError(f"ChangeRequest {cr_id} not found") from exc

    def _assert_workspace_membership(self, cr: Any, ctx: Any) -> tuple[str, ...]:
        """Return the caller's roles in ``cr.workspace_id`` or raise 404.

        Tenant scoping alone would let a member of workspace A read a change
        request of workspace B *inside the same tenant* (spec §4.7, AC-22).
        The active role set is what "membership" means in this codebase
        (``AuthorizationService.active_roles_for``), so an empty set is
        indistinguishable from "no such CR" for the caller.
        """
        from auth_tenancy.resource_scope import workspace_fence_denial
        from auth_tenancy.services.authorization import AuthorizationService

        denials = workspace_fence_denial(
            getattr(ctx, "api_key_workspace_ids", ()), cr.workspace_id
        )
        if denials is not None:
            raise NotFoundError(f"ChangeRequest {cr.id} not found")

        roles = AuthorizationService().active_roles_for(
            user_id=ctx.user_id, workspace_id=cr.workspace_id
        )
        if not roles:
            raise NotFoundError(f"ChangeRequest {cr.id} not found")
        return roles

    def _visible_artifact_ids(
        self,
        artifact_ids: list[str],
        ctx: Any,
        *,
        workspace_id: UUID,
        roles: tuple[str, ...],
    ) -> set[str]:
        """Return the subset of *artifact_ids* the caller may READ.

        One batched item-level lookup (PERF-006) instead of one query per row.
        Ids that are not UUIDs cannot address a permission rule and are dropped
        fail-closed (they cannot be shown either, since no metadata exists).
        """
        from application.effective_permission_service import (
            EffectivePermissionService,
        )

        uuids = [u for u in (_as_uuid(a) for a in artifact_ids) if u is not None]
        if not uuids:
            return set()

        try:
            decisions = EffectivePermissionService().resolve_effective_permissions_batch(
                active_roles=roles,
                user_id=ctx.user_id,
                workspace_id=workspace_id,
                artifact_ids=uuids,
                level="read",
                scope=getattr(ctx, "scope", None),
            )
        except Exception:  # noqa: BLE001 — never fail the read for a projection
            # Fail-closed per item: an unresolvable permission question hides
            # every row instead of showing rows the caller may not read. Log the
            # failure so an outage is distinguishable from an ordinary denial.
            logger.warning(
                "change_request_impact_context: permission resolution failed; "
                "hiding all %d candidate artifact(s)",
                len(uuids),
                exc_info=True,
            )
            return set()

        return {
            str(artifact_id)
            for artifact_id, decision in decisions.items()
            if artifact_id is not None and decision.is_allowed
        }

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    @staticmethod
    def _load_findings(run: Any) -> list[Any]:
        """Return the run's findings with their chains prefetched (no N+1)."""
        if run is None:
            return []
        return list(
            run.findings.prefetch_related("chains").order_by(
                "-weight", "artifact_id"
            )
        )

    def _artifact_metadata(self, artifact_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Batch-resolve ``artifact_id -> {uid,title,status,lock_version,…}``.

        ONE query for the ``Artifact`` rows (which own ``lifecycle_status`` and
        the optimistic-lock counter), one per entity type present (which own
        ``uid``/``title``/the entity id), one aggregate for the latest recorded
        revision and one per item type for the workflow state. The number of
        queries therefore tracks the number of *types* in the page, not the
        number of artifacts.

        ``lock_version`` is ``Artifact.version`` (the optimistic counter) and is
        kept strictly separate from ``revision`` (the latest ``ArtifactVersion``
        number, ``None`` when no revision was ever recorded) — spec §4.6.
        """
        from persistence.artifact_backing import ARTIFACT_TYPE_MODELS, model_for
        from persistence.models import Artifact, ArtifactVersion
        from workflow import state_reader

        ids = sorted({str(a) for a in artifact_ids if a})
        if not ids:
            return {}

        metadata: dict[str, dict[str, Any]] = {}
        for row in Artifact.objects.filter(id__in=ids).values(
            "id", "artifact_type", "lifecycle_status", "version"
        ):
            metadata[str(row["id"])] = {
                "artifact_id": str(row["id"]),
                "entity_id": None,
                "entity_type": row["artifact_type"],
                "uid": None,
                "title": None,
                "lifecycle_status": row["lifecycle_status"],
                "lock_version": row["version"],
                "revision": None,
                "status": None,
            }

        by_type: dict[str, list[str]] = defaultdict(list)
        for artifact_id, entry in metadata.items():
            by_type[entry["entity_type"]].append(artifact_id)

        for artifact_type, type_ids in by_type.items():
            if artifact_type not in ARTIFACT_TYPE_MODELS:
                continue
            model = model_for(artifact_type)
            available = {field.name for field in model._meta.fields}
            values = ["id", "artifact_id"]
            values += [name for name in _TITLE_FIELD_CANDIDATES if name in available]
            if "uid" in available:
                values.append("uid")
            for row in model.objects.filter(artifact_id__in=type_ids).values(*values):
                entry = metadata.get(str(row["artifact_id"]))
                if entry is None:  # pragma: no cover - artifact vanished
                    continue
                entry["entity_id"] = str(row["id"])
                for name in _TITLE_FIELD_CANDIDATES:
                    if name in row:
                        entry["title"] = row[name] or ""
                        break
                entry["uid"] = row.get("uid")

        # Latest recorded content revision per artifact (plan S2.8: ``revision``
        # only when ArtifactVersion exists — it does, so never echo the lock
        # counter in its place).
        for row in (
            ArtifactVersion.objects.filter(artifact_id__in=list(metadata))
            .values("artifact_id")
            .annotate(latest=Max("revision"))
        ):
            entry = metadata.get(str(row["artifact_id"]))
            if entry is not None:
                entry["revision"] = row["latest"]

        for artifact_type, type_ids in by_type.items():
            item_ids = [
                (metadata[aid]["entity_id"] or aid)
                for aid in type_ids
                if aid in metadata
            ]
            if not item_ids:
                continue
            try:
                states = state_reader.current_states(
                    artifact_type, item_ids, tenant_id=None
                )
            except Exception:  # noqa: BLE001 — a status is a label, not a gate
                states = {}
            for aid in type_ids:
                entry = metadata.get(aid)
                if entry is None:
                    continue
                key = entry["entity_id"] or aid
                status = states.get(str(key))
                if status is None:
                    try:
                        status = state_reader.initial_state(artifact_type)
                    except (KeyError, TypeError):
                        status = None
                entry["status"] = status

        return metadata

    # ------------------------------------------------------------------
    # Section builders
    # ------------------------------------------------------------------

    @staticmethod
    def _change_request_header(cr: Any) -> dict[str, Any]:
        """Return the CR header block of the DTO (spec §4.7)."""
        from workflow import state_reader

        try:
            status = state_reader.current_state("ChangeRequest", cr.id)
        except Exception:  # noqa: BLE001 — header must not fail the read
            status = None
        return {
            "id": str(cr.id),
            "title": cr.title,
            "status": status or "draft",
            "change_reason": getattr(cr, "change_reason", "") or "",
            "impact_source": getattr(cr, "impact_source", "none") or "none",
            "baseline_id": (
                str(cr.baseline_id) if getattr(cr, "baseline_id", None) else None
            ),
        }

    def _analysis_section(
        self,
        run: Any,
        page: int,
        page_size: int,
        total_findings: int,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Return ``(latest_analysis, warnings)``.

        ``stale`` is the engine's gate-fingerprint verdict over the run's
        *stored frontier* (see :meth:`_stale_verdict`): a changed node, a new
        incident edge or a catalog/policy change invalidates the run, and any
        incompleteness or error also answers stale (fail-closed). ``build``
        passes the latest *completed* run, so a later ``failed``/``pending``
        attempt can never invalidate a valid analysis (spec §4.5 check 6, the
        ``latest_completed_run`` rule); the warning set carries
        ``impact_analysis_not_available`` while no completed run exists.
        """
        warnings: list[dict[str, Any]] = []
        if run is None:
            return None, [_warning(WARNING_IMPACT_ANALYSIS_NOT_AVAILABLE)]

        start = (page - 1) * page_size
        if start + page_size < total_findings:
            warnings.append(
                _warning(
                    WARNING_FINDINGS_TRUNCATED,
                    f"Showing findings {start + 1}–{start + page_size} of "
                    f"{total_findings}.",
                )
            )
        if run.truncated:
            warnings.append(
                _warning(
                    WARNING_GRAPH_TRUNCATED,
                    run.truncated_reason or None,
                )
            )
            warnings.append(
                _warning(
                    WARNING_TRUNCATED_SCOPE,
                    "The analysis stopped at a cap; findings are incomplete.",
                )
            )

        stale = self._stale_verdict(run)
        if stale:
            warnings.append(
                _warning(
                    WARNING_IMPACT_ANALYSIS_STALE,
                    "The graph, the change set or the policy changed after "
                    "this analysis ran; re-run it before relying on it.",
                )
            )

        return (
            {
                "id": str(run.id),
                "status": run.status,
                "finished_at": _iso(run.finished_at),
                "algorithm_version": run.algorithm_version,
                "truncated": bool(run.truncated),
                "llm_used": bool(run.llm_used),
                "stale": stale,
            },
            warnings,
        )

    @staticmethod
    def _stale_verdict(run: Any) -> bool:
        """Return whether *run* is stale, using the gate's own re-check.

        The verdict comes from
        :meth:`ChangeImpactEngine.recheck_gate_fingerprint`: a batched lookup
        over the run's stored ``visited_node_ids`` plus their incident edges,
        the current link catalog and the current policy — no full traversal, no
        LLM, no write. No fingerprint internals and no node list leave this
        method; only the boolean does.

        Fail-closed in every direction: an unresolvable fingerprint, an
        incomplete capture, a failed recomputation or any unexpected error
        answers ``True``. A freshness question that cannot be answered must
        never read as fresh.

        A run that is not ``completed`` carries no ``gate_fingerprint``, so
        this method refuses to manufacture a verdict for it and answers *not
        stale* — the freshness question belongs to the latest completed
        analysis, never to a newer failed/pending/running attempt.
        """
        from application.change_impact_engine import ChangeImpactEngine
        from persistence.models import ChangeImpactRun

        if getattr(run, "status", None) != ChangeImpactRun.Status.COMPLETED:
            return False
        try:
            return not ChangeImpactEngine().recheck_gate_fingerprint(run)
        except Exception:  # noqa: BLE001 — fail closed, never claim fresh
            return True

    def _affected_item_dto(
        self, row: Any, metadata: dict[str, dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Return one ``affected_items[]`` entry, or ``None`` if unresolvable."""
        entry = metadata.get(str(row.item_id))
        if entry is None:
            return None
        return {
            "artifact_id": str(row.item_id),
            "entity_id": entry["entity_id"],
            "entity_type": entry["entity_type"],
            "uid": entry["uid"],
            "title": entry["title"],
            "status": entry["status"],
            "lock_version": entry["lock_version"],
            "revision": entry["revision"],
            "change_action": row.change_action,
            "version_before": row.version_before,
            "version_after": row.version_after,
            "state_before": row.state_before,
            "state_after": row.state_after,
            "removed_reason": row.removed_reason or None,
        }

    def _finding_dto(
        self, finding: Any, metadata: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        """Return one ``findings[]`` entry with at most three chains."""
        entry = metadata.get(str(finding.artifact_id), {})
        chains = sorted(
            finding.chains.all(),
            key=lambda chain: (
                chain.hop_distance,
                -_as_float(chain.weight),
                chain.path_hash,
            ),
        )[:MAX_CHAINS_PER_FINDING]

        return {
            "id": str(finding.id),
            "artifact_id": str(finding.artifact_id),
            "entity_id": entry.get("entity_id"),
            "entity_type": finding.entity_type,
            "uid": entry.get("uid"),
            "title": entry.get("title"),
            "hop_distance": finding.hop_distance,
            "weight": _as_float(finding.weight),
            "severity": finding.severity,
            "origin": finding.origin,
            "via_link_types": list(finding.via_link_types or []),
            "chains": [
                self._chain_dto(chain, finding, metadata) for chain in chains
            ],
            "disposition": finding.disposition,
            "effective_disposition": finding.disposition,
            "gate_open": bool(finding.gate_open),
            "note": finding.note or "",
            "decided_by": (
                str(finding.decided_by_id) if finding.decided_by_id else None
            ),
            "decided_at": finding.decided_at,
            "inherited_from_run_id": (
                str(finding.inherited_from_run_id)
                if finding.inherited_from_run_id
                else None
            ),
            "rationale": finding.rationale or "",
            "version": finding.version,
        }

    def _chain_dto(
        self, chain: Any, finding: Any, metadata: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        """Return one chain with its hops enriched (uid/title, never queried)."""
        hops = []
        for hop in chain.path or []:
            artifact_id = str(hop.get("artifact_id") or "")
            hop_meta = metadata.get(artifact_id, {})
            hops.append(
                {
                    "artifact_id": artifact_id,
                    "uid": hop_meta.get("uid"),
                    "title": hop_meta.get("title"),
                    "link_type": hop.get("link_type"),
                    "direction": hop.get("direction"),
                    "suspect": bool(hop.get("suspect")),
                    "weight": _as_float(hop.get("weight")),
                }
            )
        effective = chain.disposition or finding.disposition
        return {
            "id": str(chain.id),
            "path_hash": chain.path_hash,
            "weight": _as_float(chain.weight),
            "path": hops,
            "disposition": chain.disposition,
            "effective_disposition": effective,
            "note": chain.note or "",
            "decided_by": str(chain.decided_by_id) if chain.decided_by_id else None,
            "decided_at": chain.decided_at,
            "version": chain.version,
            "inherited_from_run_id": (
                str(chain.inherited_from_run_id)
                if chain.inherited_from_run_id
                else None
            ),
        }

    def _impact_stats(
        self,
        affected_items: list[dict[str, Any]],
        visible_findings: list[Any],
    ) -> tuple[dict[str, Any], int]:
        """Return ``(impact_stats, unlinked_change_set_items)``.

        Everything is computed from the *visible* projection (spec §4.7):
        a hidden item must not be countable through a statistic.

        ``fan_out_max`` is the largest number of visible findings a single
        change-set root reaches, derived from the *stored* chains. The engine
        keeps at most three chains per finding, so a root that only occurs in a
        discarded fourth path is not counted — the honest lower bound rather
        than an invented exact degree.
        """
        count_by_type: dict[str, int] = defaultdict(int)
        blocking = 0
        max_weight = 0.0
        findings_per_root: dict[str, set[str]] = defaultdict(set)

        for finding in visible_findings:
            count_by_type[finding.entity_type] += 1
            if finding.severity == "blocking":
                blocking += 1
            max_weight = max(max_weight, _as_float(finding.weight))
            for chain in finding.chains.all():
                findings_per_root[str(chain.root_artifact_id)].add(
                    str(finding.artifact_id)
                )

        unlinked = self._count_unlinked_change_set_items(affected_items)

        return (
            {
                "count_by_type": dict(sorted(count_by_type.items())),
                "blocking_count": blocking,
                "max_weight": max_weight,
                "fan_out_max": max(
                    (len(ids) for ids in findings_per_root.values()), default=0
                ),
                "unlinked_change_set_items": unlinked,
            },
            unlinked,
        )

    @staticmethod
    def _count_unlinked_change_set_items(
        affected_items: list[dict[str, Any]],
    ) -> int:
        """Count visible change-set artifacts that carry no trace link at all."""
        from persistence.models import TraceLink

        ids = [item["artifact_id"] for item in affected_items]
        if not ids:
            return 0
        linked: set[str] = set()
        for row in TraceLink.objects.filter(source_id__in=ids).values(
            "source_id"
        ):
            linked.add(str(row["source_id"]))
        for row in TraceLink.objects.filter(target_id__in=ids).values(
            "target_id"
        ):
            linked.add(str(row["target_id"]))
        return sum(1 for artifact_id in ids if artifact_id not in linked)

    def _coverage_section(
        self,
        cr: Any,
        affected_items: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Return ``(coverage, test_cases)`` for the affected requirements only.

        Reuses :class:`traceability.coverage_calculator.CoverageCalculator`
        (ADR-L3-TE3-01/02) — one call, then narrowed to the affected
        Requirement entity ids. ``uncovered_ids`` are *entity* ids, the id space
        the requirement routes and ``requirement.get`` use.
        """
        requirement_ids = [
            item["entity_id"]
            for item in affected_items
            if item["entity_type"] == "Requirement" and item["entity_id"]
        ]
        empty = {
            "requirements_affected": 0,
            "covered": 0,
            "uncovered": 0,
            "uncovered_ids": [],
        }
        if not requirement_ids:
            return empty, []

        from traceability.coverage_calculator import CoverageCalculator

        try:
            data = CoverageCalculator().get_coverage_data(cr.workspace_id)
        except Exception:  # noqa: BLE001 — coverage must not fail the read
            return empty, []

        wanted = set(requirement_ids)
        entries = [
            entry
            for entry in data.entries
            if str(entry.requirement_id) in wanted
        ]
        uncovered = [str(entry.requirement_id) for entry in entries if not entry.test_cases]
        covered = len(entries) - len(uncovered)
        test_cases = [tc for entry in entries for tc in entry.test_cases]
        return (
            {
                "requirements_affected": len(entries),
                "covered": covered,
                "uncovered": len(uncovered),
                "uncovered_ids": uncovered,
            },
            test_cases,
        )

    def _test_evidence_section(
        self,
        cr: Any,
        test_cases: list[dict[str, Any]],
        ctx: Any,
    ) -> dict[str, Any]:
        """Return ``test_evidence`` from the linked TestCases + latest run.

        ``aggregation`` is the documented ``"latest_completed_run"``: the status
        reported is the most recent run that actually finished **and executed at
        least one of the linked TestCases**. A workspace-wide run that never
        touched this change request's tests is not evidence for it (H-153), so
        it is ignored rather than reported in creation order. When no such run
        exists, ``last_run_status`` is ``None`` — never a fabricated value.
        """
        linked = {
            str(tc.get("test_case_id") or tc.get("id"))
            for tc in test_cases
            if tc.get("test_case_id") or tc.get("id")
        }

        last_status: str | None = None
        try:
            from application.test_run_service import TestRunService

            if linked:
                completed = (
                    TestRunService()
                    .list_test_runs(cr.workspace_id, ctx)
                    .filter(
                        finished_at__isnull=False,
                        status__in={"passed", "failed", "partial", "closed"},
                        results__test_case_id__in=linked,
                    )
                    .distinct()
                    .first()
                )
                last_status = (
                    completed.status if completed is not None else None
                )
        except Exception:  # noqa: BLE001 — evidence must not fail the read
            # The linked TestCases come from the coverage pass above, not from
            # the test-run table, so they stay countable; only the aggregate
            # run status is unknown (reported as null, never fabricated).
            last_status = None

        return {
            "linked_test_cases": len(linked),
            "last_run_status": last_status,
            "aggregation": "latest_completed_run",
        }

    def _audit_section(
        self,
        cr: Any,
        ctx: Any,
        visible_ids: set[str],
        roles: tuple[str, ...],
        warnings: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Return the gated ``audit_findings`` section (spec §4.7).

        Only Approver/Admin may see it; everyone else gets ``[]`` plus
        ``audit_section_hidden``. The report is served from a short-lived
        per-workspace cache and filtered to ``artifact_ids ∩ affected set`` —
        a CR read never triggers a workspace-wide audit run of its own.
        """
        if not (_AUDIT_ROLES & {role.lower() for role in roles}):
            warnings.append(_warning(WARNING_AUDIT_SECTION_HIDDEN))
            return []

        try:
            findings = self._cached_audit_findings(cr, ctx)
        except Exception:  # noqa: BLE001 — an audit outage is not a read error
            warnings.append(_warning(WARNING_AUDIT_SECTION_HIDDEN))
            return []

        return [
            {
                "rule_id": finding["rule_id"],
                "severity": finding["severity"],
                "message": finding["message"],
                "artifact_ids": finding["artifact_ids"],
            }
            for finding in findings
            if visible_ids & set(finding.get("artifact_ids") or ())
        ]

    @staticmethod
    def _audit_cache_key(cr: Any, ctx: Any) -> str:
        """Return the per-(tenant, workspace, roles) cache key of the audit report."""
        roles_key = ",".join(
            sorted(
                str(role).lower()
                for role in (getattr(ctx, "active_roles", ()) or ())
            )
        )
        return (
            f"change_request_impact_context:se_audit:{ctx.tenant_id}:"
            f"{cr.workspace_id}:{roles_key}"
        )

    def _cached_audit_findings(
        self, cr: Any, ctx: Any
    ) -> list[dict[str, Any]]:
        """Return the workspace's SE-Auditor findings, cached for the TTL.

        The cache stores plain dicts (JSON-safe, transport-agnostic) so a
        backend swap cannot resurrect a stale Python object graph. A cached
        empty list is a valid entry: a clean workspace must not re-run the
        auditor on every approval read.
        """
        key = self._audit_cache_key(cr, ctx)
        cached = cache.get(key)
        if cached is not None:
            return cached

        from application.audit_service import AuditService

        report = AuditService().run_audit(cr.workspace_id, ctx)
        findings = [view.finding.to_dict() for view in report.findings]
        cache.set(key, findings, AUDIT_CACHE_TTL_SECONDS)
        return findings

    def _baseline_section(
        self,
        cr: Any,
        ctx: Any,
        visible_ids: set[str],
        warnings: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Return ``baseline`` (or ``None`` + ``no_baseline``).

        ``drift`` reuses the existing #399 path
        (``BaselineFacade.memberships_for_artifact``), narrowed to the CR's
        baseline: the CR has drifted when at least one visible change-set item
        no longer matches the snapshot. When the drift path is unavailable the
        ``drift`` key is **omitted** (spec §4.7: no made-up value) while
        ``id``/``name`` stay.
        """
        baseline = getattr(cr, "baseline", None)
        if getattr(cr, "baseline_id", None) is None or baseline is None:
            warnings.append(_warning(WARNING_NO_BASELINE))
            return None

        section: dict[str, Any] = {
            "id": str(baseline.id),
            "name": baseline.name,
        }
        drift = self._baseline_drift(baseline.id, visible_ids, ctx)
        if drift is not None:
            section["drift"] = drift
        return section

    @staticmethod
    def _baseline_drift(
        baseline_id: UUID, visible_ids: set[str], ctx: Any
    ) -> bool | None:
        """Return whether any visible change-set item drifted from *baseline_id*.

        ``None`` means "the drift path could not answer" — the caller omits the
        field instead of claiming ``False``.
        """
        from application.baseline_facade import BaselineFacade

        facade = BaselineFacade()
        try:
            for artifact_id in sorted(visible_ids):
                parsed = _as_uuid(artifact_id)
                if parsed is None:
                    continue
                for membership in facade.memberships_for_artifact(parsed, ctx):
                    if membership.baseline_id == baseline_id and membership.drifted:
                        return True
        except Exception:  # noqa: BLE001 — a drift label must not fail the read
            return None
        return False

    # ------------------------------------------------------------------
    # Enrichment (#2747): semantic neighbours, related memory, decisions
    # ------------------------------------------------------------------

    def _enrichment_section(
        self,
        cr: Any,
        ctx: Any,
        root_ids: set[str],
        roles: tuple[str, ...],
        warnings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Build the additive ``enrichment`` section (#2747).

        Every sub-section is read-only, bounded, permission-filtered to the
        visible change-set/finding artifacts and fails open to an explicit
        status/note + warning instead of failing the whole read.
        """
        semantic = self._semantic_neighbors_section(
            cr, ctx, root_ids, roles, warnings
        )
        memory = self._related_memory_section(cr, ctx, root_ids, warnings)
        decisions = self._related_decisions_section(
            cr, ctx, root_ids, roles, semantic["items"], warnings
        )

        degraded = bool(
            semantic["degraded"] or memory["degraded"] or decisions["degraded"]
        )
        notes = [
            note
            for note in (
                semantic["note"],
                memory["note"],
                decisions["note"],
            )
            if note
        ]
        return {
            "status": "degraded" if degraded else "ok",
            "degraded": degraded,
            "note": " ".join(notes) if notes else None,
            "semantic_neighbors_status": semantic["status"],
            "semantic_neighbors_degraded": semantic["degraded"],
            "semantic_neighbors_note": semantic["note"],
            "semantic_neighbors": semantic["items"],
            "related_memory_status": memory["status"],
            "related_memory_degraded": memory["degraded"],
            "related_memory_note": memory["note"],
            "related_memory": memory["items"],
            "related_decisions_status": decisions["status"],
            "related_decisions_degraded": decisions["degraded"],
            "related_decisions_note": decisions["note"],
            "related_decisions": decisions["items"],
        }

    def _semantic_neighbors_section(
        self,
        cr: Any,
        ctx: Any,
        root_ids: set[str],
        roles: tuple[str, ...],
        warnings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return the ``semantic_neighbors`` sub-section from ContextEdge."""
        from context_graph.models import WorkspaceContextSettings

        try:
            state = (
                WorkspaceContextSettings.objects.filter(
                    workspace_id=cr.workspace_id
                )
                .values("enabled", "last_error")
                .first()
            )
        except Exception:  # noqa: BLE001 — enrichment must not fail the read
            logger.warning(
                "change_request_impact_context: context graph state lookup failed",
                exc_info=True,
            )
            note = (
                "Context graph state could not be read; semantic neighbors "
                "are unavailable."
            )
            warnings.append(_warning(WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE, note))
            return {
                "status": "degraded",
                "degraded": True,
                "note": note,
                "items": [],
            }
        if state is None or not state["enabled"]:
            note = (
                "Context graph is disabled for this workspace; "
                "semantic neighbors are unavailable."
            )
            warnings.append(_warning(WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE, note))
            return {
                "status": "disabled",
                "degraded": True,
                "note": note,
                "items": [],
            }

        degraded = bool(state["last_error"])
        note: str | None = None
        if degraded:
            note = (
                "Context graph projection reported an error; semantic "
                "neighbors may be incomplete."
            )

        try:
            rows = self._semantic_neighbor_rows(root_ids, ctx)
            root_set = set(root_ids)
            neighbor_ids: set[str] = set()
            edge_rows: list[tuple[dict[str, Any], str, str]] = []
            for row in rows:
                source = str(row["source_id"])
                target = str(row["target_id"])
                if source in root_set:
                    other, related_to = target, source
                elif target in root_set:
                    other, related_to = source, target
                else:
                    continue
                if other in root_set:
                    continue
                neighbor_ids.add(other)
                edge_rows.append((row, other, related_to))

            visible_neighbors: set[str] = set()
            neighbor_metadata: dict[str, dict[str, Any]] = {}
            if neighbor_ids:
                from persistence.models import Artifact

                workspace_ids = {
                    str(artifact_id)
                    for artifact_id in Artifact.objects.filter(
                        id__in=list(neighbor_ids),
                        tenant_id=ctx.tenant_id,
                        workspace_id=cr.workspace_id,
                    ).values_list("id", flat=True)
                }
                visible_neighbors = self._visible_artifact_ids(
                    list(workspace_ids),
                    ctx,
                    workspace_id=cr.workspace_id,
                    roles=roles,
                )
                neighbor_metadata = self._artifact_metadata(
                    list(visible_neighbors)
                )

            entries: dict[tuple[str, str, str, str], dict[str, Any]] = {}
            for row, other, related_to in edge_rows:
                if other not in visible_neighbors:
                    continue
                meta = neighbor_metadata.get(other, {})
                key = (other, row["edge_kind"], row["origin"], related_to)
                entries[key] = {
                    "artifact_id": other,
                    "title": meta.get("title") or "",
                    "artifact_type": meta.get("entity_type") or "",
                    "uid": meta.get("uid"),
                    "score": _as_float(row["confidence"]),
                    "edge_kind": row["edge_kind"],
                    "source": row["origin"],
                    "related_to_artifact_id": related_to,
                }
            ordered = sorted(
                entries.values(),
                key=lambda item: (
                    -item["score"],
                    item["artifact_id"],
                    item["edge_kind"],
                    item["source"],
                    item["related_to_artifact_id"],
                ),
            )[:MAX_SEMANTIC_NEIGHBORS]
        except Exception:  # noqa: BLE001 — enrichment must not fail the read
            logger.warning(
                "change_request_impact_context: semantic neighbor lookup failed",
                exc_info=True,
            )
            note = (
                "Semantic neighbor lookup failed; semantic neighbors are "
                "unavailable."
            )
            warnings.append(_warning(WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE, note))
            return {
                "status": "degraded",
                "degraded": True,
                "note": note,
                "items": [],
            }

        if degraded:
            warnings.append(_warning(WARNING_SEMANTIC_NEIGHBORS_UNAVAILABLE, note))
        return {
            "status": "degraded" if degraded else "ok",
            "degraded": degraded,
            "note": note,
            "items": ordered,
        }

    def _related_memory_section(
        self,
        cr: Any,
        ctx: Any,
        root_ids: set[str],
        warnings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return the ``related_memory`` sub-section from ``MemoryEntry``."""
        from memory.models import WorkspaceMemorySettings

        try:
            settings = (
                WorkspaceMemorySettings.objects.filter(
                    workspace_id=cr.workspace_id
                )
                .values("enabled")
                .first()
            )
        except Exception:  # noqa: BLE001 — enrichment must not fail the read
            logger.warning(
                "change_request_impact_context: workspace memory state "
                "lookup failed",
                exc_info=True,
            )
            note = (
                "Workspace memory state could not be read; related memory "
                "is unavailable."
            )
            warnings.append(_warning(WARNING_RELATED_MEMORY_UNAVAILABLE, note))
            return {
                "status": "degraded",
                "degraded": True,
                "note": note,
                "items": [],
            }
        if settings is not None and not settings["enabled"]:
            note = (
                "Workspace memory is disabled for this workspace; "
                "related memory is unavailable."
            )
            warnings.append(_warning(WARNING_RELATED_MEMORY_UNAVAILABLE, note))
            return {
                "status": "disabled",
                "degraded": True,
                "note": note,
                "items": [],
            }

        try:
            items = self._related_memory_rows(cr, ctx, root_ids)
        except Exception:  # noqa: BLE001 — enrichment must not fail the read
            logger.warning(
                "change_request_impact_context: related memory lookup failed",
                exc_info=True,
            )
            note = "Related memory lookup failed; related memory is unavailable."
            warnings.append(_warning(WARNING_RELATED_MEMORY_UNAVAILABLE, note))
            return {
                "status": "degraded",
                "degraded": True,
                "note": note,
                "items": [],
            }

        return {
            "status": "ok",
            "degraded": False,
            "note": None,
            "items": items,
        }

    def _related_decisions_section(
        self,
        cr: Any,
        ctx: Any,
        root_ids: set[str],
        roles: tuple[str, ...],
        semantic_items: list[dict[str, Any]],
        warnings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return the ``related_decisions`` sub-section (ADR artifacts)."""
        degraded = False
        notes: list[str] = []
        entries: dict[tuple[str, str, str, str], dict[str, Any]] = {}

        for item in semantic_items:
            if item.get("artifact_type") != "Adr":
                continue
            key = (
                item["artifact_id"],
                "semantic_neighbor",
                item["edge_kind"],
                item["related_to_artifact_id"],
            )
            entries[key] = {
                "artifact_id": item["artifact_id"],
                "title": item["title"],
                "uid": item["uid"],
                "artifact_type": "Adr",
                "source": "semantic_neighbor",
                "link_type": item["edge_kind"],
                "related_to_artifact_id": item["related_to_artifact_id"],
            }

        try:
            rows = self._trace_linked_decision_rows(root_ids, ctx)
            candidate_ids = {row["other"] for row in rows}
            visible_adrs: set[str] = set()
            adr_metadata: dict[str, dict[str, Any]] = {}
            if candidate_ids:
                from persistence.models import Artifact

                adr_ids = {
                    str(artifact_id)
                    for artifact_id in Artifact.objects.filter(
                        id__in=list(candidate_ids),
                        tenant_id=ctx.tenant_id,
                        workspace_id=cr.workspace_id,
                        artifact_type="Adr",
                    ).values_list("id", flat=True)
                }
                visible_adrs = self._visible_artifact_ids(
                    list(adr_ids),
                    ctx,
                    workspace_id=cr.workspace_id,
                    roles=roles,
                )
                adr_metadata = self._artifact_metadata(list(visible_adrs))
            for row in rows:
                other = row["other"]
                if other not in visible_adrs:
                    continue
                meta = adr_metadata.get(other, {})
                key = (other, "trace_link", row["link_type"], row["related_to"])
                entries[key] = {
                    "artifact_id": other,
                    "title": meta.get("title") or "",
                    "uid": meta.get("uid"),
                    "artifact_type": "Adr",
                    "source": "trace_link",
                    "link_type": row["link_type"],
                    "related_to_artifact_id": row["related_to"],
                }
        except Exception:  # noqa: BLE001 — enrichment must not fail the read
            logger.warning(
                "change_request_impact_context: related decisions lookup failed",
                exc_info=True,
            )
            degraded = True
            notes.append(
                "Related decisions lookup failed; trace-linked decisions may "
                "be incomplete."
            )
            warnings.append(
                _warning(
                    WARNING_RELATED_DECISIONS_UNAVAILABLE,
                    "Related decisions lookup failed.",
                )
            )

        ordered = sorted(
            entries.values(),
            key=lambda item: (
                item["artifact_id"],
                item["source"],
                item["link_type"],
                item["related_to_artifact_id"],
            ),
        )[:MAX_RELATED_DECISIONS]
        return {
            "status": "degraded" if degraded else "ok",
            "degraded": degraded,
            "note": " ".join(notes) if notes else None,
            "items": ordered,
        }

    @staticmethod
    def _semantic_neighbor_rows(
        root_ids: set[str], ctx: Any
    ) -> list[dict[str, Any]]:
        """Return raw ``ContextEdge`` rows touching *root_ids* (tenant-scoped)."""
        from django.db.models import Q

        from context_graph.models import ContextEdge

        uuids = [u for u in (_as_uuid(aid) for aid in sorted(root_ids)) if u]
        if not uuids:
            return []
        rows = (
            ContextEdge.objects.filter(tenant_id=ctx.tenant_id)
            .filter(Q(source_id__in=uuids) | Q(target_id__in=uuids))
            .values("source_id", "target_id", "edge_kind", "origin", "confidence")
        )
        return [dict(row) for row in rows]

    @staticmethod
    def _trace_linked_decision_rows(
        root_ids: set[str], ctx: Any
    ) -> list[dict[str, str]]:
        """Return TraceLink neighbours of *root_ids* (candidate ADR ids)."""
        from django.db.models import Q

        from persistence.models import TraceLink

        root_uuids = [u for u in (_as_uuid(aid) for aid in sorted(root_ids)) if u]
        if not root_uuids:
            return []
        rows = (
            TraceLink.objects.filter(tenant_id=ctx.tenant_id)
            .filter(Q(source_id__in=root_uuids) | Q(target_id__in=root_uuids))
            .values("source_id", "target_id", "link_type")
        )
        root_set = set(root_ids)
        result: list[dict[str, str]] = []
        for row in rows:
            source = str(row["source_id"])
            target = str(row["target_id"])
            if source in root_set:
                other, related_to = target, source
            elif target in root_set:
                other, related_to = source, target
            else:
                continue
            if other in root_set:
                continue
            result.append(
                {
                    "other": other,
                    "related_to": related_to,
                    "link_type": row["link_type"],
                }
            )
        return result

    @staticmethod
    def _related_memory_rows(
        cr: Any, ctx: Any, root_ids: set[str]
    ) -> list[dict[str, Any]]:
        """Return bounded, permission-safe ``MemoryEntry`` matches.

        Workspace-scoped facts are filtered by change-title keyword match;
        artifact-scoped entries are only considered for visible root ids.
        Superseded entries are history and are excluded. No embedding call is
        made: the selection is deterministic and read-only.
        """
        from django.db.models import Q

        from memory.models import MemoryEntry

        artifact_uuids = [
            parsed
            for parsed in (_as_uuid(aid) for aid in sorted(root_ids))
            if parsed is not None
        ]
        scope_filter = Q(
            scope=MemoryEntry.SCOPE_WORKSPACE,
            workspace_id=cr.workspace_id,
        )
        if artifact_uuids:
            scope_filter |= Q(
                scope=MemoryEntry.SCOPE_ARTIFACT,
                artifact_id__in=artifact_uuids,
            )

        rows = list(
            MemoryEntry.objects.filter(
                tenant_id=ctx.tenant_id, superseded_by__isnull=True
            )
            .filter(scope_filter)
            .values(
                "id",
                "content",
                "scope",
                "artifact_id",
                "confidence",
                "source_event_id",
                "created_at",
            )
            .order_by("-created_at", "id")[:MEMORY_SCAN_LIMIT]
        )

        title = (getattr(cr, "title", "") or "").casefold()
        keywords = [
            token
            for token in re.findall(r"[\w\u00c0-\u024f-]+", title)
            if len(token) >= 3
        ]

        matched: list[tuple[bool, float, float, str, dict[str, Any]]] = []
        for row in rows:
            content = row["content"] or ""
            is_artifact = row["scope"] == MemoryEntry.SCOPE_ARTIFACT
            haystack = content.casefold()
            mentions_title = bool(
                title
                and (
                    title in haystack
                    or any(keyword in haystack for keyword in keywords)
                )
            )
            if not (is_artifact or mentions_title or not title):
                continue
            created_at = row["created_at"]
            created_ts = (
                created_at.timestamp() if created_at is not None else 0.0
            )
            matched.append(
                (
                    not is_artifact,
                    -_as_float(row["confidence"]),
                    -created_ts,
                    str(row["id"]),
                    {
                        "entry_id": str(row["id"]),
                        "content": content[:MEMORY_EXCERPT_CHARS],
                        "scope": row["scope"],
                        "artifact_id": (
                            str(row["artifact_id"])
                            if row["artifact_id"] is not None
                            else None
                        ),
                        "confidence": _as_float(row["confidence"]),
                        "source_event_id": (
                            str(row["source_event_id"])
                            if row["source_event_id"] is not None
                            else None
                        ),
                        "created_at": _iso(created_at),
                    },
                )
            )
        matched.sort(key=lambda entry: entry[:4])
        return [entry[4] for entry in matched[:MAX_RELATED_MEMORY]]

    def _policy_section(self, cr: Any, ctx: Any) -> dict[str, Any]:
        """Return ``policy`` = effective typed values + per-key source (§4.2.6)."""
        from application.change_impact_policy import resolved_policy

        policy = resolved_policy(
            tenant_id=ctx.tenant_id, workspace_id=cr.workspace_id
        )
        return {
            "effective": policy["effective"],
            "source": policy["source"],
        }

    @staticmethod
    def run_dto(run: Any) -> dict[str, Any]:
        """Return the ``impact_run`` read shape (no fabricated policy object).

        Public (not ``_run_dto``): ``change_impact_analyze_service`` returns
        the same run object on the `analyze_impact` response, and a second
        projection would drift from this one (spec §4.6).
        """
        return {
            "id": str(run.id),
            "change_request": str(run.change_request_id),
            "workspace_id": str(run.workspace_id),
            "baseline_id": str(run.baseline_id) if run.baseline_id else None,
            "status": run.status,
            "trigger": run.trigger,
            "algorithm_version": run.algorithm_version,
            "roots_source": run.roots_source,
            "gate_eligible": bool(run.gate_eligible),
            "root_item_ids": list(run.root_item_ids or []),
            "visited_node_ids": list(run.visited_node_ids or []),
            "graph_fingerprint": run.graph_fingerprint,
            "gate_fingerprint": run.gate_fingerprint,
            "affected_items_hash": run.affected_items_hash,
            "catalog_hash": run.catalog_hash,
            "policy_hash": run.policy_hash,
            "node_count": run.node_count,
            "edge_count": run.edge_count,
            "path_count": run.path_count,
            "truncated": bool(run.truncated),
            "truncated_reason": run.truncated_reason,
            "include_semantic": bool(run.include_semantic),
            "forced": bool(run.forced),
            "pinned": bool(run.pinned),
            "llm_used": bool(run.llm_used),
            "llm_provider": run.llm_provider,
            "llm_model": run.llm_model,
            "prompt_version": run.prompt_version,
            "error": run.error,
            "started_at": _iso(run.started_at),
            "finished_at": _iso(run.finished_at),
            "heartbeat_at": _iso(run.heartbeat_at),
            "created_at": _iso(run.created_at),
        }

    # ------------------------------------------------------------------
    # Paging
    # ------------------------------------------------------------------

    @staticmethod
    def _normalise_paging(page: Any, page_size: Any) -> tuple[int, int]:
        """Validate/clamp ``(page, page_size)`` to the documented bounds."""
        try:
            page_int = int(page)
        except (TypeError, ValueError) as exc:
            raise ValidationError("page must be a positive integer") from exc
        try:
            size_int = int(page_size)
        except (TypeError, ValueError) as exc:
            raise ValidationError("page_size must be a positive integer") from exc
        if page_int < 1:
            raise ValidationError("page must be >= 1")
        if size_int < 1:
            raise ValidationError("page_size must be >= 1")
        return page_int, min(size_int, MAX_FINDINGS_PAGE_SIZE)


__all__ = [
    "AUDIT_CACHE_TTL_SECONDS",
    "CONTRACT_VERSION",
    "ChangeRequestImpactContextService",
    "DEFAULT_FINDINGS_PAGE_SIZE",
    "MAX_AFFECTED_ITEMS",
    "MAX_CHAINS_PER_FINDING",
    "MAX_FINDINGS_PAGE_SIZE",
    "WARNING_CODES",
]
