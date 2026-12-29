"""AWMS engine — dry-run/apply/rollback over declarative migration plans.

Attribut v3 WS7 (#940, spec ``docs/se/attribut/attribut-migrationssystematik.md``
§3–§7, §9–§10). This is the Layer-2 facade and engine: REST views, MCP handlers
and the ``attribute_migrate`` management command all call it (ADR-01), and it is
the only place that touches ``Artifact.custom_fields`` / model fields for a
migration.

Execution model
---------------
* **dry_run is the default** (spec §3): every operation is planned against the
  real rows, the report is identical to an ``apply`` report, but no artifact,
  definition or snapshot row is written. Only the *run* row is recorded (mode
  ``dry_run``, status ``planned``), so previews are auditable history.
* **apply** snapshots every touched artifact before writing
  (:class:`~persistence.models.AttributeMigrationSnapshot`) **and every touched
  attribute definition** (:class:`~persistence.models.AttributeDefinitionSnapshot`,
  #1082) and writes one ``AuditEntry`` per changed artifact (spec §6, op
  ``attribute_migration.apply``).
* **rollback** restores artifacts *and* definitions from a run's snapshots and
  audits each restore (op ``attribute_migration.rollback``). A changed target
  with no before-image is reported as ``partially_rolled_back`` with the op
  named — "reports success, changed nothing" is not a reachable state.

Scope honesty
-------------
``ad_global_definition`` is the tenant-wide preset catalog: it has no
``workspace_id`` and one row per ``(tenant, item_type, preset)``, and a global
edit propagates to every on-default workspace row of that preset. ``scope\
.workspace`` therefore bounds *value* ops only. A report never leaves that
implicit (issue #1083): ``target_scope`` on the run, on every step and on every
change sample says which of the two a change reaches, and an ``apply`` of a
workspace-scoped plan that contains definition ops is refused unless the plan
sets ``options.allow_tenant_global_definition_ops``.

Safety
------
* Each artifact write is guarded by its optimistic-lock ``version``: a
  concurrent modification raises a conflict for that row instead of overwriting
  it (spec §6).
* ``abort_on_error`` stops at the first failed row; otherwise the run finishes
  and reports ``partial``. Partial changes remain and are exactly why the
  snapshot exists.
* ``only_if`` conditions and ``expression`` values use safe, closed evaluators —
  never ``eval`` (spec §4).
* The plan hash is stored on the run; applying a *different* plan under an
  already-applied ``plan_id`` is refused (spec §6).
"""
from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

from django.core.exceptions import FieldDoesNotExist
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from application.attribute_definition_service import (
    AttributeDefinitionService,
    revalidate_rule_attribute_changes,
    rule_relevant_attribute_changes,
)
from application.attribute_migration_helpers import (  # noqa: F401 - facade re-export shim
    _ARTIFACT_ACTOR_FIELDS,
    _EMPTY,
    _INTERNAL_FAILURE_MESSAGE,
    _ITEM_MODEL_CANDIDATES,
    _PARTIALLY_ROLLED_BACK,
    _REMOVE,
    _ROLLED_BACK,
    _RUN_APPLY,
    _RUN_DRY_RUN,
    _SAMPLE_FIELD_PREFIX_DEFINITION,
    _STATUS_CHANGED,
    _STATUS_FAILED,
    _STATUS_SKIPPED,
    _STATUS_UNCHANGED,
    _UNSET,
    ExpressionRenderer,
    RunContext,
    StepContext,
    _ArtifactBatch,
    _facts,
    _is_blank,
    _json_safe,
    _SafeFormat,
    _Sentinel,
    _StepAbort,
)
from application.base import ServiceBase
from attribute_definitions.migration_plan import (
    DEFINITION_OPS,
    MAX_SAMPLES,
    MOVE,
    NON_WRITING_OPS,
    OP_BACKFILL_VALUE,
    OP_DEFINE_ATTRIBUTE,
    OP_DEPRECATE_ATTRIBUTE,
    OP_DERIVE_VALUE,
    OP_DROP_ATTRIBUTE,
    OP_EXPORT_SCOPE,
    OP_IMPORT_SCOPE,
    OP_MAP_VALUE,
    OP_MERGE_ATTRIBUTE,
    OP_MIGRATE_VALUE,
    OP_RENAME_ATTRIBUTE,
    OP_REQUEUE_DEFINITION,
    OP_RETYPE_ATTRIBUTE,
    OP_SPLIT_ATTRIBUTE,
    OP_VERIFY,
    REF_CUSTOM_FIELD,
    SCOPE_REF_PRESET,
    SCOPE_REF_WORKSPACE,
    STRATEGY_CONSTANT,
    STRATEGY_DERIVE_FROM_LINK,
    STRATEGY_EXPRESSION,
    STRATEGY_SEQUENCE,
    TARGET_SCOPE_READ,
    TARGET_SCOPE_TENANT,
    TARGET_SCOPE_WORKSPACE,
    VALUE_OPS,
    MigrationPlanError,
    evaluate_condition,
    normalize_plan,
    parse_verify_assertion,
    plan_hash,
)
from attribute_definitions.migration_transforms import (
    APPLIED,
    DEFAULT_REGISTRY,
    FAILED,
    SKIPPED,
    TransformContext,
    TransformOutcome,
    TransformRegistry,
)
from attribute_definitions.schema import (
    PRESETS,
    AttributeSchemaError,
    normalize_attribute,
    stored_attributes,
)
from audit.models import AuditEntry
from auth_tenancy.context import AuthContext
from persistence.errors import NotFoundError, PermissionDeniedError
from persistence.models import Artifact

logger = logging.getLogger(__name__)

# Pure value helpers, sentinels, status constants and the immutable
# RunContext/StepContext objects live in ``attribute_migration_helpers``
# and are re-exported above so the facade's import surface is unchanged.


class AttributeMigrationNotFound(NotFoundError):
    """No migration run with the given id in the active tenant."""


class AttributeMigrationConflict(ValueError):
    """A plan with the same id was already applied with a different hash."""


