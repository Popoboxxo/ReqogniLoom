"""COMP-AS-021 ChangeImpactAnalyzeService — the manual analysis trigger (S4.9/S5.8).

Spec 2026-11-28 (Change-Artefakt-Wirkketten) §4.6 / plan slices S4.9 ("MCP/REST-
Trigger ``change_request.analyze_impact``") and S5.8 ("Policy als Ceiling"):

*The* one entry point behind ``POST /api/v1/change-requests/{id}/analyze-impact/``
and the MCP twin ``change_request.analyze_impact``. Both transports therefore
share the same role checks, the same clamping, the same rate budget and the
same response contract — parity is structural, not a second implementation
(AC-13).

Design notes (ADR-01, single entry point):

* **The engine owns the walk.** This service resolves the transport-level
  concerns around it — policy ceiling, ``force`` authority, the rate budget, the
  optimistic ``expected_change_set_version`` gate and the response projection —
  and then delegates to :meth:`application.change_impact_engine.ChangeImpactEngine.analyze`.
  It re-implements no traversal, no severity rule and no persistence.
* **Policy is a ceiling** (§4.6, S5.8). The effective policy is resolved once,
  :func:`application.change_impact_policy.clamp_parameters` narrows every call
  parameter to it, and the *clamped request parameters* are reported as
  ``policy.clamped`` plus the ``policy_clamped`` warning. The clamped values
  are what the engine receives, so the run and the response can never disagree.
* **``force`` is approver/admin only** and rate-limited to one forced run per
  change request per hour (spec §4.6, AC-25). An editor asking for ``force`` is
  refused with ``PERMISSION_DENIED`` (403) — there is deliberately no
  editor path.
* **Rate budget is extended, not faked.** ``admin_ops.rate_limits`` resolves
  rates but has no counter of its own; :func:`consume_change_impact_analyze_budget`
  adds the missing workspace dimension on the same cache-backed sliding window
  the existing throttles use. REST and MCP both go through it, so the workspace
  cap holds for both transports; the per-caller pacing is the transport's own
  throttle (REST: ``change_impact_analyze``; MCP: ``mcp_key``).
* **``expected_change_set_version`` compares the change request's optimistic-lock
  counter (``ChangeRequest.version``).** That is the row the caller read when it
  built the request; the change set itself is append-only in practice but the CR
  header is not, so a stale counter means the caller's view is outdated. A
  mismatch answers ``OptimisticLockError`` (409 ``CONFLICT``) with **no run** —
  refusing before the graph walk is the whole point. Documented deviation:
  there is no separate "change-set hash" surface in the v1 wire contract, and a
  second identifier would be a second thing to keep in sync.
* **A completed run generates the impact summary** (spec §4.5 check 6 /
  AC-7). The ``extended`` gate requires ``ChangeRequest.impact_summary`` to
  cite the latest completed run; the ``on_submit`` seam used to be the only
  producer, so a *manual* run left the next ``draft -> submitted`` at
  ``CHANGE_IMPACT_INCOMPLETE(reason="summary")`` forever. The summary is
  generated in this one service (both transports) for a completed run — freshly
  created or idempotently reused — and never for ``failed``/``pending``/
  ``running``. It is deterministic Markdown written via ``QuerySet.update()``,
  so neither the optimistic-lock counter nor a fingerprint moves.
* **Audit ``impact.analyze``** (operation vocabulary already registered in
  ``audit.models``) records the resolved policy, the clamped keys, ``force`` and
  the root source. The MCP handler suppresses this entry and writes the same
  operation through ``write_mcp_audit`` instead (``mcp_audit_handoff``), so the
  MCP audit trail keeps its enrichment and there is still exactly one entry.

leaf_id : COMP-AS-021
req_id  : REQ-216, REQ-L2-PL-010
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from application.base import (
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.change_impact_policy import (
    LLM_ANNOTATION_KEY,
    MAX_DEPTH_KEY,
    MAX_NODES_KEY,
    SEMANTIC_EDGES_KEY,
    clamp_parameters,
    policy_hash,
    resolved_policy,
)
from application.change_request_service import ChangeRequestService

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------

#: Version of the ``analyze_impact`` DTO (same envelope family as
#: ``impact_context``, spec §4.6/§4.7).
CONTRACT_VERSION: int = 1

#: Request parameter name -> policy key, for the ``policy.clamped`` answer.
#: The wire lists the **request parameter** the caller sent (that is the key it
#: can act on), never the internal preference key.
CLAMPED_PARAMETER_NAMES: dict[str, str] = {
    MAX_DEPTH_KEY: "max_depth",
    MAX_NODES_KEY: "max_nodes",
    SEMANTIC_EDGES_KEY: "include_semantic",
    LLM_ANNOTATION_KEY: "include_llm",
}

#: Warning code carried when at least one parameter was clamped (spec §4.7
#: enum; additive only).
WARNING_POLICY_CLAMPED = "policy_clamped"
WARNING_GRAPH_TRUNCATED = "graph_truncated"

#: Roles that may force a fresh run (spec §4.6: "no editor path").
FORCE_ROLES: frozenset[str] = frozenset({"approver", "admin"})

#: ``auth_tenancy`` role names are lowercase; keep the set readable.
_APPROVER_ROLES = tuple(sorted(FORCE_ROLES))


class ChangeImpactAnalyzeService(ServiceBase):
    """Run one manual change-impact analysis and answer the wire DTO."""

    def __init__(
        self,
        *,
        engine: Any | None = None,
        change_request_service: ChangeRequestService | None = None,
    ) -> None:
        # Lazy default: importing the engine pulls the whole graph/traceability
        # stack, and the transport module that imports this service is loaded
        # during URL assembly.
        self._engine = engine
        self._change_requests = change_request_service or ChangeRequestService()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def analyze(
        self,
        cr_id: UUID,
        ctx: Any,
        *,
        workspace_id: UUID | None = None,
        root_item_ids: list[Any] | None = None,
        max_depth: int | None = None,
        max_nodes: int | None = None,
        include_semantic: bool | None = None,
        include_llm: bool | None = None,
        force: bool = False,
        expected_change_set_version: int | None = None,
        async_requested: bool = False,
    ) -> dict[str, Any]:
        """Trigger (or reuse) one manual analysis run.

        Args:
            cr_id: Change Request to analyse.
            ctx: Authenticated caller; write authority in the CR's workspace is
                required (Editor+).
            workspace_id: Workspace the caller addressed, when the transport
                knows it (MCP declares it required). A mismatch with the CR's
                own workspace answers ``NotFoundError`` — never a wider scope.
            root_item_ids: Explicit artifact roots (a ``draft`` pre-analysis).
                ``None`` uses the change set.
            max_depth: Requested traversal depth (ceiling-clamped).
            max_nodes: Requested node cap (ceiling-clamped).
            include_semantic: Requested semantic-edge opt-in; only if policy.
            include_llm: Requested advisory LLM annotation; only if policy.
            force: Create a new run even when an identical one exists. Approver
                or admin only, at most once per CR per hour.
            expected_change_set_version: Last-seen ``ChangeRequest.version``. A
                stale value answers 409 ``CONFLICT`` and starts no run.
            async_requested: Dispatch the run to a Celery worker and answer the
                ``pending`` run instead of walking the graph on this thread
                (plan S4.8). Independent of the automatic size heuristic — a
                workspace larger than the effective ``max_nodes`` ceiling is
                dispatched asynchronously even when this is ``False``.

        Returns:
            ``{run, findings, policy, warnings, summary, contract_version}`` —
            see the module docstring and the plan's §4.6 contract. ``summary``
            reports only ``{present, summary_run_id}`` (the Markdown itself is
            the gate artefact read through ``impact_context``). For an
            asynchronously dispatched run ``run.status`` is ``pending``, the
            findings list is empty (the worker writes them) and the additive
            ``async`` key names the dispatched run.

        Raises:
            NotFoundError: Unknown CR, foreign workspace, or no membership.
            PermissionDeniedError: Viewer-only caller, or ``force`` without an
                approver/admin role.
            ValidationError: Malformed parameter, or the CR is not analysable.
            OptimisticLockError: ``expected_change_set_version`` is stale.
            ChangeImpactRateLimitedError: The workspace/day or forced-run
                budget is exhausted.
        """
        self._set_tenant_context(ctx)

        cr = self._load_change_request(cr_id, ctx, workspace_id=workspace_id)
        roles = self._workspace_roles(cr, ctx)
        self._assert_workspace_write(roles)
        if force and not (FORCE_ROLES & set(roles)):
            raise PermissionDeniedError(
                "Permission denied: 'force' requires the approver or admin role "
                f"in the change request's workspace, user has {list(roles)}"
            )

        self._assert_expected_version(cr, expected_change_set_version)

        policy = resolved_policy(
            tenant_id=ctx.tenant_id, workspace_id=cr.workspace_id
        )
        effective = policy["effective"]
        parameters, clamped = clamp_parameters(
            effective=effective,
            max_depth=max_depth,
            max_nodes=max_nodes,
            include_semantic=include_semantic,
            include_llm=include_llm,
        )
        clamped_parameters = sorted(
            CLAMPED_PARAMETER_NAMES.get(key, key) for key in clamped
        )

        warnings: list[dict[str, Any]] = []
        if clamped_parameters:
            warnings.append(
                {
                    "code": WARNING_POLICY_CLAMPED,
                    "detail": (
                        "The workspace policy is a ceiling; narrowed: "
                        + ", ".join(clamped_parameters)
                    ),
                }
            )

        # Budget is consumed before the graph walk: the walk is the expensive
        # part, and a refused run must not be retried for free.
        from admin_ops.rate_limits import (
            AnalyzeBudgetExceeded,
            consume_change_impact_analyze_budget,
        )

        try:
            consume_change_impact_analyze_budget(
                tenant_id=ctx.tenant_id,
                workspace_id=cr.workspace_id,
                force_cr_id=cr.id if force else None,
            )
        except AnalyzeBudgetExceeded as exc:
            from application.base import ChangeImpactRateLimitedError

            raise ChangeImpactRateLimitedError(
                str(exc),
                details={
                    "scope": exc.scope,
                    "dimension": exc.dimension,
                    "limit": exc.limit,
                    "window_seconds": exc.window_seconds,
                    "retry_after": int(exc.retry_after),
                },
            ) from exc

        # S4.8: above the effective node ceiling (or on an explicit
        # ``async=true``) the walk belongs on a worker — the transport answers
        # the ``pending`` placeholder and the caller polls the run. Small runs
        # keep the synchronous path unchanged.
        from application.change_impact_dispatch import (
            dispatch_async_run,
            should_run_async,
        )

        if should_run_async(
            cr=cr, effective=effective, async_requested=async_requested
        ):
            pending = dispatch_async_run(
                cr,
                ctx,
                trigger="manual",
                parameters=parameters,
                root_item_ids=root_item_ids,
                force=force,
            )
            self._audit(
                ctx=ctx,
                operation="impact.analyze",
                entity_type="ChangeRequest",
                entity_id=cr.id,
                details={
                    "run_id": str(pending.id),
                    "workspace_id": str(cr.workspace_id),
                    "trigger": pending.trigger,
                    "roots_source": pending.roots_source,
                    "root_item_ids": list(pending.root_item_ids or []),
                    "force": bool(force),
                    "policy": dict(effective),
                    "policy_hash": policy_hash(effective),
                    "clamped": clamped_parameters,
                    "truncated": False,
                    "summary_run_id": None,
                    "async": True,
                },
            )
            return {
                "run": _run_dto(pending),
                "findings": [],
                "policy": {
                    "effective": dict(effective),
                    "source": dict(policy["source"]),
                    "clamped": clamped_parameters,
                },
                "warnings": warnings,
                "summary": {"present": False, "summary_run_id": None},
                # Additive: tells a client why the run is `pending` and where to
                # poll, without changing the run shape it already parses.
                "async": {"dispatched": True, "run_id": str(pending.id)},
                "contract_version": CONTRACT_VERSION,
            }

        run = self._get_engine().analyze(
            cr.id,
            ctx,
            root_item_ids=root_item_ids,
            max_depth=parameters[MAX_DEPTH_KEY],
            max_nodes=parameters[MAX_NODES_KEY],
            include_semantic=parameters[SEMANTIC_EDGES_KEY],
            include_llm=parameters[LLM_ANNOTATION_KEY],
            force=force,
            trigger="manual",
        )

        # Spec §4.5 check 6 / AC-7: the `extended` gate requires
        # ``impact_summary`` to cite the latest *completed* run. Only the
        # `on_submit` seam used to generate it, so a manual run left the
        # change request permanently at ``CHANGE_IMPACT_INCOMPLETE
        # (reason="summary")``. Generating it here — in the one service both
        # transports call — makes a manual run gate-ready, and is idempotent
        # for a reused completed run (the text is deterministic; the write is a
        # ``QuerySet.update()``, so no version bump and no fingerprint change).
        summary_text = ""
        summary_run_id: UUID | None = None
        if run.status == "completed":
            # The run is already completed and persisted: a summary failure
            # (LLM adapter, persistence) must not turn it into a client error.
            # Fall back to an empty summary and keep the run a success.
            try:
                from application.change_impact_summary import generate_summary

                summary_text = generate_summary(cr.id, ctx=ctx, run_id=run.id)
                summary_run_id = run.id
            except Exception:  # pragma: no cover - defensive; never fail a finished run
                logger.warning(
                    "change_impact_analyze: impact summary generation failed",
                    exc_info=True,
                )

        warnings: list[dict[str, Any]] = []
        if clamped_parameters:
            warnings.append(
                {
                    "code": WARNING_POLICY_CLAMPED,
                    "detail": (
                        "The workspace policy is a ceiling; narrowed: "
                        + ", ".join(clamped_parameters)
                    ),
                }
            )
        if run.truncated:
            warnings.append(
                {
                    "code": WARNING_GRAPH_TRUNCATED,
                    "detail": run.truncated_reason or "",
                }
            )

        self._audit(
            ctx=ctx,
            operation="impact.analyze",
            entity_type="ChangeRequest",
            entity_id=cr.id,
            details={
                "run_id": str(run.id),
                "workspace_id": str(cr.workspace_id),
                "trigger": run.trigger,
                "roots_source": run.roots_source,
                "root_item_ids": list(run.root_item_ids or []),
                "force": bool(force),
                "policy": dict(effective),
                "policy_hash": policy_hash(effective),
                "clamped": clamped_parameters,
                "truncated": bool(run.truncated),
                "summary_run_id": (
                    str(summary_run_id) if summary_run_id is not None else None
                ),
            },
        )

        return {
            "run": _run_dto(run),
            "findings": _finding_dtos(run),
            "policy": {
                "effective": dict(effective),
                "source": dict(policy["source"]),
                "clamped": clamped_parameters,
            },
            "warnings": warnings,
            # Additive (contract_version stays 1): whether the gate's summary
            # precondition is now satisfied, without shipping the Markdown —
            # the approver reads it through `impact_context`
            # (``impact_summary``), and a per-analyze copy would be a second,
            # trivially divergent representation of the same aggregate.
            "summary": {
                "present": bool(summary_text.strip()),
                "summary_run_id": (
                    str(summary_run_id) if summary_run_id is not None else None
                ),
            },
            "contract_version": CONTRACT_VERSION,
        }

    # ------------------------------------------------------------------
    # Guards
    # ------------------------------------------------------------------

    def _load_change_request(
        self, cr_id: UUID, ctx: Any, *, workspace_id: UUID | None
    ) -> Any:
        """Load the CR tenant-scoped, translating a bad id into 404."""
        try:
            cr = self._change_requests.get_change_request(cr_id, ctx)
        except (NotFoundError, ValueError) as exc:
            raise NotFoundError(f"ChangeRequest {cr_id} not found") from exc

        from auth_tenancy.resource_scope import workspace_fence_denial

        # The addressed workspace (MCP declares it required) must be the CR's
        # own: anything else is indistinguishable from "no such CR".
        if workspace_id is not None and str(workspace_id) != str(cr.workspace_id):
            raise NotFoundError(f"ChangeRequest {cr_id} not found")
        if (
            workspace_fence_denial(
                getattr(ctx, "api_key_workspace_ids", ()), cr.workspace_id
            )
            is not None
        ):
            raise NotFoundError(f"ChangeRequest {cr_id} not found")
        return cr

    @staticmethod
    def _workspace_roles(cr: Any, ctx: Any) -> tuple[str, ...]:
        """Return the caller's active roles in the CR's workspace.

        ``ctx.active_roles`` is transport-resolved and may be a tenant-wide
        union (REST) or narrowed to the addressed workspace (MCP); resolving
        per workspace here is what makes both transports answer the same.
        """
        from auth_tenancy.services.authorization import AuthorizationService

        roles = AuthorizationService().active_roles_for(
            user_id=ctx.user_id, workspace_id=cr.workspace_id
        )
        if not roles:
            # No membership = no existence (spec §4.7 item fence).
            raise NotFoundError(f"ChangeRequest {cr.id} not found")
        return tuple(roles)

    @staticmethod
    def _assert_workspace_write(roles: tuple[str, ...]) -> None:
        """Require WRITE authority in the CR's workspace (Editor+)."""
        from auth_tenancy.services.authorization import (
            AuthorizationService,
            Operation,
        )

        decision = AuthorizationService().decide_access(roles, Operation.WRITE)
        if not decision.allow:
            raise PermissionDeniedError(
                "Permission denied: starting a change-impact analysis requires "
                f"at least the 'editor' role in the CR's workspace, user has "
                f"{list(roles)}"
            )

    @staticmethod
    def _assert_expected_version(cr: Any, expected: int | None) -> None:
        """Refuse a stale ``expected_change_set_version`` before any run."""
        if expected is None:
            return
        if isinstance(expected, bool) or not isinstance(expected, int):
            raise ValidationError(
                "expected_change_set_version must be an integer"
            )
        if expected != cr.version:
            raise OptimisticLockError(
                "The change request changed since it was read: "
                f"expected version {expected}, current version {cr.version}. "
                "Re-read the change request and retry."
            )

    def _get_engine(self) -> Any:
        """Return the injected engine or build the default one lazily."""
        if self._engine is None:
            from application.change_impact_engine import ChangeImpactEngine

            self._engine = ChangeImpactEngine()
        return self._engine


