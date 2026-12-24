"""
COMP-RA-001 HttpEndpointController — views_governance_dto — module-level DTO and
list-query helpers extracted from views_governance.py.

Pure ORM -> dict translation and in-memory list-query filtering for the governance
ViewSets. Behaviour is unchanged from the former definitions in views_governance.py;
views_governance re-exports every name so the public/private import surface and the
views.py facade stay identical.
"""
from __future__ import annotations

from typing import Any

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response

from application.artifact_attribute_gateway import artifact_system_fields
from application.main_goal_service import main_goal_title
from link_types.defaults import (
    default_decomposition_link_type,
    default_trace_link_type,
)
from rest_api.serializers import build_error_response

from .views_common import (
    _artifact_custom_fields,
)


# ---------------------------------------------------------------------------
# DTO helper functions — ORM → dict for serializers
# Pure translation, no business logic (REQ-L3-RA001-004)
# ---------------------------------------------------------------------------


def _result_summary(test_run: Any) -> dict:
    """Compute result summary from a TestRun's results."""
    results = list(getattr(test_run, "_prefetched_results", test_run.results.all() if hasattr(test_run, "results") else []))
    total = len(results)
    passed = sum(1 for r in results if r.status == "passed")
    failed = sum(1 for r in results if r.status == "failed")
    blocked = sum(1 for r in results if r.status == "blocked")
    not_run = sum(1 for r in results if r.status == "not_run")
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "blocked": blocked,
        "not_run": not_run,
    }



def _test_run_to_dict(tr: Any) -> dict[str, Any]:
    """Convert TestRun ORM object to serializer-compatible dict."""
    return {
        "id": str(tr.id),
        "workspace_id": str(tr.workspace_id),
        "name": tr.name,
        "uid": getattr(tr, "uid", None),
        "status": tr.status,
        "ci_job_id": getattr(tr, "ci_job_id", ""),
        "started_at": tr.started_at,
        "finished_at": tr.finished_at,
        "result_summary": _result_summary(tr),
        "version": tr.version,
        "created_at": tr.created_at,
        "updated_at": tr.modified_at,
    }



def _test_run_result_to_dict(r: Any) -> dict[str, Any]:
    """Convert TestRunResult ORM object to serializer-compatible dict.

    REQ-L1-035 (A.6): The ``testcase`` (nested id+title), ``result``,
    ``notes`` and ``executed_by`` keys carry the spec'd GET-endpoint shape
    so the frontend UI-chain can render them directly. The legacy flat
    fields (``test_case_id``, ``test_case_title``, ``status``, ``message``)
    are kept on the wire for backwards compatibility with the existing
    addResult / addResultsBulk POST callers.
    """
    # ``test_case`` FK can be null (ON DELETE SET NULL when a TestCase is
    # removed); fall back to the historical ``test_case_title`` string so
    # the UI still has a human-readable label.
    test_case = getattr(r, "test_case", None)
    testcase_payload: dict[str, Any] = {
        "id": str(test_case.id) if test_case and test_case.id else None,
        "title": (
            test_case.title
            if test_case and getattr(test_case, "title", "")
            else getattr(r, "test_case_title", "")
        ),
    }
    # ``created_by`` is the AuditableModel FK; it doubles as the
    # ``executed_by`` proxy because the result has no dedicated executor
    # column. Returns the username string (frontend renders it as a label).
    created_by = getattr(r, "created_by", None)
    executed_by = (
        getattr(created_by, "username", None)
        if created_by is not None
        else None
    )
    return {
        "id": str(r.id),
        "test_run_id": str(r.test_run_id),
        # Legacy flat fields (kept for backwards compat with existing callers)
        "test_case_id": str(r.test_case_id) if r.test_case_id else None,
        "test_case_title": getattr(r, "test_case_title", ""),
        "status": r.status,
        "message": getattr(r, "message", ""),
        # Spec'd nested fields (A.6)
        "testcase": testcase_payload,
        "result": r.status,
        "notes": getattr(r, "message", ""),
        # Shared timestamps / metadata
        "duration_ms": getattr(r, "duration_ms", None),
        "executed_at": r.executed_at,
        "executed_by": executed_by,
        "version": r.version,
        "created_at": r.created_at,
    }



_TRUE_TOKENS = frozenset({"true", "1", "yes", "on"})

_FALSE_TOKENS = frozenset({"false", "0", "no", "off"})