class AttributeMigrationService(ServiceBase):
    """Plan, preview, apply and roll back declarative value migrations."""

    def __init__(
        self,
        *,
        registry: TransformRegistry | None = None,
        definitions: AttributeDefinitionService | None = None,
    ) -> None:
        self._registry = registry or DEFAULT_REGISTRY
        self._definitions = definitions or AttributeDefinitionService()
        #: Per-run toggle from ``plan["options"]["audit"]`` (spec §3): when
        #: false the per-artifact ``AuditEntry`` is suppressed. ``_execute``
        #: sets it for the plan it runs; the default keeps a direct helper call
        #: safe. Every call site constructs a fresh service instance (no
        #: long-lived sharing), so this per-run state cannot leak across plans.
        self._audit_artifacts = True

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def validate_plan(self, payload: Any) -> dict[str, Any]:
        """Validate *payload* and return ``{plan, plan_hash}`` (no DB access).

        Deliberately permission-free: it is a pure schema check, matching the
        spec's "plan lesend für alle" MCP reading. Every method that touches
        data asserts ``admin``.
        """
        normalized = normalize_plan(payload)
        return {"plan": normalized, "plan_hash": plan_hash(normalized)}

    def dry_run(self, ctx: AuthContext, payload: Any) -> dict[str, Any]:
        """Plan-only execution: full report, no artifact/definition writes."""
        ServiceBase._assert_permission(ctx, "admin")
        self._set_tenant_context(ctx)
        normalized = normalize_plan(payload)
        return self._execute(ctx, normalized, write=False)

    def apply(self, ctx: AuthContext, payload: Any) -> dict[str, Any]:
        """Execute a plan for real (snapshots + writes + per-artifact audit)."""
        ServiceBase._assert_permission(ctx, "admin")
        self._set_tenant_context(ctx)
        normalized = normalize_plan(payload)
        # `apply` is the explicit destructive entry point; the document's own
        # ``mode`` must not silently downgrade it to a preview. A plan whose
        # mode is dry_run executed through this method still runs for real —
        # callers that want a preview use ``dry_run``.
        if normalized["mode"] != _RUN_APPLY:
            normalized = {**normalized, "mode": _RUN_APPLY}
        return self._execute(ctx, normalized, write=True)

    def rollback(self, ctx: AuthContext, run_id: Any) -> dict[str, Any]:
        """Restore every artifact **and definition** a run touched (#1082).

        Restores both snapshot tables: artifact value changes from
        :class:`~persistence.models.AttributeMigrationSnapshot` and
        attribute-definition changes from
        :class:`~persistence.models.AttributeDefinitionSnapshot` — the latter
        is what makes ``define_attribute``/``drop_attribute``/``import_scope``
        genuinely reversible instead of reporting success over a surviving
        change.

        The status is never ``rolled_back`` while something stayed changed: a
        target the run report lists as changed but for which no before-image
        exists (a run applied before definition snapshots existed, or a target
        row deleted in the meantime) is named in ``not_reverted`` and the run
        ends ``partially_rolled_back``.
        """
        ServiceBase._assert_permission(ctx, "admin")
        self._set_tenant_context(ctx)
        run = self._get_run(run_id)
        if run.mode != _RUN_APPLY:
            raise MigrationPlanError(
                [f"run {run.id} is a dry run and has nothing to roll back"]
            )
        if run.status in (_ROLLED_BACK, _PARTIALLY_ROLLED_BACK):
            from persistence.models import (
                AttributeDefinitionSnapshot,
                AttributeMigrationSnapshot,
            )

            # Recompute rather than answering a flat "nothing left to do": a
            # previous *partial* rollback still owes the caller the list of what
            # it could not revert, and that list is derivable from the run's
            # own report plus its surviving snapshots.
            not_reverted: list[dict[str, Any]] = []
            if run.status == _PARTIALLY_ROLLED_BACK:
                not_reverted = self._not_reverted(
                    run,
                    artifact_ids={
                        str(row.artifact_id)
                        for row in AttributeMigrationSnapshot.objects.filter(run=run)
                    },
                    definition_keys={
                        row.target_key
                        for row in AttributeDefinitionSnapshot.objects.filter(run=run)
                    },
                )
            return {
                "run_id": str(run.id),
                "status": run.status,
                "restored": 0,
                "restored_artifacts": 0,
                "restored_definitions": 0,
                "not_reverted": not_reverted,
                "samples": [],
                "message": "run is already rolled back",
            }

        from persistence.models import (
            AttributeDefinitionSnapshot,
            AttributeMigrationSnapshot,
        )

        snapshots = list(
            AttributeMigrationSnapshot.objects.filter(run=run).order_by("artifact_id")
        )
        definition_snapshots = list(
            AttributeDefinitionSnapshot.objects.filter(run=run).order_by("target_key")
        )
        # Global first: restoring the tenant-wide default re-propagates it into
        # every on-default workspace row, so the per-workspace restores that
        # follow only have to fix the rows propagation cannot touch (the
        # customized ones). The other order would write a pre-run *workspace*
        # image on top of an already-restored global one.
        definition_snapshots.sort(key=lambda row: row.target_kind != "global")

        restored_artifacts = 0
        restored_definitions = 0
        samples: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        with transaction.atomic():
            for snapshot in snapshots:
                try:
                    restored = self._restore_snapshot(ctx, snapshot)
                except Exception:  # noqa: BLE001 — one target must not kill the rest
                    logger.exception(
                        "AttributeMigration: rollback failed for artifact %s",
                        snapshot.artifact_id,
                    )
                    restored = False
                    failed.append(
                        {
                            "target": str(snapshot.artifact_id),
                            "kind": "artifact",
                            "reason": _INTERNAL_FAILURE_MESSAGE,
                        }
                    )
                if restored:
                    restored_artifacts += 1
                if len(samples) < MAX_SAMPLES:
                    samples.append(
                        {
                            "artifact_id": str(snapshot.artifact_id),
                            "target_scope": TARGET_SCOPE_WORKSPACE,
                            "restored": restored,
                            "fields": sorted(snapshot.model_fields or {}),
                        }
                    )
            for snapshot in definition_snapshots:
                try:
                    restored = self._restore_definition_snapshot(ctx, snapshot)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "AttributeMigration: rollback failed for definition %s",
                        snapshot.target_key,
                    )
                    restored = False
                    failed.append(
                        {
                            "target": snapshot.target_key,
                            "kind": snapshot.target_kind,
                            "reason": _INTERNAL_FAILURE_MESSAGE,
                        }
                    )
                if restored:
                    restored_definitions += 1
                if len(samples) < MAX_SAMPLES:
                    samples.append(
                        {
                            "target": snapshot.target_key,
                            "target_scope": TARGET_SCOPE_TENANT,
                            "restored": restored,
                            "item_type": snapshot.item_type,
                            "preset": snapshot.preset,
                        }
                    )
            restored = restored_artifacts + restored_definitions
            not_reverted = self._not_reverted(
                run,
                artifact_ids={str(row.artifact_id) for row in snapshots},
                definition_keys={row.target_key for row in definition_snapshots},
            )
            not_reverted.extend(failed)
            if not_reverted:
                status = _PARTIALLY_ROLLED_BACK
            else:
                status = _ROLLED_BACK
            run.status = status
            run.finished_at = timezone.now()
            run.counts = {**dict(run.counts or {}), "restored": restored}
            run.save(
                update_fields=[
                    "status",
                    "finished_at",
                    "counts",
                    "modified_at",
                    "version",
                ]
            )
            self._audit(
                ctx,
                operation=AuditEntry.OP_ATTRIBUTE_MIGRATION_ROLLBACK,
                entity_type="AttributeMigrationRun",
                entity_id=run.id,
                details={
                    "restored": restored,
                    "restored_artifacts": restored_artifacts,
                    "restored_definitions": restored_definitions,
                    "not_reverted": len(not_reverted),
                    "plan_id": run.plan_id,
                },
            )
        return {
            "run_id": str(run.id),
            "status": status,
            "restored": restored,
            "restored_artifacts": restored_artifacts,
            "restored_definitions": restored_definitions,
            "not_reverted": not_reverted,
            "samples": samples,
        }

    @staticmethod
    def _not_reverted(
        run: Any,
        *,
        artifact_ids: set[str],
        definition_keys: set[str],
    ) -> list[dict[str, Any]]:
        """Name the run's changed targets that no snapshot covers (#1082).

        The run's own report is the list of what it claims to have changed, so
        comparing it against the snapshots that exist is the exact difference
        between "everything is back" and "this is only partly back" — no
        counter to drift out of sync with reality.

        Sample lists are capped at :data:`MAX_SAMPLES`, so a step whose change
        list was truncated is reported as one unresolvable entry rather than
        silently counted as covered.
        """
        report = dict(run.report_json or {})
        steps = report.get("steps") or []
        findings: list[dict[str, Any]] = []
        for step in steps:
            if not isinstance(step, dict):
                continue
            if step.get("op") in NON_WRITING_OPS:
                # ``export_scope``/``verify`` report an intent, not a write —
                # there is nothing to roll back and no before-image to miss.
                continue
            changed = int((step.get("counts") or {}).get("changed", 0) or 0)
            if changed <= 0:
                continue
            samples = [
                sample
                for sample in (step.get("changes") or [])
                if isinstance(sample, dict)
            ]
            # Only a ``changed`` sample is a target a snapshot must cover; a
            # ``skipped``/``unchanged`` one is the report saying "nothing was
            # written here" and must never be counted as an unreverted change.
            changed_samples = [
                sample
                for sample in samples
                if sample.get("status") == _STATUS_CHANGED
            ]
            if len(changed_samples) != changed or len(samples) >= MAX_SAMPLES:
                findings.append(
                    {
                        "step": step.get("index"),
                        "op": step.get("op"),
                        "reason": (
                            "change list does not account for every reported "
                            "change (truncated at MAX_SAMPLES); coverage of "
                            "this step cannot be proven"
                        ),
                        "changed": changed,
                        "reported": len(changed_samples),
                    }
                )
                continue
            for sample in changed_samples:
                field = str(sample.get("field") or "")
                if field.startswith(_SAMPLE_FIELD_PREFIX_DEFINITION):
                    key = str(sample.get("definition_target") or "")
                    covered = key in definition_keys
                    kind = "definition"
                else:
                    key = str(sample.get("artifact_id") or "")
                    covered = key in artifact_ids
                    kind = "artifact"
                if covered:
                    continue
                findings.append(
                    {
                        "step": step.get("index"),
                        "op": step.get("op"),
                        "kind": kind,
                        "field": field,
                        "target": key,
                        "reason": "no before-image snapshot for this changed target",
                    }
                )
        # A run that reported changes but for which nothing at all could be
        # checked (empty report, e.g. written by a pre-#1082 build) still must
        # not read as a clean rollback.
        if not findings and not steps and int((run.counts or {}).get("changed", 0) or 0):
            findings.append(
                {
                    "reason": "run report is empty; changed targets cannot be verified",
                    "changed": int((run.counts or {}).get("changed", 0) or 0),
                }
            )
        return findings

    def list_runs(
        self,
        ctx: AuthContext,
        *,
        plan_id: str | None = None,
        mode: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List runs of the active tenant, newest first."""
        ServiceBase._assert_permission(ctx, "admin")
        self._set_tenant_context(ctx)
        from persistence.models import AttributeMigrationRun

        qs = AttributeMigrationRun.objects.all()
        if plan_id:
            qs = qs.filter(plan_id=plan_id)
        if mode:
            qs = qs.filter(mode=mode)
        if status:
            qs = qs.filter(status=status)
        capped = max(1, min(int(limit), 200))
        return [self._run_payload(run) for run in qs.order_by("-started_at")[:capped]]

    def get_run(self, ctx: AuthContext, run_id: Any) -> dict[str, Any]:
        """Return one run, including its stored report."""
        ServiceBase._assert_permission(ctx, "admin")
        self._set_tenant_context(ctx)
        return self._run_payload(self._get_run(run_id))

    # ------------------------------------------------------------------
    # Run plumbing
    # ------------------------------------------------------------------

    @staticmethod
    def _run_payload(run: Any) -> dict[str, Any]:
        return {
            "id": str(run.id),
            "plan_id": run.plan_id,
            "plan_hash": run.plan_hash,
            "mode": run.mode,
            "status": run.status,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "actor_type": run.actor_type,
            "actor_label": run.actor_label,
            "counts": dict(run.counts or {}),
            "snapshot_reference": list(run.snapshot_reference or []),
            "report": dict(run.report_json or {}),
        }

    def _get_run(self, run_id: Any) -> Any:
        from persistence.models import AttributeMigrationRun

        try:
            identifier = UUID(str(run_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise AttributeMigrationNotFound(f"run {run_id!r} not found") from exc
        run = AttributeMigrationRun.objects.filter(id=identifier).first()
        if run is None:
            raise AttributeMigrationNotFound(f"run {run_id} not found")
        return run

    def _execute(
        self, ctx: AuthContext, plan: dict[str, Any], *, write: bool
    ) -> dict[str, Any]:
        from persistence.models import AttributeMigrationRun

        scope = plan["scope"]
        self._assert_same_tenant(ctx, scope)
        item_type = scope["item_type"]
        if item_type not in _ITEM_MODEL_CANDIDATES:
            raise MigrationPlanError([f"item_type {item_type!r} has no resolvable model"])
        workspaces = self._resolve_workspaces(scope)
        digest = plan_hash(plan)
        scope_effect = self._scope_effect(plan, workspaces)

        if write:
            self._assert_no_hash_conflict(plan["id"], digest)
            self._assert_scope_honest(plan, scope_effect)

        mode = _RUN_APPLY if write else _RUN_DRY_RUN
        run = AttributeMigrationRun.objects.create(
            tenant_id=ctx.tenant_id,
            plan_id=plan["id"],
            plan_hash=digest,
            mode=mode,
            status="planned",
            started_at=timezone.now(),
            actor_type=getattr(ctx, "actor_type", "user") or "user",
            actor_label=getattr(ctx, "agent_label", "") or "",
            snapshot_reference=[],
        )
        self._audit(
            ctx,
            operation=AuditEntry.OP_CREATE,
            entity_type="AttributeMigrationRun",
            entity_id=run.id,
            details={"plan_id": plan["id"], "mode": mode},
        )

        steps: list[dict[str, Any]] = []
        snapshot_ids: list[str] = []
        abort = bool(plan["options"].get("abort_on_error", True))
        # Consume the ``audit`` plan option (WS6/WS7 review #939/#940
        # Medium/Low 4): the run's own create/rollback entries are always
        # written; this only controls the per-changed-artifact ``AuditEntry``.
        run_context = RunContext(
            write=write,
            audit_artifacts=bool(plan["options"].get("audit", True)),
            snapshot_ids=snapshot_ids,
        )
        # Compatibility mirror for legacy private callers of ``_persist``;
        # the authoritative per-run state is the immutable ``run_context``.
        self._audit_artifacts = run_context.audit_artifacts
        try:
            for index, step in enumerate(plan["steps"]):
                if step["op"] == OP_VERIFY:
                    outcome = self._step_verify(step, steps)
                else:
                    step_context = StepContext(
                        ctx=ctx,
                        run=run,
                        plan=plan,
                        item_type=item_type,
                        workspaces=workspaces,
                        run_context=run_context,
                    )
                    outcome = self._execute_step(step, step_context)
                step_scope = self._step_target_scope(plan, step["op"])
                outcome["index"] = index
                outcome["op"] = step["op"]
                outcome["target_scope"] = step_scope
                for sample in outcome["changes"]:
                    sample["target_scope"] = step_scope
                steps.append(outcome)
                if outcome["counts"]["failed"] and abort:
                    raise _StepAbort(
                        f"step {index} ({step['op']}) had "
                        f"{outcome['counts']['failed']} failure(s)"
                    )
            status = self._status_for(
                steps,
                write=write,
                abort=abort,
                workspaces_selected=scope_effect["workspaces_selected"],
            )
        except _StepAbort as exc:
            status = "failed"
            logger.warning("AWMS run %s aborted: %s", run.id, exc.message)
        except Exception:
            # Mask the real error with the finally-status update would hide it;
            # record a failed run and re-raise so the caller sees the cause.
            status = "failed"
            raise
        finally:
            summary = self._summary(steps)
            report = {
                "plan_id": plan["id"],
                "plan_hash": digest,
                "mode": mode,
                "status": status,
                "scope": scope,
                # Issue #1083: how far this run reaches. A reader must never
                # have to infer "3 presets" == "3 presets x every workspace"
                # from the counts — the report says it outright.
                "target_scope": scope_effect["target_scope"],
                "scope_effect": scope_effect,
                "steps": steps,
                "summary": summary,
            }
            # #1146: a zero-match apply gets an explicit diagnostic instead of
            # an ``applied`` status with matched:0.
            message = self._empty_selection_message(scope_effect, write=write)
            if message is not None:
                report["message"] = message
            run.status = status
            run.finished_at = timezone.now()
            run.counts = {**summary, "target_scope": scope_effect["target_scope"]}
            run.report_json = report
            run.snapshot_reference = snapshot_ids
            run.save(
                update_fields=[
                    "status",
                    "finished_at",
                    "counts",
                    "report_json",
                    "snapshot_reference",
                    "modified_at",
                    "version",
                ]
            )
            report["run_id"] = str(run.id)
        return report

    def _scope_effect(
        self, plan: dict[str, Any], workspaces: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Describe how far the plan's steps reach, in the report's own words.

        Issue #1083. The honest answer has three parts, and the old report had
        none of them:

        * ``ad_global_definition`` is keyed by ``(tenant, item_type, preset)``
          with no ``workspace_id``, and a global edit propagates into every
          on-default workspace row of that preset. A definition op therefore
          reaches the WHOLE TENANT, whatever ``scope.workspace`` says.
        * value ops are bounded by the resolved ``scope.workspace``.
        * ``workspaces_in_tenant`` is the number the dry-run's ``matched: 3``
          was silently multiplying by.
        """
        from persistence.models import Workspace

        scope = plan["scope"]
        raw_workspace = scope.get("workspace", "*")
        workspace_scoped = raw_workspace != "*"
        definition_ops = [s["op"] for s in plan["steps"] if s["op"] in DEFINITION_OPS]
        value_ops = [s["op"] for s in plan["steps"] if s["op"] in VALUE_OPS]
        presets = list(scope.get("preset") or [])
        warnings: list[str] = []
        if definition_ops:
            reach = TARGET_SCOPE_TENANT
            if workspace_scoped:
                warnings.append(
                    "definition ops in this plan reach every workspace of the "
                    f"tenant: scope.workspace={raw_workspace!r} narrows the value "
                    "ops only, because ad_global_definition has no workspace_id "
                    "and one row per (tenant, item_type, preset) propagates to "
                    "every on-default workspace row of that preset"
                )
        else:
            reach = (
                TARGET_SCOPE_WORKSPACE if workspace_scoped else TARGET_SCOPE_TENANT
            )
        return {
            "target_scope": reach,
            "value_target_scope": (
                TARGET_SCOPE_WORKSPACE if workspace_scoped else reach
            ),
            "definition_target_scope": (
                TARGET_SCOPE_TENANT if definition_ops else None
            ),
            "scope_workspace": raw_workspace,
            "workspaces_selected": len(workspaces),
            "workspaces_in_tenant": Workspace.objects.count(),
            "definition_presets": presets or list(PRESETS),
            "definition_ops": list(definition_ops),
            "value_ops": list(value_ops),
            "non_writing_ops": [
                s["op"] for s in plan["steps"] if s["op"] in NON_WRITING_OPS
            ],
            "warnings": warnings,
        }

    def _assert_scope_honest(
        self, plan: dict[str, Any], scope_effect: dict[str, Any]
    ) -> None:
        """Refuse an ``apply`` whose ``scope.workspace`` cannot mean what it says.

        Issue #1083 / option (c): a plan that narrows itself to a workspace list
        *and* carries a definition op asks for a scoping the data model cannot
        deliver. Rather than apply the tenant-wide write and report
        ``matched: 3``, the run is refused with the two ways out: use
        ``scope.workspace: "*"`` (the honest scope for a definition op) or set
        ``options.allow_tenant_global_definition_ops`` to acknowledge the
        tenant-wide reach explicitly.

        ``dry_run`` never refuses — a preview is exactly where an operator has
        to be able to see this.
        """
        if not scope_effect["warnings"]:
            return
        if plan["options"].get("allow_tenant_global_definition_ops"):
            return
        raise MigrationPlanError(
            [
                f"plan narrows scope.workspace to "
                f"{scope_effect['scope_workspace']!r} but contains definition "
                f"ops ({', '.join(scope_effect['definition_ops'])}), which are "
                f"tenant-global: one write to ad_global_definition reaches all "
                f"{scope_effect['workspaces_in_tenant']} workspace(s) of this "
                "tenant, not only the selected one. Use scope.workspace: '*' for "
                "a definition op, or set "
                "options.allow_tenant_global_definition_ops: true to apply the "
                "tenant-wide change on purpose (run the dry-run first and read "
                "scope_effect)."
            ]
        )

    @staticmethod
    def _summary(steps: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "steps": len(steps),
            "matched": sum(step["counts"]["matched"] for step in steps),
            "changed": sum(step["counts"]["changed"] for step in steps),
            "skipped": sum(step["counts"]["skipped"] for step in steps),
            "failed": sum(step["counts"]["failed"] for step in steps),
            "steps_failed": sum(1 for step in steps if step["counts"]["failed"]),
        }

    @staticmethod
    def _status_for(
        steps: list[dict[str, Any]],
        *,
        write: bool,
        abort: bool,
        workspaces_selected: int | None = None,
    ) -> str:
        has_failures = any(step["counts"]["failed"] for step in steps)
        if has_failures:
            return "failed" if abort else "partial"
        if not write:
            return "planned"
        if workspaces_selected == 0:
            # #1146: an apply that selected no workspace did nothing. Reporting
            # ``applied`` here made a plan whose preset matched nothing look
            # successful while changing zero rows; fail honestly instead.
            return "failed"
        return "applied"

    @staticmethod
    def _empty_selection_message(
        scope_effect: dict[str, Any], *, write: bool
    ) -> str | None:
        """Diagnostic for a run whose scope matched zero workspaces (#1146).

        Returns ``None`` for a dry run so its ``planned`` preview semantics stay
        intact; otherwise a message naming the scope that selected nothing.
        """
        if not write or scope_effect["workspaces_selected"] != 0:
            return None
        presets = ", ".join(scope_effect["definition_presets"])
        return (
            "0 workspaces matched the plan scope "
            f"(preset: {presets}); nothing was changed. Check scope.preset and "
            "scope.workspace against the tenant's workspaces."
        )

    def _assert_same_tenant(self, ctx: AuthContext, scope: dict[str, Any]) -> None:
        tenant = scope.get("tenant", "current")
        if tenant in ("current", None):
            return
        if str(tenant) != str(ctx.tenant_id):
            raise PermissionDeniedError(
                "AWMS Teil A operates on the caller's tenant only; "
                f"scope.tenant={tenant!r} differs from the active tenant"
            )

    def _assert_no_hash_conflict(self, plan_id: str, digest: str) -> None:
        from persistence.models import AttributeMigrationRun

        previous = (
            AttributeMigrationRun.objects.filter(plan_id=plan_id, mode=_RUN_APPLY)
            .order_by("-started_at")
            .first()
        )
        if previous is not None and previous.plan_hash != digest:
            raise AttributeMigrationConflict(
                f"plan '{plan_id}' was already applied with a different content "
                f"(hash {previous.plan_hash}); bump the plan id"
            )

    # ------------------------------------------------------------------
    # Scope / row resolution
    # ------------------------------------------------------------------

    def _resolve_workspaces(self, scope: dict[str, Any]) -> list[dict[str, Any]]:
        from persistence.models import Workspace

        raw = scope.get("workspace", "*")
        qs = Workspace.objects.all()
        if raw != "*":
            try:
                ids = [UUID(str(value)) for value in raw]
            except (TypeError, ValueError) as exc:
                raise MigrationPlanError(
                    [f"scope.workspace contains an invalid UUID: {exc}"]
                ) from exc
            qs = qs.filter(id__in=ids)
        presets = set(scope.get("preset") or [])
        resolved = []
        for workspace in qs.order_by("name"):
            preset_name = ""
            if isinstance(workspace.preset, dict):
                # #1146: API-created workspaces persist the tier under ``tier``
                # (``{"tier": "standard", ...}``) with no ``name`` key, while
                # legacy/seeded rows use the older ``{"name": ...}`` shape.
                # Prefer ``tier``, fall back to ``name`` — the same precedence
                # ``rest_api.serializers.normalize_preset_blob`` documents.
                preset_name = str(
                    workspace.preset.get("tier")
                    or workspace.preset.get("name")
                    or ""
                )
            if presets and preset_name not in presets:
                continue
            resolved.append({"id": workspace.id, "preset": preset_name})
        return resolved

    @staticmethod
    def _model_for(item_type: str) -> Any:
        from django.apps import apps

        for app_label, model_name in _ITEM_MODEL_CANDIDATES[item_type]:
            model = apps.get_model(app_label, model_name)
            if model is not None:
                return model
        raise MigrationPlanError([f"no model found for item_type {item_type!r}"])

    def _rows(self, item_type: str, workspace_ids: Iterable[UUID]) -> list[Any]:
        model = self._model_for(item_type)
        ids = list(workspace_ids)
        if not ids:
            return []
        qs = model.objects.filter(artifact__workspace_id__in=ids)
        qs = qs.exclude(artifact__lifecycle_status="deleted")
        return list(qs.select_related("artifact").order_by("id"))

    # ------------------------------------------------------------------
    # Field carriers
    # ------------------------------------------------------------------

    @staticmethod
    def _field_carrier(model: Any, name: str) -> str | None:
        try:
            model._meta.get_field(name)
        except FieldDoesNotExist:
            # Not a direct field on the concrete model — fall through to the
            # shared Artifact carrier below.
            pass
        else:
            return "type"
        try:
            Artifact._meta.get_field(name)
        except FieldDoesNotExist:
            return None
        return "artifact"

    def _read_value(self, row: Any, ref: dict[str, str]) -> Any:
        if ref["kind"] == REF_CUSTOM_FIELD:
            return (row.artifact.custom_fields or {}).get(ref["name"])
        carrier = self._field_carrier(type(row), ref["name"])
        if carrier == "type":
            return getattr(row, ref["name"])
        if carrier == "artifact":
            if ref["name"] in _ARTIFACT_ACTOR_FIELDS:
                # Report/compare in the actor wire form, not as an Actor row:
                # that is what a plan writes and what keeps ``target_is_empty``
                # and the idempotency check meaningful.
                from application.artifact_attribute_gateway import artifact_system_fields

                return artifact_system_fields(row.artifact).get(ref["name"])
            return getattr(row.artifact, ref["name"])
        return None

    def _resolve_actor_id(self, ctx: AuthContext, value: Any) -> Any:
        """Resolve an actor wire value / legacy payload to an ``Actor`` id.

        Spec §8 moves the legacy owner/assignee carriers onto the Artifact Actor
        FKs. Plans therefore may name a raw value (``Risk.owner_name`` text,
        ``Issue.assignee_id`` UUID, a ``User`` FK row) — this maps all of them
        onto the same actor value form the transports use and resolves it via
        :class:`~application.actor_service.ActorService`, so a name becomes a
        reusable external actor and a user id becomes the tenant's actor row.

        ``None``/empty clears the FK. An id that no longer resolves to a
        ``User``/``Actor`` (dangling UUID, UUID-shaped legacy text) degrades to
        a reviewable external actor named after the raw value — never aborting
        the run (spec §8). Entity *creation* is limited to Actor resolution
        here — the actor-only slice of spec §10 step 8 that the first-plan set
        needs; general entity creation stays #393.
        """
        if value is None or value is _EMPTY or value is _REMOVE:
            return None
        from application.actor_service import ActorService

        actors = ActorService()
        if isinstance(value, dict):
            kind = value.get("kind")
            if kind == "external":
                return actors.get_or_create_external(ctx, value.get("name") or "").id
            reference = value.get("id")
            if reference is None:
                raise _StepAbort(f"unrecognized actor value {value!r}")
            text = str(reference).strip()
            if not text:
                raise _StepAbort(f"actor value {value!r} has an empty id")
            # Covers ``kind == "user"`` and any other kind carrying an id.
            # WS6/WS7 review (#939/#940) Medium 3: a dangling UUID (deleted
            # user) or UUID-shaped legacy text degrades to a reviewable
            # external placeholder instead of raising ``NotFoundError`` and
            # aborting the whole run under ``abort_on_error`` — the contract
            # ``migration_transforms.to_actor`` documents. Previously only the
            # non-dict branch below degraded; the dict branch went straight
            # through ``get_or_create_for_user`` and aborted.
            return self._resolve_actor_or_placeholder(actors, ctx, text)
        # A FK read (User/Actor instance) or a raw id/name.
        reference = getattr(value, "pk", value)
        text = str(reference).strip()
        if not text:
            return None
        return self._resolve_actor_or_placeholder(actors, ctx, text)

    def _resolve_actor_or_placeholder(
        self, actors: Any, ctx: AuthContext, text: str
    ) -> Any:
        """Resolve *text* to an actor id, degrading to an external placeholder.

        A dangling id or free text becomes a reviewable external actor named
        after the raw value instead of aborting the migration (spec §8,
        ``to_actor`` docstring).
        """
        from persistence.errors import NotFoundError

        try:
            return actors.resolve_reference(ctx, text).id
        except (NotFoundError, ValueError):
            return actors.get_or_create_external(ctx, text).id

    # ------------------------------------------------------------------
    # Transforms
    # ------------------------------------------------------------------

    def _apply_transform(
        self,
        value: Any,
        transform: dict[str, Any] | None,
        *,
        value_map: dict[str, Any] | None,
        fallback: Any = None,
        link_resolver: Callable[[Any], TransformOutcome] | None = None,
    ) -> TransformOutcome:
        if transform is None and value_map is None:
            return TransformOutcome(APPLIED, value)
        if transform is None:
            transform = {"name": "enum_map", "options": {}}
        context = TransformContext(
            options=dict(transform.get("options") or {}),
            value_map=value_map,
            fallback=fallback,
            link_resolver=link_resolver,
        )
        fn = self._registry.get(transform["name"])
        return fn(value, context)

    # ------------------------------------------------------------------
    # Step dispatch
    # ------------------------------------------------------------------

    def _execute_step(
        self, step: dict[str, Any], context: StepContext
    ) -> dict[str, Any]:
        """Dispatch one step to its handler with an immutable :class:`StepContext`.

        The handler dict is the OCP seam (``TransformRegistry`` + this mapping):
        adding an op means adding one handler and one entry, never editing a
        chain of conditionals.  R2C-005 reduced the handler signature from eight
        positional/keyword arguments to ``(step, context)``; all 21 dead
        parameters are gone because a handler reads only the context fields it
        actually needs.
        """
        handlers: dict[
            str, Callable[[dict[str, Any], StepContext], dict[str, Any]]
        ] = {
            OP_MIGRATE_VALUE: self._step_migrate_value,
            OP_MAP_VALUE: self._step_map_value,
            OP_BACKFILL_VALUE: self._step_backfill_value,
            OP_DERIVE_VALUE: self._step_derive_value,
            OP_SPLIT_ATTRIBUTE: self._step_split_attribute,
            OP_MERGE_ATTRIBUTE: self._step_merge_attribute,
            OP_RENAME_ATTRIBUTE: self._step_rename_attribute,
            OP_RETYPE_ATTRIBUTE: self._step_retype_attribute,
            OP_DEFINE_ATTRIBUTE: self._step_define_attribute,
            OP_DROP_ATTRIBUTE: self._step_drop_attribute,
            OP_DEPRECATE_ATTRIBUTE: self._step_deprecate_attribute,
            OP_REQUEUE_DEFINITION: self._step_requeue_definition,
            OP_EXPORT_SCOPE: self._step_export_scope,
            OP_IMPORT_SCOPE: self._step_import_scope,
        }
        return handlers[step["op"]](step, context)

    @staticmethod
    def _step_target_scope(plan: dict[str, Any], op: str) -> str:
        """How far one step's writes reach (#1083).

        ``define_attribute``/``drop_attribute``/``import_scope``/... write the
        tenant-wide preset catalog, so their answer is ``tenant`` whatever
        ``scope.workspace`` selected. A value op is bounded by the selected
        workspaces, and by the whole tenant when the scope did not narrow it.
        A non-writing op reaches nothing at all.
        """
        if op in NON_WRITING_OPS:
            return TARGET_SCOPE_READ
        if op in DEFINITION_OPS:
            return TARGET_SCOPE_TENANT
        if plan["scope"].get("workspace", "*") != "*":
            return TARGET_SCOPE_WORKSPACE
        return TARGET_SCOPE_TENANT

    @staticmethod
    def _empty_outcome(message: str = "") -> dict[str, Any]:
        return {
            "counts": {"matched": 0, "changed": 0, "skipped": 0, "failed": 0},
            "transform_counts": {"applied": 0, "skipped": 0, "failed": 0},
            "changes": [],
            "errors": [],
            "message": message,
        }

    # ------------------------------------------------------------------
    # Value steps
    # ------------------------------------------------------------------

    def _step_migrate_value(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        source_ref, target_ref = step["from"], step["to"]
        move = step["mode"] == MOVE
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            current_source = self._read_value(row, source_ref)
            current_target = self._read_value(row, target_ref)
            if step.get("only_if") and not evaluate_condition(
                step["only_if"], _facts(current_source, current_target)
            ):
                self._record_skip(outcome, row, target_ref, "only_if not met")
                continue
            result = self._apply_transform(
                current_source,
                step.get("transform"),
                value_map=step.get("value_map"),
                fallback=step.get("fallback"),
                link_resolver=self._link_resolver(row, step),
            )
            outcome["transform_counts"][result.status] += 1
            if result.status == FAILED:
                self._record_failure(outcome, row, target_ref, result.message)
                continue
            if result.status == SKIPPED:
                self._record_skip(outcome, row, target_ref, result.message)
                continue
            batch = _ArtifactBatch()
            # The report shows the value *being migrated* as the before-image,
            # so a preview reads "old: alpha -> alpha" for a copy.
            self._stage(
                outcome, row, target_ref, result.value, current_target, batch,
                report_before=current_source,
            )
            # `move` clears the source in the *same* atomic write: the source is
            # only dropped when the target write succeeds, and the artifact gets
            # one audit entry, not two.
            if move and not _is_blank(current_source):
                self._stage(
                    outcome, row, source_ref, None, current_source, batch, clear=True
                )
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    def _step_map_value(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        target_ref = step["target"]
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            current = self._read_value(row, target_ref)
            if step.get("only_if") and not evaluate_condition(
                step["only_if"], _facts(current, current)
            ):
                self._record_skip(outcome, row, target_ref, "only_if not met")
                continue
            result = self._apply_transform(
                current,
                {"name": "enum_map", "options": {}},
                value_map=step.get("value_map"),
                fallback=step.get("fallback"),
            )
            outcome["transform_counts"][result.status] += 1
            if result.status == FAILED:
                self._record_failure(outcome, row, target_ref, result.message)
                continue
            if result.status == SKIPPED:
                self._record_skip(outcome, row, target_ref, result.message)
                continue
            batch = _ArtifactBatch()
            self._stage(outcome, row, target_ref, result.value, current, batch)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    def _step_backfill_value(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        target_ref = step["target"]
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            current = self._read_value(row, target_ref)
            condition = step.get("only_if") or "target_is_empty"
            if not evaluate_condition(condition, _facts(current, current)):
                self._record_skip(outcome, row, target_ref, "only_if not met")
                continue
            try:
                new_value = self._backfill_value(row, step)
            except _StepAbort as exc:
                self._record_failure(outcome, row, target_ref, exc.message)
                continue
            if new_value is _EMPTY:
                self._record_skip(outcome, row, target_ref, "no value derivable")
                continue
            batch = _ArtifactBatch()
            self._stage(outcome, row, target_ref, new_value, current, batch)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    def _step_derive_value(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        target_ref = step["target"]
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            current = self._read_value(row, target_ref)
            if step.get("only_if") and not evaluate_condition(
                step["only_if"], _facts(current, current)
            ):
                self._record_skip(outcome, row, target_ref, "only_if not met")
                continue
            try:
                new_value = self._render_expression(row, step["expression"])
            except _StepAbort as exc:
                self._record_failure(outcome, row, target_ref, exc.message)
                continue
            if _is_blank(new_value):
                self._record_skip(outcome, row, target_ref, "expression rendered empty")
                continue
            batch = _ArtifactBatch()
            self._stage(outcome, row, target_ref, new_value, current, batch)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    def _step_split_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        source_ref = step["from"]
        targets = step["targets"]
        separator = step.get("separator")
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            source_value = self._read_value(row, source_ref)
            if _is_blank(source_value):
                self._record_skip(outcome, row, source_ref, "source is empty")
                continue
            parts = (
                [part.strip() for part in str(source_value).split(separator)]
                if separator
                else None
            )
            batch = _ArtifactBatch()
            for position, target in enumerate(targets):
                if parts is not None:
                    if position >= len(parts):
                        self._record_skip(
                            outcome,
                            row,
                            target["to"],
                            "not enough split parts",
                        )
                        continue
                    value = parts[position]
                else:
                    value = source_value
                current = self._read_value(row, target["to"])
                result = self._apply_transform(
                    value, target.get("transform"), value_map=None, fallback=None
                )
                outcome["transform_counts"][result.status] += 1
                if result.status != APPLIED:
                    self._record_skip(
                        outcome, row, target["to"], result.message or "transform skipped"
                    )
                    continue
                self._stage(outcome, row, target["to"], result.value, current, batch)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    def _step_merge_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        item_type, workspaces = context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        target_ref = step["to"]
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            outcome["counts"]["matched"] += 1
            merged = None
            for source_ref in step["sources"]:
                candidate = self._read_value(row, source_ref)
                if not _is_blank(candidate):
                    merged = candidate
                    break
            if merged is None:
                self._record_skip(outcome, row, target_ref, "all sources empty")
                continue
            result = self._apply_transform(
                merged,
                step.get("transform"),
                value_map=None,
                fallback=step.get("fallback"),
            )
            outcome["transform_counts"][result.status] += 1
            if result.status != APPLIED:
                self._record_skip(
                    outcome, row, target_ref, result.message or "transform skipped"
                )
                continue
            current = self._read_value(row, target_ref)
            batch = _ArtifactBatch()
            self._stage(outcome, row, target_ref, result.value, current, batch)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    # ------------------------------------------------------------------
    # Definition steps
    # ------------------------------------------------------------------

    def _definition_targets(
        self, plan: dict[str, Any], item_type: str
    ) -> list[dict[str, Any]]:
        """Resolve the definition rows a definition-level op applies to."""
        scope = plan["scope"]
        presets = scope.get("preset") or list(PRESETS)
        targets: list[dict[str, Any]] = [
            {"kind": "global", "preset": preset} for preset in presets
        ]
        from attribute_definitions.models import WorkspaceAttributeDefinition

        for workspace in self._resolve_workspaces(scope):
            # Only touch a workspace definition that is actually materialized;
            # a missing one is the job of `requeue_definition`/bootstrap, and
            # `resolve()` would raise instead of reporting a clean skip.
            if not WorkspaceAttributeDefinition.objects.filter(
                workspace_id=workspace["id"], item_type=item_type
            ).exists():
                continue
            targets.append(
                {
                    "kind": "workspace",
                    "id": workspace["id"],
                    "preset": workspace["preset"],
                }
            )
        return targets

    # ------------------------------------------------------------------
    # Definition snapshotting (issue #1082)
    # ------------------------------------------------------------------

    @staticmethod
    def _definition_target_key(item_type: str, target: dict[str, Any]) -> str:
        """Stable per-run addressing key for one definition target.

        Mirrors :attr:`persistence.models.AttributeDefinitionSnapshot.target_key`
        and is also stamped on every definition change sample, so rollback can
        match a reported change against the before-image that covers it.
        """
        if target["kind"] == "global":
            return f"global:{item_type}:{target['preset']}"
        return f"workspace:{target['id']}:{item_type}"

    def _definition_row(
        self, ctx: Any, item_type: str, target: dict[str, Any]
    ) -> Any | None:
        """The definition ORM row behind *target*, or ``None`` if it has none.

        Read through the stores' own ``unscoped`` + explicit ``tenant_id``
        convention rather than the tenant manager: the stores that
        :meth:`_read_definition`/``_save_definition`` delegate to read exactly
        this way, and a snapshot must describe the row *they* would write.
        """
        from attribute_definitions.models import (
            GlobalAttributeDefinition,
            WorkspaceAttributeDefinition,
        )

        if target["kind"] == "global":
            return GlobalAttributeDefinition.unscoped.filter(
                tenant_id=ctx.tenant_id,
                item_type=item_type,
                preset=target["preset"],
            ).first()
        return WorkspaceAttributeDefinition.unscoped.filter(
            tenant_id=ctx.tenant_id,
            workspace_id=target["id"],
            item_type=item_type,
        ).first()

    def _snapshot_definition(
        self,
        ctx: Any,
        run: Any,
        item_type: str,
        target: dict[str, Any],
        snapshot_ids: list[str],
    ) -> str:
        """Record *target*'s current state as this run's before-image.

        ``get_or_create`` semantics on the target key, so a second step touching
        the same definition keeps the **first** before-image — otherwise
        rollback would restore an intermediate state instead of the state before
        the run (the same rule the artifact snapshots follow).

        Returns the target key, so callers can stamp it on their report sample.
        """
        from persistence.models import AttributeDefinitionSnapshot

        key = self._definition_target_key(item_type, target)
        row = self._definition_row(ctx, item_type, target)
        snapshot, created = AttributeDefinitionSnapshot.objects.get_or_create(
            run=run,
            target_key=key,
            defaults={
                "tenant_id": ctx.tenant_id,
                "target_kind": target["kind"],
                "item_type": item_type,
                "preset": (
                    target["preset"]
                    if target["kind"] == "global"
                    else (row.preset if row is not None else target.get("preset") or "")
                ),
                "workspace_id": target.get("id"),
                "existed": row is not None,
                "definition_json": (
                    copy.deepcopy(row.definition_json) if row is not None else None
                ),
                # Only the workspace table has the flag; ``getattr`` rather than
                # a branch so a new column on one of the two tables cannot
                # crash a snapshot.
                "is_customized": (
                    getattr(row, "is_customized", None) if row is not None else None
                ),
                "previous_version": row.version if row is not None else None,
            },
        )
        if created:
            snapshot_ids.append(str(snapshot.id))
        return key

    def _save_definition_snapshotted(
        self,
        ctx: Any,
        run: Any,
        item_type: str,
        target: dict[str, Any],
        attributes: list[dict[str, Any]],
        snapshot_ids: list[str],
    ) -> str:
        """Snapshot then write one definition target, and return its key.

        Every definition-writing step goes through here, which is what makes
        ``define_attribute``/``drop_attribute``/``deprecate_attribute``/
        ``rename_attribute``/``retype_attribute`` reversible. Before #1082 the
        write path had no before-image at all, so the rollback had nothing to
        restore and answered ``restored: 0`` over a change that had landed.
        """
        key = self._snapshot_definition(ctx, run, item_type, target, snapshot_ids)
        before: list[dict[str, Any]] = []
        try:
            row = self._definition_row(ctx, item_type, target)
            if row is not None:
                before = stored_attributes(row.definition_json)
        except Exception:  # noqa: BLE001 — invalidation is best-effort
            logger.exception(
                "AttributeMigration: could not read definition before save"
            )
        self._save_definition(ctx, item_type, target, attributes)
        try:
            saved = self._definition_row(ctx, item_type, target)
            after = (
                stored_attributes(saved.definition_json)
                if saved is not None
                else stored_attributes({"attributes": attributes})
            )
            revalidate_rule_attribute_changes(
                ctx, item_type, rule_relevant_attribute_changes(before, after)
            )
        except Exception:  # noqa: BLE001 — never fail a completed definition write
            logger.exception(
                "AttributeMigration: reaction rule revalidation failed"
            )
        return key

    def _restore_definition_snapshot(self, ctx: Any, snapshot: Any) -> bool:
        """Put one definition target back the way *snapshot* found it.

        ``existed=False`` (the run created the row) means **delete** it —
        writing the empty definition instead would leave a row that claims an
        empty attribute set, i.e. still a change the operator asked to undo.

        A restore is an attribute change like any other: afterwards the
        reaction rules that reference the touched attributes are revalidated,
        exactly as the apply path does through ``_save_definition_snapshotted``
        (SPEC 4.8). Without it a rule kept an error the rollback had just made
        stale, and missed one the rollback had just introduced.
        """
        from attribute_definitions.models import (
            GlobalAttributeDefinition,
            WorkspaceAttributeDefinition,
        )

        target = {
            "kind": snapshot.target_kind,
            "id": snapshot.workspace_id,
            "preset": snapshot.preset,
        }
        before: list[dict[str, Any]] = []
        try:
            row = self._definition_row(ctx, snapshot.item_type, target)
            if row is not None:
                before = stored_attributes(row.definition_json)
        except Exception:  # noqa: BLE001 — invalidation is best-effort
            logger.exception(
                "AttributeMigration: could not read definition before restore"
            )
        with transaction.atomic():
            if snapshot.target_kind == "global":
                model = GlobalAttributeDefinition
                lookup = {
                    "tenant_id": ctx.tenant_id,
                    "item_type": snapshot.item_type,
                    "preset": snapshot.preset,
                }
            else:
                model = WorkspaceAttributeDefinition
                lookup = {
                    "tenant_id": ctx.tenant_id,
                    "workspace_id": snapshot.workspace_id,
                    "item_type": snapshot.item_type,
                }
            if not snapshot.existed:
                model.unscoped.filter(**lookup).delete()
                restored = True
            else:
                updates: dict[str, Any] = {
                    "definition_json": copy.deepcopy(snapshot.definition_json)
                }
                if snapshot.target_kind == "workspace":
                    # ``update_workspace`` flips is_customized on every write,
                    # so a rollback that left it True would silently exclude the
                    # row from all further global propagation.
                    updates["is_customized"] = snapshot.is_customized
                # ``version`` is intentionally NOT written back: it is the
                # optimistic-lock counter, and restoring a stale value would
                # discard a concurrent editor's bump. The prior value stays in
                # the snapshot for the audit trail.
                updates["version"] = F("version") + 1
                updates["modified_at"] = timezone.now()
                restored = (
                    model.unscoped.filter(**lookup).update(**updates) > 0
                )
        if restored:
            self._invalidate_definition_cache(
                snapshot.target_kind, snapshot.workspace_id
            )
            try:
                after = (
                    stored_attributes(snapshot.definition_json)
                    if snapshot.existed
                    else []
                )
                revalidate_rule_attribute_changes(
                    ctx,
                    snapshot.item_type,
                    rule_relevant_attribute_changes(before, after),
                )
            except Exception:  # noqa: BLE001 — never fail a completed restore
                logger.exception(
                    "AttributeMigration: reaction rule revalidation failed "
                    "on rollback"
                )
        return restored

    @staticmethod
    def _invalidate_definition_cache(
        target_kind: str, workspace_id: Any
    ) -> None:
        """Drop the resolved-definition cache a restore invalidated.

        The facade caches the *resolved* payload per workspace; a rollback that
        wrote the rows behind it without dropping the cache would keep serving
        the post-migration definition for up to ``_CACHE_TTL_SECONDS``. The
        global restore re-propagates through ``update_global``, which already
        invalidates every derived workspace; the explicit call here covers the
        workspace targets and keeps the two paths symmetric.
        """
        from application.cache_invalidation import invalidate_workspace_caches

        if target_kind == "workspace" and workspace_id is not None:
            invalidate_workspace_caches(str(workspace_id))

    def _step_define_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        plan, item_type = context.plan, context.item_type
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        try:
            raw_block = dict(step["attribute"])
            raw_block["name"] = raw_block.get("name") or step.get("name", "")
            block = normalize_attribute(raw_block)
        except AttributeSchemaError as exc:
            self._record_failure(outcome, None, "define_attribute", "; ".join(exc.errors))
            return outcome

        required_on = set(step.get("required_on") or [])
        for target in self._definition_targets(plan, item_type):
            outcome["counts"]["matched"] += 1
            preset = target["preset"]
            payload_block = (
                {**block, "required": preset in required_on} if required_on else block
            )
            field = f"definition:{target['kind']}:{preset}:{payload_block['name']}"
            record = {
                "artifact_id": None,
                "workspace_id": str(target.get("id")) if target.get("id") else None,
                "definition_target": self._definition_target_key(item_type, target),
                "field": field,
                "before": None,
                "after": "defined",
                "status": _STATUS_CHANGED,
                "reason": "define_attribute",
            }
            if not write:
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
                continue
            try:
                current = self._read_definition(ctx, item_type, target)
                if payload_block["name"] in {a["name"] for a in current}:
                    self._record_skip(outcome, None, field, "already defined")
                    continue
                self._save_definition_snapshotted(
                    ctx, run, item_type, target, current + [payload_block], snapshot_ids
                )
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
            except Exception:  # noqa: BLE001 - one bad target must not kill the run
                # #697 (CWE-209): log the cause, report a static message.
                logger.exception(
                    "AttributeMigration: define_attribute failed for %s", field
                )
                self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)
        return outcome

    def _step_rename_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        return self._definition_value_transform(step, context, action="rename")

    def _step_retype_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        return self._definition_value_transform(step, context, action="retype")

    def _definition_value_transform(
        self, step: dict[str, Any], context: StepContext, *, action: str
    ) -> dict[str, Any]:
        """Rename/retype an *extended* attribute in every definition + its values.

        Core attributes are refused: their identity is fixed by the Django model
        (``validate_meta_only_change``), so renaming/retyping one is a schema
        migration, not a value migration.
        """
        ctx, run = context.ctx, context.run
        plan, item_type, workspaces = context.plan, context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        if action == "rename":
            old_name = step["from"]["name"]
            new_name = step["to"]["name"]
            source_ref, target_ref = step["from"], step["to"]
        else:
            old_name = step["name"]
            new_name = step["name"]
            source_ref = {"kind": REF_CUSTOM_FIELD, "name": old_name}
            target_ref = {"kind": REF_CUSTOM_FIELD, "name": old_name}

        outcome = self._empty_outcome()
        for target in self._definition_targets(plan, item_type):
            outcome["counts"]["matched"] += 1
            field = f"definition:{target['kind']}:{target['preset']}:{old_name}"
            record = {
                "artifact_id": None,
                "workspace_id": str(target.get("id")) if target.get("id") else None,
                "definition_target": self._definition_target_key(item_type, target),
                "field": field,
                "before": old_name,
                "after": new_name,
                "status": _STATUS_CHANGED,
                "reason": action,
            }
            if not write:
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
                continue
            try:
                current = self._read_definition(ctx, item_type, target)
                entry = next((a for a in current if a["name"] == old_name), None)
                if entry is None:
                    self._record_skip(outcome, None, field, "attribute not in definition")
                    continue
                if entry["kind"] == "core":
                    self._record_failure(
                        outcome, None, field,
                        f"'{old_name}' is a core attribute; schema changes are out of scope",
                    )
                    continue
                updated = []
                for attribute in current:
                    if attribute["name"] != old_name:
                        updated.append(attribute)
                    elif action == "rename":
                        updated.append({**attribute, "name": new_name})
                    else:
                        updated.append({**attribute, "type": step["new_type"]})
                self._save_definition_snapshotted(
                    ctx, run, item_type, target, updated, snapshot_ids
                )
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
            except Exception:  # noqa: BLE001
                # #697 (CWE-209): log the cause, report a static message.
                logger.exception("AttributeMigration: rename/type change failed for %s", field)
                self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)

        # L2: rewrite the value keys on the artifacts themselves.
        if action == "rename" and source_ref["kind"] == REF_CUSTOM_FIELD:
            for row in self._rows(item_type, [w["id"] for w in workspaces]):
                value = self._read_value(row, source_ref)
                if _is_blank(value):
                    continue
                current = self._read_value(row, target_ref)
                batch = _ArtifactBatch()
                self._stage(outcome, row, target_ref, value, current, batch)
                if source_ref["name"] != target_ref["name"]:
                    # Old and new key are written in one update: the source is
                    # never left behind, and the artifact is audited once.
                    self._stage(
                        outcome, row, source_ref, None, value, batch, clear=True
                    )
                self._flush(
                    ctx, run, row, batch, write, outcome, snapshot_ids,
                    run_context=context.run_context,
                )
        return outcome

    def _step_drop_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        ctx, run = context.ctx, context.run
        plan, item_type, workspaces = context.plan, context.item_type, context.workspaces
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        name = step["name"]

        for target in self._definition_targets(plan, item_type):
            outcome["counts"]["matched"] += 1
            field = f"definition:{target['kind']}:{target['preset']}:{name}"
            record = {
                "artifact_id": None,
                "workspace_id": str(target.get("id")) if target.get("id") else None,
                "definition_target": self._definition_target_key(item_type, target),
                "field": field,
                "before": "present",
                "after": None,
                "status": _STATUS_CHANGED,
                "reason": "drop_attribute",
            }
            if not write:
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
                continue
            try:
                current = self._read_definition(ctx, item_type, target)
                entry = next((a for a in current if a["name"] == name), None)
                if entry is None:
                    self._record_skip(outcome, None, field, "attribute not in definition")
                    continue
                if entry["kind"] == "core":
                    self._record_failure(
                        outcome, None, field,
                        f"'{name}' is a core attribute and cannot be dropped by AWMS",
                    )
                    continue
                self._save_definition_snapshotted(
                    ctx,
                    run,
                    item_type,
                    target,
                    [a for a in current if a["name"] != name],
                    snapshot_ids,
                )
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
            except Exception:  # noqa: BLE001
                # #697 (CWE-209): log the cause, report a static message.
                logger.exception("AttributeMigration: drop_change_request failed for %s", field)
                self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)

        ref = {"kind": REF_CUSTOM_FIELD, "name": name}
        for row in self._rows(item_type, [w["id"] for w in workspaces]):
            current = (row.artifact.custom_fields or {}).get(name)
            if _is_blank(current):
                continue
            outcome["counts"]["matched"] += 1
            batch = _ArtifactBatch()
            self._stage(outcome, row, ref, None, current, batch, clear=True)
            self._flush(
                ctx, run, row, batch, write, outcome, snapshot_ids,
                run_context=context.run_context,
            )
        return outcome

    @staticmethod
    def _scope_kwargs(ref: dict[str, str]) -> dict[str, Any]:
        """Translate a normalized scope reference into service kwargs."""
        if ref["kind"] == SCOPE_REF_WORKSPACE:
            return {"workspace_id": ref["value"]}
        return {"preset": ref["value"]}

    def _step_deprecate_attribute(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        """Flag an attribute as deprecated — governance, not deletion (#930).

        The model field and every stored value stay exactly as they are; only
        the definition entry gains ``deprecated``/``deprecated_reason`` so the
        UI can stop offering it. ``drop_attribute`` (a separate, ordered step)
        is what actually removes it later.
        """
        ctx, run = context.ctx, context.run
        plan, item_type = context.plan, context.item_type
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        name = step["name"]
        reason = step["reason"]

        for target in self._definition_targets(plan, item_type):
            outcome["counts"]["matched"] += 1
            field = f"definition:{target['kind']}:{target['preset']}:{name}"
            record = {
                "artifact_id": None,
                "workspace_id": str(target.get("id")) if target.get("id") else None,
                "definition_target": self._definition_target_key(item_type, target),
                "field": field,
                "before": None,
                "after": "deprecated",
                "status": _STATUS_CHANGED,
                "reason": "deprecate_attribute",
            }
            if not write:
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
                continue
            try:
                current = self._read_definition(ctx, item_type, target)
                entry = next((a for a in current if a["name"] == name), None)
                if entry is None:
                    self._record_skip(
                        outcome, None, field, "attribute not in definition"
                    )
                    continue
                if entry.get("deprecated"):
                    self._record_skip(outcome, None, field, "already deprecated")
                    continue
                updated = [
                    (
                        {**a, "deprecated": True, "deprecated_reason": reason}
                        if a["name"] == name
                        else a
                    )
                    for a in current
                ]
                self._save_definition_snapshotted(
                    ctx, run, item_type, target, updated, snapshot_ids
                )
                outcome["counts"]["changed"] += 1
                self._append_sample(outcome, record)
            except Exception:  # noqa: BLE001
                # #697 (CWE-209): log the cause, report a static message.
                logger.exception(
                    "AttributeMigration: deprecate_attribute failed for %s", field
                )
                self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)
        return outcome

    def _step_export_scope(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        """Serialize a definition scope into the step report (spec §4, L3).

        No file is written: the document lands in ``outcome["document"]``, so
        the run report (CLI stdout, REST JSON, MCP response) carries it and a
        later ``import_scope`` step can consume it. Read-only, so ``dry_run``
        returns the same document ``apply`` does.
        """
        ctx, item_type = context.ctx, context.item_type
        outcome = self._empty_outcome()
        source = step["source"]
        field = f"definition:{source['kind']}:{source['value']}"
        outcome["counts"]["matched"] += 1
        try:
            document = self._definitions.export_definition(
                ctx, item_type, **self._scope_kwargs(source)
            )
        except Exception:  # noqa: BLE001
            logger.exception("AttributeMigration: export_scope failed for %s", field)
            self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)
            return outcome
        outcome["document"] = document
        outcome["counts"]["changed"] += 1
        self._append_sample(
            outcome,
            {
                "artifact_id": None,
                "workspace_id": (
                    source["value"]
                    if source["kind"] == SCOPE_REF_WORKSPACE
                    else None
                ),
                "field": field,
                "before": None,
                "after": "exported",
                "status": _STATUS_CHANGED,
                "reason": "export_scope",
            },
        )
        return outcome

    def _step_import_scope(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        """Import a definition document into a scope (spec §4, L3).

        Routes through ``AttributeDefinitionService.import_definition`` so the
        merge, the core-lock and the propagation to non-customized workspaces
        behave exactly like the attribute-defaults import surface. ``dry_run``
        reports the intent without writing.

        The write is snapshot-covered too (#1082): an import rewrites the whole
        target, so without a before-image the rollback would leave the imported
        document in place and still answer ``rolled_back``.
        """
        ctx, run = context.ctx, context.run
        item_type = context.item_type
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        target = step["target"]
        field = f"definition:{target['kind']}:{target['value']}"
        outcome["counts"]["matched"] += 1
        definition_target = self._scope_ref_to_target(target)
        record = {
            "artifact_id": None,
            "workspace_id": (
                target["value"] if target["kind"] == SCOPE_REF_WORKSPACE else None
            ),
            "definition_target": self._definition_target_key(
                item_type, definition_target
            ),
            "field": field,
            "before": None,
            "after": "imported",
            "status": _STATUS_CHANGED,
            "reason": "import_scope",
        }
        if not write:
            outcome["counts"]["changed"] += 1
            self._append_sample(outcome, record)
            return outcome
        try:
            self._snapshot_definition(
                ctx, run, item_type, definition_target, snapshot_ids
            )
            self._definitions.import_definition(
                ctx,
                item_type,
                step["document"],
                on_collision=step["on_collision"],
                **self._scope_kwargs(target),
            )
        except Exception:  # noqa: BLE001
            logger.exception("AttributeMigration: import_scope failed for %s", field)
            self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)
            return outcome
        outcome["counts"]["changed"] += 1
        self._append_sample(outcome, record)
        return outcome

    @staticmethod
    def _scope_ref_to_target(ref: dict[str, str]) -> dict[str, Any]:
        """Translate a normalized ``{preset|workspace}`` scope ref into a target.

        Same shape :meth:`_definition_targets` yields, so an op that addresses a
        scope explicitly (``import_scope``) shares the snapshot/rollback key
        space with the ops that iterate the resolved targets.
        """
        if ref["kind"] == SCOPE_REF_PRESET:
            return {"kind": "global", "preset": ref["value"]}
        return {"kind": "workspace", "id": ref["value"], "preset": ""}

    def _step_requeue_definition(self, step: dict[str, Any], context: StepContext) -> dict[str, Any]:
        """Re-materialize global definitions into non-customized workspace rows.

        Spec §8.4's hard rule: a customized workspace row is never overwritten
        after this action.

        #1082: a row that already mirrors its source is reported as a *skip*,
        not as a change. It used to be counted as ``changed`` and then handed to
        ``reset_workspace`` — which now (correctly) refuses a no-op reset, so
        counting it as a change would have turned an in-sync workspace into a
        run failure. The re-materialization that actually has work to do — a
        stale non-customized row — still runs and is snapshot-covered.
        """
        ctx, run = context.ctx, context.run
        plan, item_type = context.plan, context.item_type
        write, snapshot_ids = context.write, context.snapshot_ids
        outcome = self._empty_outcome()
        presets = set(step["preset"])
        from attribute_definitions.models import WorkspaceAttributeDefinition

        for workspace in self._resolve_workspaces(plan["scope"]):
            if workspace["preset"] not in presets:
                continue
            rows = WorkspaceAttributeDefinition.objects.filter(
                workspace_id=workspace["id"], item_type=item_type
            )
            for row in rows:
                outcome["counts"]["matched"] += 1
                field = f"definition:workspace:{row.preset}:{item_type}"
                if row.is_customized:
                    self._record_skip(
                        outcome, None, field, "workspace definition is customized"
                    )
                    continue
                if self._workspace_row_in_sync(row):
                    self._record_skip(
                        outcome, None, field, "already in sync with the global default"
                    )
                    continue
                record = {
                    "artifact_id": None,
                    "workspace_id": str(workspace["id"]),
                    "definition_target": self._definition_target_key(
                        item_type, {"kind": "workspace", "id": workspace["id"]}
                    ),
                    "field": field,
                    "before": "stale",
                    "after": "re-materialized",
                    "status": _STATUS_CHANGED,
                    "reason": "requeue_definition",
                }
                if not write:
                    outcome["counts"]["changed"] += 1
                    self._append_sample(outcome, record)
                    continue
                target = {
                    "kind": "workspace",
                    "id": workspace["id"],
                    "preset": row.preset,
                }
                try:
                    self._snapshot_definition(
                        ctx, run, item_type, target, snapshot_ids
                    )
                    self._definitions.reset_workspace(ctx, item_type, workspace["id"])
                    outcome["counts"]["changed"] += 1
                    self._append_sample(outcome, record)
                except Exception:  # noqa: BLE001
                    # #697 (CWE-209): log the cause, report a static message.
                    logger.exception(
                        "AttributeMigration: reset_workspace failed for %s", field
                    )
                    self._record_failure(outcome, None, field, _INTERNAL_FAILURE_MESSAGE)
        return outcome

    @staticmethod
    def _workspace_row_in_sync(row: Any) -> bool:
        """True when a non-customized workspace row already equals its source.

        The same "a reset that does not reset" condition
        :meth:`attribute_definitions.workspace_definition_store.\
WorkspaceAttributeDefinitionStore.reset` now refuses with a conflict —
        compared here so ``requeue_definition`` reports a clean skip instead
        of a failure.
        """
        source = row.source_global
        if source is None:
            return False
        return row.definition_json == source.definition_json

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------

    @staticmethod
    def _step_verify(step: dict[str, Any], prior_steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Evaluate report-based assertions against the steps so far (spec §4)."""
        outcome = AttributeMigrationService._empty_outcome()
        summary = AttributeMigrationService._summary(prior_steps)
        for assertion in step["assertions"]:
            parsed = parse_verify_assertion(assertion)
            if parsed is None:  # pragma: no cover - normalized at plan validation
                outcome["counts"]["failed"] += 1
                outcome["errors"].append({"assertion": assertion, "message": "unparsable"})
                continue
            metric, operator, expected = parsed
            if metric not in summary:
                outcome["counts"]["failed"] += 1
                outcome["errors"].append(
                    {"assertion": assertion, "message": f"unknown metric {metric}"}
                )
                continue
            actual = int(summary[metric])
            comparisons = {
                "==": actual == expected,
                "!=": actual != expected,
                "<": actual < expected,
                "<=": actual <= expected,
                ">": actual > expected,
                ">=": actual >= expected,
            }
            if operator not in comparisons:
                outcome["counts"]["failed"] += 1
                outcome["errors"].append(
                    {"assertion": assertion, "message": f"unknown operator {operator}"}
                )
                continue
            passed = comparisons[operator]
            if passed:
                outcome["counts"]["matched"] += 1
            else:
                outcome["counts"]["failed"] += 1
                outcome["errors"].append(
                    {
                        "assertion": assertion,
                        "message": f"{metric}={actual} does not satisfy {operator} {expected}",
                    }
                )
        outcome["message"] = f"{len(step['assertions'])} assertion(s) evaluated"
        return outcome

    # ------------------------------------------------------------------
    # Row write helpers
    # ------------------------------------------------------------------

    def _stage(
        self,
        outcome: dict[str, Any],
        row: Any,
        ref: dict[str, str],
        new_value: Any,
        current_value: Any,
        batch: _ArtifactBatch,
        *,
        clear: bool = False,
        report_before: Any = _UNSET,
    ) -> bool:
        """Stage one field change on *batch*; returns True when it changed.

        ``clear=True`` drops the value (``_REMOVE`` for a custom field, ``_EMPTY``
        for a model field). ``report_before`` overrides the before-image recorded
        in the report — a value migration reports the *source* payload, not the
        target's previous value.
        """
        if not clear and new_value == current_value:
            outcome["counts"]["skipped"] += 1
            self._append_sample(
                outcome,
                self._sample(row, ref, current_value, new_value, _STATUS_UNCHANGED, "no change"),
            )
            return False
        is_custom = ref["kind"] == REF_CUSTOM_FIELD
        # Keyed by carrier *and* name (H-237): a custom field may legitimately
        # share its name with a model field (e.g. a custom "priority" moved onto
        # the model column), and a name-only key silently dropped one of the
        # two staged writes.
        batch.changes[(is_custom, ref["name"])] = (
            (_REMOVE if is_custom else _EMPTY) if clear else new_value
        )
        before = current_value if report_before is _UNSET else report_before
        batch.staged.append((ref, before, None if clear else new_value))
        return True

    def _flush(
        self,
        ctx: Any,
        run: Any,
        row: Any,
        batch: _ArtifactBatch,
        write: bool,
        outcome: dict[str, Any],
        snapshot_ids: list[str],
        *,
        run_context: RunContext | None = None,
    ) -> None:
        """Persist (or report) every change staged for one artifact exactly once."""
        if not batch:
            return
        if write:
            try:
                self._persist(
                    ctx, run, row, batch.changes, snapshot_ids, run_context=run_context
                )
            except Exception:  # noqa: BLE001 - one failed row must not kill the run
                # The whole artifact write is atomic (see _persist): nothing of
                # this batch was left behind, so report the row as failed.
                # #697 (CWE-209): log the cause, report a static message.
                logger.exception(
                    "AttributeMigration: persist failed for %s", batch.staged[0][0]
                )
                self._record_failure(
                    outcome, row, batch.staged[0][0], _INTERNAL_FAILURE_MESSAGE
                )
                return
            reason = "applied"
        else:
            reason = "dry run"
        for ref, before, after in batch.staged:
            self._append_sample(
                outcome,
                self._sample(row, ref, before, after, _STATUS_CHANGED, reason),
            )
        outcome["counts"]["changed"] += len(batch.staged)

    def _persist(
        self,
        ctx: Any,
        run: Any,
        row: Any,
        changes: dict[tuple[bool, str], Any],
        snapshot_ids: list[str],
        *,
        run_context: RunContext | None = None,
    ) -> None:
        """Snapshot then write one artifact's staged fields with a lock guard.

        **One** atomic block per artifact: snapshot the before-image, write all
        custom/model fields in a single ``UPDATE``, and emit exactly one
        ``AuditEntry``. The optimistic lock filters on the *current in-memory*
        version, then that version is bumped so a later write to the same row in
        the same step cannot trip over the engine's own version bump.
        """
        from persistence.custom_fields import validate_custom_fields
        from persistence.models import AttributeMigrationSnapshot

        custom_before = dict(row.artifact.custom_fields or {})
        custom_after = dict(custom_before)
        model_before: dict[str, Any] = {}
        type_updates: dict[str, Any] = {}
        artifact_updates: dict[str, Any] = {}

        for (is_custom, name), value in changes.items():
            if is_custom:
                if value is _REMOVE:
                    custom_after.pop(name, None)
                elif value is _EMPTY:
                    custom_after[name] = None
                else:
                    custom_after[name] = value
                continue
            carrier = self._field_carrier(type(row), name)
            if carrier == "type":
                model_before[name] = getattr(row, name)
                type_updates[name] = None if value is _EMPTY else value
            elif carrier == "artifact":
                if name in _ARTIFACT_ACTOR_FIELDS:
                    # Persist the resolved Actor id, never the raw wire value:
                    # the column is a FK (spec section 4).
                    model_before[name] = getattr(row.artifact, f"{name}_id")
                    artifact_updates[f"{name}_id"] = self._resolve_actor_id(ctx, value)
                else:
                    model_before[name] = getattr(row.artifact, name)
                    artifact_updates[name] = None if value is _EMPTY else value
            else:
                raise _StepAbort(f"field '{name}' does not exist on {type(row).__name__}")

        custom_changed = custom_after != custom_before
        if custom_changed:
            validate_custom_fields(custom_after)

        with transaction.atomic():
            if custom_changed or model_before:
                # The snapshot is the run's *first* before-image for this
                # artifact: a later step touching the same row only merges the
                # model fields it encountered, it never overwrites the original
                # custom_fields. Otherwise rollback would restore an
                # intermediate state instead of the state before the run.
                snapshot, created = AttributeMigrationSnapshot.objects.get_or_create(
                    run=run,
                    artifact_id=row.artifact_id,
                    defaults={
                        "tenant_id": ctx.tenant_id,
                        "workspace_id": row.artifact.workspace_id,
                        "custom_fields": custom_before,
                        "model_fields": {},
                    },
                )
                if model_before:
                    merged = dict(snapshot.model_fields or {})
                    for name, before in model_before.items():
                        merged.setdefault(name, _json_safe(before))
                    snapshot.model_fields = merged
                    snapshot.save(
                        update_fields=["model_fields", "modified_at", "version"]
                    )
                if created:
                    snapshot_ids.append(str(snapshot.id))

            now = timezone.now()
            artifact_fields: dict[str, Any] = {}
            if custom_changed:
                artifact_fields["custom_fields"] = custom_after
            artifact_fields.update(artifact_updates)
            # One UPDATE for custom + artifact-level model fields: the previous
            # two-step version made the second UPDATE filter on a version the
            # first had just bumped, so it matched no row.
            if artifact_fields:
                updated = Artifact.objects.filter(
                    id=row.artifact_id, version=row.artifact.version
                ).update(**artifact_fields, version=F("version") + 1, modified_at=now)
                self._assert_locked(updated, row)
            if type_updates:
                updated = type(row).objects.filter(id=row.id, version=row.version).update(
                    **type_updates, version=F("version") + 1, modified_at=now
                )
                self._assert_locked(updated, row)
            if artifact_fields:
                row.artifact.version += 1
            if type_updates:
                row.version += 1

            audit_artifacts = (
                run_context.audit_artifacts
                if run_context is not None
                else self._audit_artifacts
            )
            if audit_artifacts:
                self._audit(
                    ctx,
                    operation=AuditEntry.OP_ATTRIBUTE_MIGRATION_APPLY,
                    entity_type="Artifact",
                    entity_id=row.artifact_id,
                    details={
                        "run_id": str(run.id),
                        "plan_id": run.plan_id,
                        "fields": sorted({name for _is_custom, name in changes}),
                    },
                )

    @staticmethod
    def _assert_locked(updated_rows: int, row: Any) -> None:
        if updated_rows == 0:
            raise _StepAbort(
                f"optimistic-lock conflict on artifact {row.artifact_id}: "
                "row changed since the plan was read"
            )

    def _restore_snapshot(self, ctx, snapshot: Any) -> bool:
        from persistence.custom_fields import validate_custom_fields

        artifact = Artifact.objects.filter(id=snapshot.artifact_id).first()
        if artifact is None:
            return False
        type_updates: dict[str, Any] = {}
        artifact_updates: dict[str, Any] = {}
        try:
            carrier_model = self._model_for(str(artifact.artifact_type))
        except MigrationPlanError:
            carrier_model = None
        for name, before in (snapshot.model_fields or {}).items():
            carrier = self._field_carrier(
                carrier_model if carrier_model is not None else Artifact, name
            )
            if carrier is None:
                continue
            if carrier == "type" and carrier_model is not None:
                type_updates[name] = before
            elif name in _ARTIFACT_ACTOR_FIELDS:
                # The snapshot stored the FK id (see ``_persist``); restore it
                # onto the ``<name>_id`` column.
                artifact_updates[f"{name}_id"] = before
            else:
                artifact_updates[name] = before
        custom_fields = snapshot.custom_fields
        if custom_fields is not None:
            validate_custom_fields(custom_fields)
        now = timezone.now()
        with transaction.atomic():
            # Every restore write is verified by its row count (H-239): a
            # zero-row UPDATE means the target is gone or was reshaped since
            # the run, and returning True over it reported a rollback that
            # never happened.
            restored_rows: dict[str, int] = {}
            if custom_fields is not None:
                restored_rows["custom_fields"] = Artifact.objects.filter(
                    id=snapshot.artifact_id
                ).update(
                    custom_fields=custom_fields, version=F("version") + 1, modified_at=now
                )
            if type_updates and carrier_model is not None:
                restored_rows["model_fields"] = carrier_model.objects.filter(
                    artifact_id=snapshot.artifact_id
                ).update(**type_updates, version=F("version") + 1, modified_at=now)
            if artifact_updates:
                restored_rows["artifact_fields"] = Artifact.objects.filter(
                    id=snapshot.artifact_id
                ).update(**artifact_updates, version=F("version") + 1, modified_at=now)
            if not restored_rows:
                # Nothing was even attempted: never audit or report a restore.
                return False
            missed = sorted(
                target for target, updated in restored_rows.items() if updated == 0
            )
            if missed:
                # Abort this artifact's whole restore (the savepoint rolls it
                # back) instead of committing a half-restored row and calling
                # it restored; the caller records the failure.
                raise _StepAbort(
                    f"rollback could not restore {', '.join(missed)} on artifact "
                    f"{snapshot.artifact_id}"
                )
            self._audit(
                ctx,
                operation=AuditEntry.OP_ATTRIBUTE_MIGRATION_ROLLBACK,
                entity_type="Artifact",
                entity_id=snapshot.artifact_id,
                details={
                    "run_id": str(snapshot.run_id),
                    "fields": sorted(snapshot.model_fields or {}),
                },
            )
        return True

    # ------------------------------------------------------------------
    # Report helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sample(row, ref, before, after, status, reason) -> dict[str, Any]:
        artifact_id = str(row.artifact_id) if row is not None else None
        workspace_id = (
            str(row.artifact.workspace_id)
            if row is not None and row.artifact.workspace_id
            else None
        )
        prefix = "custom_fields" if ref.get("kind") == REF_CUSTOM_FIELD else "model_field"
        return {
            "artifact_id": artifact_id,
            "workspace_id": workspace_id,
            "field": f"{prefix}.{ref['name']}",
            "before": _json_safe(before),
            "after": _json_safe(after),
            "status": status,
            "reason": reason,
        }

    @staticmethod
    def _append_sample(outcome: dict[str, Any], record: dict[str, Any]) -> None:
        if len(outcome["changes"]) < MAX_SAMPLES:
            outcome["changes"].append(record)

    def _record_skip(self, outcome, row, ref, reason: str) -> None:
        outcome["counts"]["skipped"] += 1
        if isinstance(ref, dict):
            self._append_sample(
                outcome, self._sample(row, ref, None, None, _STATUS_SKIPPED, reason)
            )

    def _record_failure(self, outcome, row, ref, message: str) -> None:
        outcome["counts"]["failed"] += 1
        if len(outcome["errors"]) < MAX_SAMPLES:
            outcome["errors"].append({"field": str(ref), "message": message})
        if isinstance(ref, dict) and row is not None:
            self._append_sample(
                outcome, self._sample(row, ref, None, None, _STATUS_FAILED, message)
            )

    # ------------------------------------------------------------------
    # Definition helpers
    # ------------------------------------------------------------------

    def _read_definition(self, ctx, item_type: str, target: dict[str, Any]) -> list[dict[str, Any]]:
        if target["kind"] == "global":
            payload = self._definitions.get_global(ctx, item_type, target["preset"])
        else:
            payload = self._definitions.resolve(ctx, item_type, target["id"])
        return stored_attributes({"attributes": payload.get("attributes", [])})

    def _save_definition(
        self, ctx, item_type: str, target: dict[str, Any], attributes: list[dict[str, Any]]
    ) -> None:
        if target["kind"] == "global":
            self._definitions.update_global(ctx, item_type, target["preset"], attributes)
        else:
            self._definitions.update_workspace(ctx, item_type, target["id"], attributes)

    # ------------------------------------------------------------------
    # Link / expression helpers
    # ------------------------------------------------------------------

    def _link_resolver(
        self, row: Any, step: dict[str, Any]
    ) -> Callable[[Any], TransformOutcome] | None:
        via = step.get("via") or {}
        if not via:
            return None

        def _resolve(_value: Any) -> TransformOutcome:
            resolved = self._resolve_link_value(row, via)
            if resolved is _EMPTY:
                if step.get("fallback") is not None:
                    return TransformOutcome(APPLIED, step["fallback"], "link fallback")
                return TransformOutcome(SKIPPED, None, "no linked source value")
            return TransformOutcome(APPLIED, resolved, "linked value")

        return _resolve

    def _resolve_link_value(self, row: Any, via: dict[str, Any]) -> Any:
        from persistence.models import TraceLink

        link_type = via.get("link_type")
        if not isinstance(link_type, str) or not link_type:
            raise _StepAbort("'via.link_type' is required for link derivation")
        direction = via.get("direction", "outgoing")
        if direction not in ("outgoing", "incoming"):
            raise _StepAbort("'via.direction' must be 'outgoing' or 'incoming'")
        source_attr = via.get("source_attr")
        if not isinstance(source_attr, str) or not source_attr:
            raise _StepAbort("'via.source_attr' is required for link derivation")
        query = (
            TraceLink.objects.filter(source_id=row.artifact_id, link_type=link_type)
            if direction == "outgoing"
            else TraceLink.objects.filter(target_id=row.artifact_id, link_type=link_type)
        )
        link = (
            query.select_related("target", "source")
            .order_by("id")
            .first()
        )
        if link is None:
            return _EMPTY
        other = link.target if direction == "outgoing" else link.source
        return self._read_artifact_attribute(other, source_attr)

    def _read_artifact_attribute(self, artifact: Any, name: str) -> Any:
        """Read *name* off a linked Artifact, its type entity or custom_fields.

        ``artifact_system_fields``/``Artifact`` only cover the cross-cutting
        columns; ``priority``'s documented source (spec §8.2) is
        ``StakeholderNeed.moscow_priority``, a *type-model* column. Resolving the
        type entity here is what makes ``derive_from_link`` reach it.
        """
        custom = artifact.custom_fields or {}
        if name in custom:
            return custom[name]
        carrier = self._field_carrier(type(artifact), name)
        if carrier is not None:
            return getattr(artifact, name)
        try:
            model = self._model_for(str(artifact.artifact_type))
        except MigrationPlanError:
            return _EMPTY
        entity = model.objects.filter(artifact_id=artifact.id).first()
        if entity is None:
            return _EMPTY
        carrier = self._field_carrier(type(entity), name)
        if carrier == "type":
            return getattr(entity, name)
        return _EMPTY

    def _backfill_value(self, row: Any, step: dict[str, Any]) -> Any:
        strategy = step["value_strategy"]
        if strategy == STRATEGY_CONSTANT:
            return step.get("value") if step.get("value") is not None else _EMPTY
        if strategy == STRATEGY_EXPRESSION:
            expression = step.get("expression")
            if not isinstance(expression, str) or not expression.strip():
                raise _StepAbort("'expression' is required for value_strategy=expression")
            return self._render_expression(row, expression)
        if strategy == STRATEGY_DERIVE_FROM_LINK:
            via = step.get("via") or {}
            if not via:
                raise _StepAbort("'via' is required for value_strategy=derive_from_link")
            resolved = self._resolve_link_value(row, via)
            if resolved is _EMPTY:
                return step.get("fallback") if step.get("fallback") is not None else _EMPTY
            return resolved
        if strategy == STRATEGY_SEQUENCE:
            # Issue #932: allocate the next local readable uid for the row's
            # (workspace, item_type) with the same monotonic, non-recycling
            # allocator the create path uses. Fail closed unless the target
            # really is the uid column — writing a REQ-NNN value into an
            # arbitrary field would be a silent data corruption.
            target = step.get("target") or {}
            if target.get("name") != "uid":
                raise _StepAbort(
                    "value_strategy=sequence is only valid for target name 'uid'"
                )
            from application.local_uid import generate_local_uid

            generated = generate_local_uid(type(row).__name__, row.artifact.workspace_id)
            return generated if generated is not None else _EMPTY
        raise _StepAbort(f"unknown value_strategy {strategy!r}")

    def _render_expression(self, row: Any, expression: str) -> Any:
        """Render a ``{field}`` template against the row's values (no ``eval``).

        Delegates to the extracted :class:`ExpressionRenderer`; the signature
        stays on the facade so existing private callers and tests are intact.
        """
        return ExpressionRenderer(artifact_model=Artifact).render(row, expression)

__all__ = [
    "AttributeMigrationConflict",
    "AttributeMigrationNotFound",
    "AttributeMigrationService",
]