# ---------------------------------------------------------------------------
# Response projection
# ---------------------------------------------------------------------------


def _run_dto(run: Any) -> dict[str, Any]:
    """Return the shared run read shape (one contract for context + analyze)."""
    from application.change_request_impact_context_service import (
        ChangeRequestImpactContextService,
    )

    return ChangeRequestImpactContextService.run_dto(run)


def _finding_dtos(run: Any) -> list[dict[str, Any]]:
    """Return the compact findings list in the deterministic read order."""
    findings = run.findings.prefetch_related("chains").order_by(
        "-weight", "artifact_id"
    )
    return [
        {
            "artifact_id": str(finding.artifact_id),
            "entity_type": finding.entity_type,
            "hop_distance": finding.hop_distance,
            "weight": float(finding.weight),
            "severity": finding.severity,
            "origin": finding.origin,
            "via_link_types": list(finding.via_link_types or []),
            "disposition": finding.disposition,
            "gate_open": bool(finding.gate_open),
        }
        for finding in findings
    ]


__all__ = [
    "CLAMPED_PARAMETER_NAMES",
    "CONTRACT_VERSION",
    "ChangeImpactAnalyzeService",
    "FORCE_ROLES",
    "WARNING_GRAPH_TRUNCATED",
    "WARNING_POLICY_CLAMPED",
]