def _coerce_bool(value: Any) -> bool:
    """Coerce a JSON/form value into a bool, mirroring DRF BooleanField.

    Raises ``ValueError`` for values that are not recognizable booleans so the
    caller can return a 400 instead of silently treating them as truthy.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int,)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUE_TOKENS:
            return True
        if token in _FALSE_TOKENS:
            return False
    raise ValueError(f"Cannot coerce {value!r} to bool")



def _workspace_to_dict(ws: Any) -> dict[str, Any]:
    """Convert Workspace ORM object to serializer-compatible dict.

    ``terminology_profile`` is resolved from the optional
    ``WorkspacePresetConfig`` companion (defaults to ``"se_mode"`` when no
    preset config has been provisioned yet).
    """
    terminology_profile = "se_mode"
    preset_config = getattr(ws, "preset_config", None)
    if preset_config is not None:
        terminology_profile = getattr(
            preset_config, "terminology_profile", terminology_profile
        )
    return {
        "id": str(ws.id),
        "name": ws.name,
        # #2297: the column existed (migration 0058_workspace_description) but
        # was missing from this projection, so neither list nor retrieve ever
        # emitted the key. Blank is the model default, hence ``or ""``.
        "description": getattr(ws, "description", "") or "",
        "preset": ws.preset or {},
        "ai_prompts": getattr(ws, "ai_prompts", {}),
        # #989: an empty column falls back to the deployment default, not a
        # hardcoded literal.
        "decomposition_link_type": (
            getattr(ws, "decomposition_link_type", "") or default_decomposition_link_type()
        ),
        "default_link_type": (
            getattr(ws, "default_link_type", "") or default_trace_link_type()
        ),
        "goals_enabled": getattr(ws, "goals_enabled", False),
        "goals_ai_enabled": getattr(ws, "goals_ai_enabled", False),
        # #1266: version-binding mode for glossary reference tokens.
        "glossary_reference_mode": getattr(ws, "glossary_reference_mode", "pinned")
        or "pinned",
        "terminology_profile": terminology_profile,
        "language": (ws.preset or {}).get("language", "de"),  # REQ-013: language stored in preset blob
        # S7 (spec §7.6): the AI language is a dedicated column, not part of
        # the UI preset blob -- the UI language and the AI language are
        # deliberately independent.
        "ai_language": getattr(ws, "ai_language", "") or "auto",
        "theme": (ws.preset or {}).get("theme", "dark"),  # #568: theme stored in preset blob, mirrors language
        "is_active": getattr(ws, "is_active", True),
        "closed_at": ws.closed_at.isoformat() if getattr(ws, "closed_at", None) else None,
        "closed_by": str(ws.closed_by_id) if getattr(ws, "closed_by_id", None) else None,
        "version": ws.version,
        "created_at": ws.created_at,
        "updated_at": ws.modified_at,
    }



def _adr_to_dict(adr: Any) -> dict[str, Any]:
    """Convert Adr ORM object to serializer-compatible dict."""
    return {
        "id": str(adr.id),
        "workspace_id": str(adr.workspace_id),
        # #1763: the Inspector's comment panel is Artifact-addressed, so every
        # artifact-backed entity response carries the backing Artifact id.
        "artifact_id": (
            str(adr.artifact_id) if getattr(adr, "artifact_id", None) else None
        ),
        "title": adr.title,
        "description": getattr(adr, "description", ""),
        "context": getattr(adr, "context", ""),
        "decision": getattr(adr, "decision", ""),
        "consequences": getattr(adr, "consequences", ""),
        "uid": getattr(adr, "uid", None),
        "status": getattr(adr, "status", "Draft"),
        "custom_fields": _artifact_custom_fields(adr),
        # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
        **artifact_system_fields(adr),
        "version": adr.version,
        "created_at": adr.created_at,
        "updated_at": adr.updated_at,
    }



def _test_plan_to_dict(test_plan: Any) -> dict[str, Any]:
    """Convert a TestPlan ORM object to a serializer-compatible dict."""
    return {
        "id": str(test_plan.id),
        "workspace_id": str(test_plan.workspace_id),
        # #1763: the Inspector's comment panel is Artifact-addressed.
        "artifact_id": (
            str(test_plan.artifact_id)
            if getattr(test_plan, "artifact_id", None)
            else None
        ),
        "title": test_plan.title,
        "description": getattr(test_plan, "description", ""),
        "test_levels": list(getattr(test_plan, "test_levels", []) or []),
        "entry_criteria": getattr(test_plan, "entry_criteria", ""),
        "exit_criteria": getattr(test_plan, "exit_criteria", ""),
        "risk_class": getattr(test_plan, "risk_class", "medium"),
        "environments": list(getattr(test_plan, "environments", []) or []),
        "uid": getattr(test_plan, "uid", None),
        "status": getattr(test_plan, "status", "Entwurf"),
        "custom_fields": _artifact_custom_fields(test_plan),
        # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
        **artifact_system_fields(test_plan),
        "version": test_plan.version,
        "created_at": test_plan.created_at,
        "updated_at": test_plan.modified_at,
    }



def _risk_to_dict(risk: Any) -> dict[str, Any]:
    """Convert Risk ORM object to serializer-compatible dict."""
    return {
        "id": str(risk.id),
        "workspace_id": str(risk.workspace_id),
        # #1763: see _adr_to_dict — comment-panel parity for the ARTIFACT id.
        "artifact_id": (
            str(risk.artifact_id) if getattr(risk, "artifact_id", None) else None
        ),
        "title": risk.title,
        "description": getattr(risk, "description", ""),
        "probability": getattr(risk, "probability", "low"),
        "impact": getattr(risk, "impact", "low"),
        "risk_score": getattr(risk, "risk_score", 1),
        # REQ-L1-029 (FMEA): Risk Priority Number, computed property on the model.
        "rpn": getattr(risk, "rpn", risk.risk_score),
        # SPEC-reaction-rules 7.4: severity may legitimately be empty
        # ("nicht bewertet"); the enum is nullable, so no invented fallback.
        "severity": getattr(risk, "severity", None),
        # AC-5 / Task 15: names of computed attributes kept as manual
        # overrides, stored on the backing Artifact. Read-only wire field;
        # the reset-override action is the only supported write path.
        "manual_overrides": list(
            getattr(getattr(risk, "artifact", None), "manual_overrides", None) or []
        ),
        "category": getattr(risk, "category", "technical"),
        # Attribut v3 WS7 (#940): legacy free-text owner column, renamed to
        # owner_name so the Artifact-level owner Actor FK (below) is no longer
        # shadowed. Kept readable for clients that still edit the free text.
        "owner_name": getattr(risk, "owner_name", ""),
        "owner_user_id": str(risk.owner_user_id) if getattr(risk, "owner_user_id", None) else None,
        "owner_user_display": getattr(risk.owner_user, "email", None) if getattr(risk, "owner_user_id", None) else None,
        "detection": getattr(risk, "detection", 5),
        "mitigation_strategy": getattr(risk, "mitigation_strategy", ""),
        "uid": getattr(risk, "uid", None),
        "status": getattr(risk, "status", "Identified"),
        "custom_fields": _artifact_custom_fields(risk),
        # Attribut v3 WS2/WS7 (#936/#940): Artifact-level system fields, actor
        # wire form. Risk is wired now that the legacy column no longer shadows.
        **artifact_system_fields(risk),
        "version": risk.version,
        "created_at": risk.created_at,
        "updated_at": risk.updated_at,
    }



def _milestone_to_dict(milestone: Any) -> dict[str, Any]:
    """Convert a ``Milestone`` ORM row to the serializer-compatible dict.

    The wire key for the house ``modified_at`` column is ``updated_at``, but
    ``Milestone`` keeps its own ``updated_at`` column next to it (Plan B B6-T1
    published both). ``target_date`` stays a ``date`` so DRF renders it as
    ISO-8601; ``audit_snapshot`` is passed through unchanged.
    """
    return {
        "id": str(milestone.id),
        "workspace_id": str(milestone.workspace_id),
        "name": milestone.name,
        "review_type": milestone.review_type,
        "target_date": milestone.target_date,
        "status": milestone.status,
        "baseline_id": (
            str(milestone.baseline_id)
            if getattr(milestone, "baseline_id", None)
            else None
        ),
        "audit_snapshot": getattr(milestone, "audit_snapshot", None),
        "version": milestone.version,
        "created_at": milestone.created_at,
        "updated_at": getattr(milestone, "updated_at", None)
        or getattr(milestone, "modified_at", None),
    }



def _goal_to_dict(goal: Any) -> dict[str, Any]:
    """Convert Goal ORM object to serializer-compatible dict (Task 6).

    Task 12: the `status` column is dropped. ``getattr(goal, "status", ...)``
    still picks up an in-memory value a service-layer caller already
    resolved (e.g. GoalService.transition_status's post-transition
    correction) -- only the *default* used to be the bug: a raw ORM instance
    (GoalService.get()/list_current(), never corrected) has no ``.status``
    attribute at all, so ``getattr`` silently returned the hardcoded literal
    "Entwurf" regardless of the item's real state. The fallback now resolves
    the engine seam instead (batched by the list() call sites via
    _resolve_goal_statuses, to avoid one query per row).
    """
    from workflow import state_reader

    resolved_status = getattr(goal, "status", None) or state_reader.current_state(
        "Goal", goal.id
    ) or state_reader.initial_state("Goal")
    return {
        "id": str(goal.id),
        "workspace_id": str(goal.workspace_id),
        # REQ-016 / UI concept ch. 12.11 — see _arch_to_dict for the rationale.
        "artifact_id": str(goal.artifact_id) if getattr(goal, "artifact_id", None) else None,
        "lineage_id": str(goal.lineage_id),
        "sequence_number": goal.sequence_number,
        "title": goal.title,
        "description": getattr(goal, "description", ""),
        "status": resolved_status,
        # REQ-L2-AS-037 / Epic #934 WS1: extended attributes live on the backing
        # Artifact. Goal responses omitted the key entirely, so the read side of
        # a custom-field write looked like it had been dropped.
        "custom_fields": _artifact_custom_fields(goal),
        # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
        **artifact_system_fields(goal),
        "version": goal.version,
        "created_at": goal.created_at,
        "updated_at": goal.updated_at,
    }



def _main_goal_to_dict(main_goal: Any) -> dict[str, Any]:
    """Convert MainGoal ORM object to serializer-compatible dict (Task 6).

    Task 12: see ``_goal_to_dict``'s docstring — identical fix.
    """
    from workflow import state_reader

    resolved_status = getattr(main_goal, "status", None) or state_reader.current_state(
        "MainGoal", main_goal.id
    ) or state_reader.initial_state("MainGoal")
    return {
        "id": str(main_goal.id),
        "workspace_id": str(main_goal.workspace_id),
        # #1763: see _adr_to_dict — comment-panel parity for the ARTIFACT id.
        "artifact_id": (
            str(main_goal.artifact_id)
            if getattr(main_goal, "artifact_id", None)
            else None
        ),
        "sequence_number": main_goal.sequence_number,
        # #2492: MainGoal has no title column; expose the derived one so a
        # generic artifact list can address the row (the full text is content).
        "title": main_goal_title(main_goal.content),
        "content": main_goal.content,
        "source": getattr(main_goal, "source", "manual"),
        "generated_from_goal_ids": list(getattr(main_goal, "generated_from_goal_ids", []) or []),
        "status": resolved_status,
        "version": main_goal.version,
        "created_at": main_goal.created_at,
        "updated_at": main_goal.updated_at,
    }



def _resolve_goal_statuses(items: list, item_type: str) -> None:
    """Batch-resolve and set ``.status`` in-memory on every item (Task 12).

    Must run before ``_apply_list_query_params`` (whose ``?status=`` filter
    reads ``getattr(i, "status", None)``) and before ``_goal_to_dict``/
    ``_main_goal_to_dict`` build the response -- one engine query for the
    whole page instead of one per row.
    """
    from workflow import state_reader

    if not items:
        return
    states = state_reader.current_states(item_type, (i.id for i in items))
    initial_state = state_reader.initial_state(item_type)
    for item in items:
        item.status = states.get(str(item.id)) or initial_state



def _issue_to_dict(issue: Any) -> dict[str, Any]:
    """Convert Issue ORM object to serializer-compatible dict."""
    return {
        "id": str(issue.id),
        "workspace_id": str(issue.workspace_id),
        # #1763: see _adr_to_dict — comment-panel parity for the ARTIFACT id.
        "artifact_id": (
            str(issue.artifact_id) if getattr(issue, "artifact_id", None) else None
        ),
        "title": issue.title,
        "description": getattr(issue, "description", ""),
        "severity": getattr(issue, "severity", "medium"),
        "category": getattr(issue, "category", "defect"),
        "uid": getattr(issue, "uid", None),
        "status": getattr(issue, "status", "open"),
        "tags": issue.tags if isinstance(issue.tags, list) else [],
        # Task 20 finding: see IssueSerializer.due_date — the GET side of the
        # same silent-discard gap (the value was never even readable).
        "due_date": getattr(issue, "due_date", None),
        "custom_fields": _artifact_custom_fields(issue),
        # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
        **artifact_system_fields(issue),
        # GH-737 follow-up audit: `version` was the one field IssueSerializer
        # declares (read-only, LOCK_VERSION_HELP_TEXT) that this dict never
        # supplied. DRF silently drops a missing read-only field instead of
        # erroring, so every Issue response shipped without the lock counter
        # while the OpenAPI schema and the frontend `Issue` type both declared
        # it as present — and GET /issues/{id}/versions/ kept handing out
        # version numbers the entity payload could not be correlated with.
        # Every other versioned entity's _*_to_dict already includes it.
        "version": issue.version,
        "created_at": issue.created_at,
        "updated_at": issue.updated_at,
    }



def _cr_to_dict(
    cr: Any, affected_item_ids: list[str] | None = None
) -> dict[str, Any]:
    """Convert ChangeRequest ORM object to serializer-compatible dict (REQ-157).

    ``affected_item_ids`` is supplied by the caller from the batched
    :meth:`ChangeRequestService.affected_item_ids_by_change_request` read
    (AUD-002) — this function never queries the affected-item table itself.
    """
    return {
        "id": str(cr.id),
        "workspace_id": str(cr.workspace_id),
        # #1763 parity / audit 2026-11-15 §5.3: every artifact-backed entity
        # response carries the backing Artifact id. Without it a client cannot
        # tell which Artifact a ChangeRequest owns (comment/trace/version
        # panels are Artifact-addressed).
        "artifact_id": (
            str(cr.artifact_id) if getattr(cr, "artifact_id", None) else None
        ),
        "title": cr.title,
        "description": getattr(cr, "description", ""),
        "impact_assessment": getattr(cr, "impact_assessment", ""),
        # Spec 2026-11-28 §4.4 / S5.5: the addendum's audited justification is
        # part of the CR read contract so a client can round-trip it.
        "impact_override_reason": getattr(cr, "impact_override_reason", "") or "",
        "change_reason": getattr(cr, "change_reason", ""),
        "status": getattr(cr, "status", "draft"),
        "requestor_id": str(cr.requestor_id) if cr.requestor_id else None,
        "assigned_reviewer_id": str(cr.assigned_reviewer_id) if cr.assigned_reviewer_id else None,
        # #2009 (AUD-002): the persisted impact set, read once per page/CR by
        # the view through the service instead of per serializer row.
        "affected_item_ids": [str(item_id) for item_id in (affected_item_ids or [])],
        # REQ-L2-AS-037 / Epic #934 WS1: see _goal_to_dict — the extended
        # attributes on the backing Artifact were never read back.
        "custom_fields": _artifact_custom_fields(cr),
        # Attribut v3 WS2 (#936): Artifact-level system fields, actor wire form.
        **artifact_system_fields(cr),
        "version": cr.version,
        "created_at": cr.created_at,
        "updated_at": cr.updated_at,
    }


def _cr_detail_to_dict(
    cr: Any, affected_item_ids: list[str] | None = None
) -> dict[str, Any]:
    """``_cr_to_dict`` plus the structured-impact fields (retrieve only).

    Spec 2026-11-28 §4.6 / S3.7: ``impact_summary`` and its provenance are
    read-only detail fields. They are added here — not in the shared
    ``_cr_to_dict`` — so ``GET /api/v1/change-requests/`` never grows an impact
    payload per row.
    """
    data = _cr_to_dict(cr, affected_item_ids)
    data["impact_summary"] = getattr(cr, "impact_summary", "") or ""
    data["summary_run_id"] = getattr(cr, "summary_run_id", None)
    data["impact_source"] = getattr(cr, "impact_source", "none") or "none"
    data["impact_generated_at"] = getattr(cr, "impact_generated_at", None)
    return data


def _cr_affected_item_ids(svc: Any, cr: Any, ctx: Any) -> list[str]:
    """Read one CR's affected-item ids through the batched service method.

    Kept next to ``_cr_to_dict`` so every single-CR response (create, update,
    retrieve, transition) publishes the same value the list page does.
    """
    grouped = svc.affected_item_ids_by_change_request([cr.id], ctx) or {}
    return list(grouped.get(cr.id, ()))


def _cr_page_to_dicts(svc: Any, page: list, ctx: Any) -> list[dict[str, Any]]:
    """Serialise a whole CR page with ONE affected-item query (AUD-002).

    The per-row read that used to sit in ``ChangeRequestSerializer`` cost one
    query per ChangeRequest; the service returns the ids of the whole page in a
    single grouped query, keyed by ChangeRequest id.
    """
    grouped = svc.affected_item_ids_by_change_request([cr.id for cr in page], ctx) or {}
    return [_cr_to_dict(cr, grouped.get(cr.id, ())) for cr in page]

# ---------------------------------------------------------------------------
# List-query helpers for in-memory pagination (Goal/MainGoal ViewSets, #236)
# ---------------------------------------------------------------------------


def _apply_list_query_status(items: list, params: Any, status_field: str) -> list:
    """Stage 1: ``?status=`` equality filter on ``status_field``."""
    status_value = params.get("status")
    if not status_value:
        return items
    return [i for i in items if getattr(i, status_field, None) == status_value]



def _apply_list_query_source(items: list, params: Any, source_field: str | None) -> list:
    """Stage 2: ``?source=`` equality filter, only when ``source_field`` is set."""
    if not source_field:
        return items
    source_value = params.get("source")
    if not source_value:
        return items
    return [i for i in items if getattr(i, source_field, None) == source_value]



def _apply_list_query_search(items: list, params: Any, search_fields: tuple[str, ...]) -> list:
    """Stage 3: case-insensitive substring search across ``search_fields``."""
    search_value = params.get("search")
    if not search_value or not search_fields:
        return items
    needle = search_value.lower()
    return [
        i
        for i in items
        if any(needle in (getattr(i, f, "") or "").lower() for f in search_fields)
    ]



def _apply_list_query_ordering(
    items: list, params: Any, ordering_fields: tuple[str, ...], lang: str
) -> tuple[list | None, Response | None]:
    """Stage 4: ``?ordering=`` sort; an unknown field answers HTTP 400."""
    ordering_value = params.get("ordering")
    if not ordering_value:
        return items, None
    descending = ordering_value.startswith("-")
    field = ordering_value[1:] if descending else ordering_value
    if field not in ordering_fields:
        return None, Response(
            build_error_response(
                "VALIDATION_ERROR",
                lang,
                message=f"Invalid ordering field '{field}'. "
                f"Allowed: {sorted(ordering_fields)}",
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    return sorted(items, key=lambda i: getattr(i, field, None) or "", reverse=descending), None



def _apply_list_query_limit(
    items: list, params: Any, lang: str
) -> tuple[list | None, Response | None]:
    """Stage 5: ``?limit=`` cap; negative or unparseable answers HTTP 400."""
    limit_value = params.get("limit")
    if limit_value is None:
        return items, None
    try:
        limit = int(limit_value)
    except (TypeError, ValueError):
        limit = -1
    if limit < 0:
        return None, Response(
            build_error_response(
                "VALIDATION_ERROR",
                lang,
                message="'limit' must be a non-negative integer",
            ),
            status=status.HTTP_400_BAD_REQUEST,
        )
    return items[:limit], None



def _apply_list_query_params(
    items: list,
    request: Request,
    lang: str,
    *,
    search_fields: tuple[str, ...] = (),
    ordering_fields: tuple[str, ...] = (),
    status_field: str = "status",
    source_field: str | None = None,
) -> tuple[list | None, Response | None]:
    """Apply ``?status=``/``?source=``/``?search=``/``?ordering=``/``?limit=``.

    fix #236: GoalViewSet.list()/MainGoalViewSet.list() fetch every current
    version via the service layer and hand the plain in-memory list straight
    to ``_paginate`` — no query parameter besides ``workspace_id`` was ever
    read, so status/source/search/ordering/limit were silently ignored.
    ``_paginate`` (via ``StandardPagination``) only understands ``page``/
    ``page_size``, not the ad-hoc filtering/sorting/limit contract the API
    consumers expect, so this centralises it for both ViewSets rather than
    duplicating the same filter loop twice.

    Runs as five ordered stages — status, source, search, ordering, limit
    (one private helper each). Every stage either narrows the in-memory list
    or yields the 400 error, so the response bodies stay unchanged.

    Returns ``(filtered_items, None)`` on success or ``(None, error_response)``
    when a parameter fails validation (HTTP 400) — callers should return the
    error response unchanged.
    """
    params = request.query_params

    items = _apply_list_query_status(items, params, status_field)
    items = _apply_list_query_source(items, params, source_field)
    items = _apply_list_query_search(items, params, search_fields)
    items, invalid = _apply_list_query_ordering(items, params, ordering_fields, lang)
    if invalid is not None:
        return None, invalid
    items, invalid = _apply_list_query_limit(items, params, lang)
    if invalid is not None:
        return None, invalid

    return items, None
