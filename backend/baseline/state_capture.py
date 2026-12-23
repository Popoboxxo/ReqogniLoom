"""
ARCH-L1-006 BaselineService — Full-State-Snapshot capture (REQ-L2-BL-012).

leaf_id: COMP-BL-001 (DeltaIndexBuilder) / COMP-BL-003 (BaselineStore)
req_id:  REQ-L2-BL-012 (Baseline Full-State-Snapshot)

Given the delta index tuples resolved for a Baseline, this module produces a
``{item_id: state_dict}`` mapping that captures the *complete* field-level
state of every referenced entity at Baseline creation time. Storing this state
alongside the version number enables:

  - Reconstructing "what did entity X look like in this baseline" without the
    audit log (REQ-L2-BL-012).
  - Field-level Baseline diffs (COMP-BL-002, DiffEngine).
  - An additive rollback (ADR-025): every field a rollback may write back has to
    be in the snapshot, and :mod:`baseline.restorable_fields` is the single
    source of truth for which captured keys those are (Plan F F4.1).

Glossary terms are captured twice in project/global scope (a pre-existing
duplication, finding R-F4-2): once as the ``glossary_term`` entry below and —
because a term may have a backing Artifact — once as a bare ``item`` hull. The
``item`` entry stays a hull; a rollback restores a glossary term from its
``glossary_term`` entry, which is the one that carries ``term``/``definition``/
``synonyms``/``abbreviation``.

Performance (ADR-L3-BL001-01 spirit, N+1 avoidance):
  Entities are grouped by ``entity_type`` and each type is fetched in a *single*
  batched query using ``id__in`` / ``artifact_id__in``. No per-item DB round
  trips are issued. For the "item" entity_type — where ``item_id`` is an
  Artifact UUID that may back a Requirement, ArchitectureElement,
  StakeholderNeed, TestCase, Adr, Risk, Issue, Goal or MainGoal — one query per
  candidate domain table is issued (a constant, independent of item count) plus
  one for the Artifact headers.

Tenant isolation:
  All *domain-row* queries (Requirement, StakeholderNeed, TestCase, Adr, Risk,
  Issue, Goal, MainGoal, Artifact, TraceLink, ...) go through the ``unscoped``
  manager with an explicit ``tenant_id`` filter, mirroring ``BaselineStore``
  and ``ScopeResolver`` — this module does not depend on a thread-local
  tenant context for those reads.

  The status lookups added in Datenmodell-Konsolidierung Phase 1
  (``_engine_status`` -> ``workflow.state_reader.current_states``) are the one
  exception: that seam reads via ``WorkflowItemState.objects``, the
  tenant-*scoped* manager, so it relies on an active ``TenantContext`` and
  ignores the explicit ``tenant_id`` threaded through this module. Both
  production entry points (``application.baseline_facade.BaselineFacade`` and
  ``ChangeRequestService``) always set ``TenantContext`` before reaching this
  code, so this holds in practice — but a caller that invokes
  ``capture_states`` without an active tenant context would not get an error:
  the Requirement/StakeholderNeed/TestCase/Adr/Risk/Issue/Goal/MainGoal rows
  would still be captured (those reads stay ``unscoped``), only their engine
  status would silently come back empty.

  Task 12 dropped the ``status`` column this fallback used to read. A row
  with no engine status now (both the "no active TenantContext" case above
  and the genuine "no WorkflowItemState row at all" case, e.g. a
  definition-less workspace) is captured at its type's fixed-preset initial
  state (``state_reader.initial_state``) instead of a frozen legacy value.
  This is an explicit, reviewed data-loss tradeoff, not a bug — see the Task
  12 report, Finding 2.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from application.base import ValidationError
from application.test_steps import normalize_steps
from baseline.types import DeltaIndexTuple
from persistence.custom_fields import coerce_custom_fields
from workflow import state_reader


def _normalized_steps(raw: Any) -> Any:
    try:
        return normalize_steps(raw)
    except ValidationError:
        return raw


def capture_states(
    delta_index: Iterable[DeltaIndexTuple],
    tenant_id: uuid.UUID,
) -> dict[str, dict[str, Any]]:
    """Return a ``{item_id: state_dict}`` map for the given delta index.

    REQ-L2-BL-012. Only entities that are found are included; missing rows are
    silently skipped (their entry simply gets a ``None`` state at persist time).

    Args:
        delta_index: The resolved (item_id, version, entity_type) tuples.
        tenant_id: Active tenant UUID for row-level isolation.

    Returns:
        Mapping from ``item_id`` (str) to a JSON-serializable state dict.
    """
    # Group item_ids by entity_type so each kind can be batch-fetched.
    by_type: dict[str, list[str]] = {}
    for t in delta_index:
        by_type.setdefault(t.entity_type, []).append(t.item_id)

    states: dict[str, dict[str, Any]] = {}

    if "item" in by_type:
        states.update(_capture_items(by_type["item"], tenant_id))
    if "trace_link" in by_type:
        states.update(_capture_trace_links(by_type["trace_link"], tenant_id))
    if "glossary_term" in by_type:
        states.update(_capture_glossary_terms(by_type["glossary_term"], tenant_id))
    if "icd" in by_type:
        states.update(_capture_icd_versions(by_type["icd"], tenant_id))
    if "test_run" in by_type:
        states.update(_capture_test_runs(by_type["test_run"], tenant_id))
    if "test_run_result" in by_type:
        states.update(_capture_test_run_results(by_type["test_run_result"], tenant_id))

    return states


# ---------------------------------------------------------------------------
# entity_type = "item" (Artifact-backed domain entities)
# ---------------------------------------------------------------------------


def _system_fields(row: dict[str, Any]) -> dict[str, Any]:
    """JSON-safe system fields of one ``Artifact`` ``values()`` row."""
    return {
        "owner": str(row["owner_id"]) if row["owner_id"] else None,
        "reporter": str(row["reporter_id"]) if row["reporter_id"] else None,
        "priority": row["priority"],
        "stakeholder": row["stakeholder"] or [],
    }


def capture_envelope_fields(
    artifact_id: uuid.UUID | None, tenant_id: uuid.UUID | None
) -> dict[str, Any]:
    """``custom_fields`` and system fields of one Artifact, in a single query.

    The content part of :func:`capture_artifact_envelope` for a version
    payload: bookkeeping (``sort_key``, ``lifecycle_status``, parent) is left
    out. An entity without a backing Artifact yields the empty values.
    """
    from persistence.models import Artifact

    row = None
    if isinstance(artifact_id, (uuid.UUID, str)):
        rows = Artifact.unscoped.filter(id=artifact_id)
        if isinstance(tenant_id, (uuid.UUID, str)):
            rows = rows.filter(tenant_id=tenant_id)
        row = rows.values(
            "custom_fields", "owner_id", "reporter_id", "priority", "stakeholder"
        ).first()
    if row is None:
        return {
            "custom_fields": {},
            "owner": None,
            "reporter": None,
            "priority": None,
            "stakeholder": [],
        }
    return {
        "custom_fields": coerce_custom_fields(row["custom_fields"]),
        **_system_fields(row),
    }


def capture_artifact_envelope(
    uuids: list[uuid.UUID], tenant_id: uuid.UUID
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, str],
    dict[str, dict[str, Any]],
]:
    """Batched Artifact header, lifecycle and system state for ``uuids``.

    Shared envelope of every artifact-backed entity. Kept in one helper so the
    two fixed-cost queries (header row shape and system fields) live next to
    each other instead of inside the long subtype-dispatch function; callers
    get the three maps unchanged (#refop4_84da7acfcb21d11a47f3).
    """
    from persistence.models import Artifact

    # Artifact headers — the shared envelope of every artifact-backed entity.
    # ``artifact_type`` doubles as a fallback discriminator; ``custom_fields``
    # and ``parent`` are real, user-visible state that no subtype table holds.
    # Datenmodell-Konsolidierung Task 24: ``lifecycle_status`` rides along in
    # this same query -- it used to be a per-entity mirror column, now it is
    # this shared Artifact envelope's own field (Decision D-3), so there is
    # no separate query needed to resolve it.
    artifact_header_by_id: dict[str, dict[str, Any]] = {}
    artifact_lifecycle: dict[str, str] = {}
    for (
        art_id,
        art_type,
        custom_fields,
        parent_id,
        lifecycle_status,
        sort_key,
    ) in (
        Artifact.unscoped.filter(id__in=uuids, tenant_id=tenant_id)
        .values_list(
            "id",
            "artifact_type",
            "custom_fields",
            "parent_id",
            "lifecycle_status",
            "sort_key",
        )
    ):
        artifact_header_by_id[str(art_id)] = {
            "artifact_type_raw": art_type,
            "custom_fields": custom_fields or {},
            "artifact_parent_id": str(parent_id) if parent_id else None,
            # P1 (V8): the persistent sibling position is part of the captured
            # state so a move shows up as a diff instead of being invisible.
            "sort_key": sort_key,
        }
        artifact_lifecycle[str(art_id)] = lifecycle_status

    # Plan F F4.1 (R-F4-1): the cross-cutting system fields (Attribut v3 WS2
    # #936) live on the same Artifact row but were invisible to a rollback.
    # Kept as a separate batched query on purpose: it is still O(1) per capture
    # (not per item), and it leaves the envelope query above -- whose row shape
    # is relied on by callers and tests -- untouched and single-purpose.
    # ``owner``/``reporter`` are flattened to plain UUID strings so the state
    # stays JSON-serializable.
    artifact_system_by_id: dict[str, dict[str, Any]] = {}
    for row in (
        Artifact.unscoped.filter(id__in=uuids, tenant_id=tenant_id)
        .values("id", "owner_id", "reporter_id", "priority", "stakeholder")
    ):
        artifact_system_by_id[str(row["id"])] = _system_fields(row)

    return artifact_header_by_id, artifact_lifecycle, artifact_system_by_id


def _capture_items(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for Artifact-backed items via batched queries.

    ``item_id`` is the Artifact UUID. The concrete domain entity is discovered
    by batch-querying each candidate table on ``artifact_id__in``. This is a
    fixed number of queries (one per candidate table plus one for the Artifact
    headers) regardless of how many items are captured.

    Issue #398: the captured field set is the *only* thing a baseline diff can
    ever see, because :mod:`baseline.diff_engine` compares snapshotted values
    rather than a version counter. A field that is not captured here is a field
    whose drift is structurally invisible — so every user-editable column of
    every artifact-backed entity belongs in this map. Before #398 the map was
    missing ``Requirement.acceptance_criteria`` / ``level``, the workflow
    ``status`` of TestCases, ``lifecycle_status`` (soft-delete) everywhere, the
    element re-parenting signal, ``Artifact.custom_fields`` (which is where
    user-defined attributes such as a "rationale" live) and, most severely, the
    entire content of ADRs / Risks / Issues / Goals — those fell through to the
    "bare artifact" branch and were snapshotted as ``{"artifact_type": "Adr"}``.
    """
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    from persistence.models import (
        ArchitectureElement,
        Requirement,
        StakeholderNeed,
        TestCase,
    )

    (
        artifact_header_by_id,
        artifact_lifecycle,
        artifact_system_by_id,
    ) = capture_artifact_envelope(uuids, tenant_id)

    states: dict[str, dict[str, Any]] = {}

    # Requirement
    requirements = list(
        Requirement.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    req_states = _engine_status("Requirement", [r.id for r in requirements])
    req_initial_state = state_reader.initial_state("Requirement")
    for req in requirements:
        states[str(req.artifact_id)] = {
            "artifact_type": "requirement",
            "uid": req.uid,
            "title": req.title,
            "description": req.description,
            # Plan F F4.1 (R-F4-1): the requirement attributes added by
            # #871/#583 and #1288/#1289. Without them a rollback would silently
            # drop the rationale and the structured acceptance criteria.
            "rationale": req.rationale,
            "source": req.source,
            "acceptance_criteria": req.acceptance_criteria,
            "acceptance_criteria_items": req.acceptance_criteria_items,
            "category": req.category,
            "status": req_states.get(str(req.id)) or req_initial_state,
            "type": req.type,
            "level": req.level,
            "level_source": req.level_source,
            # P2 (V2): "not allocatable" is a decision no trace link can carry,
            # so it lives on the Requirement and is editable through
            # ``RequirementService.update_requirement`` -- captured here so a
            # rollback can write it back (see baseline.restorable_fields).
            "allocation_intent": req.allocation_intent,
            # P2 (V4): the leaf-relative ladder key behind the integer ``level``
            # alias. Captured so the snapshot/diff is complete; it is derived by
            # ``application.tier_compute`` (single writer), so a rollback must
            # not write it (NON_RESTORABLE).
            # ADR-028 D11: once an item is released the *pinned* value wins, so
            # a baseline taken after a later re-allocation still shows the tier
            # the item had at release (spec §6).
            "tier_key": req.released_tier_key or req.tier_key,
            # The pin itself, captured for completeness; the release path is
            # its only writer, so a rollback must not restore it.
            "released_tier_key": req.released_tier_key,
            "complexity_fibonacci": req.complexity_fibonacci,
            "verification_method": req.verification_method,
            "suspect": req.suspect,
            "lifecycle_status": artifact_lifecycle.get(str(req.artifact_id), "active"),
            "version": req.version,
        }

    # ArchitectureElement
    for ae in ArchitectureElement.unscoped.filter(
        artifact_id__in=uuids, tenant_id=tenant_id
    ):
        states[str(ae.artifact_id)] = {
            "artifact_type": "architecture_element",
            "uid": ae.uid,
            "title": ae.title,
            "description": ae.description,
            "element_type": ae.element_type,
            "parent_id": str(ae.parent_id) if ae.parent_id else None,
            "asil_level": ae.asil_level,
            "make_or_buy": ae.make_or_buy,
            "suspect": ae.suspect,
            "lifecycle_status": artifact_lifecycle.get(str(ae.artifact_id), "active"),
            "version": ae.version,
        }

    # StakeholderNeed
    stakeholder_needs = list(
        StakeholderNeed.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    sn_states = _engine_status(
        "StakeholderNeed", [sn.id for sn in stakeholder_needs]
    )
    sn_initial_state = state_reader.initial_state("StakeholderNeed")
    for sn in stakeholder_needs:
        states[str(sn.artifact_id)] = {
            "artifact_type": "stakeholder_need",
            "uid": sn.uid,
            "title": sn.title,
            "description": sn.description,
            "category": sn.category,
            "status": sn_states.get(str(sn.id)) or sn_initial_state,
            "moscow_priority": sn.moscow_priority,
            "suspect": sn.suspect,
            "lifecycle_status": artifact_lifecycle.get(str(sn.artifact_id), "active"),
            "version": sn.version,
        }

    # TestCase
    test_cases = list(
        TestCase.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    tc_states = _engine_status("TestCase", [tc.id for tc in test_cases])
    tc_initial_state = state_reader.initial_state("TestCase")
    for tc in test_cases:
        states[str(tc.artifact_id)] = {
            "artifact_type": "test_case",
            "uid": tc.uid,
            "title": tc.title,
            "description": tc.description,
            # Issue #1564: typed on capture, so a legacy row and a typed row
            # of the same scenario yield the same baseline diff. A shape the
            # normaliser refuses is captured verbatim: a baseline must never
            # fail on data a human can still inspect.
            "steps": _normalized_steps(tc.steps),
            "test_type": tc.test_type,
            # #424 / #402: provenance and in-content review flag. Editable
            # content, so a rollback has to be able to read it back.
            "origin": tc.origin,
            "reviewed": tc.reviewed,
            "scenario_kind": tc.scenario_kind,
            "status": tc_states.get(str(tc.id)) or tc_initial_state,
            "suspect": tc.suspect,
            "lifecycle_status": artifact_lifecycle.get(str(tc.artifact_id), "active"),
            "version": tc.version,
        }

    states.update(
        _capture_application_entities(
            uuids, tenant_id, artifact_header_by_id, artifact_lifecycle
        )
    )

    # Document (Plan F F2-T1/T7, #1374). ADR-026 §11 makes the document a
    # baseline subject; without this branch it would fall through to the bare
    # ``{"artifact_type": "Document"}`` hull, so the whole markdown body and the
    # release freeze would be invisible to a diff and to a rollback. Keys
    # mirror ``DocumentService``'s snapshot fields plus the two workflow axes
    # (``status`` from the engine, ``lifecycle_status`` from the Artifact).
    from persistence.models import Document

    documents = list(
        Document.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    doc_states = _engine_status("Document", [doc.id for doc in documents])
    doc_initial_state = state_reader.initial_state("Document")
    for doc in documents:
        states[str(doc.artifact_id)] = {
            "artifact_type": (
                (artifact_header_by_id.get(str(doc.artifact_id)) or {}).get(
                    "artifact_type_raw"
                )
                or "Document"
            ),
            "uid": doc.uid,
            "title": doc.title,
            "kind": doc.kind,
            "description": doc.description,
            "body": doc.body,
            "doc_date": doc.doc_date.isoformat() if doc.doc_date else None,
            "frozen_at": doc.frozen_at.isoformat() if doc.frozen_at else None,
            "frozen_fields": list(doc.frozen_fields or []),
            # Phase G / #1374 S3: dual-source and projection bookkeeping. A
            # baseline diff shows when ownership or the confirmed projection
            # hash moved; a rollback must not write them back (see
            # ``restorable_fields``).
            "owner_mode": doc.owner_mode,
            "source_path": doc.source_path,
            "source_sha256": doc.source_sha256,
            "projection_mode": doc.projection_mode,
            "projected_sha256": doc.projected_sha256,
            "projected_version": doc.projected_version,
            "status": doc_states.get(str(doc.id)) or doc_initial_state,
            "lifecycle_status": artifact_lifecycle.get(str(doc.artifact_id), "active"),
            "version": doc.version,
        }

    # TestPlan (issue #2329). A TestPlan is a baseline subject like Document:
    # without this branch it would fall through to the bare
    # ``{"artifact_type": "TestPlan"}`` hull, so the whole strategy payload
    # would be invisible to a diff and to a rollback. Keys mirror
    # ``TestPlanService``'s snapshot fields plus the two workflow axes
    # (``status`` from the engine, ``lifecycle_status`` from the Artifact).
    from persistence.models import TestPlan

    test_plans = list(
        TestPlan.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    tp_states = _engine_status("TestPlan", [tp.id for tp in test_plans])
    tp_initial_state = state_reader.initial_state("TestPlan")
    for tp in test_plans:
        states[str(tp.artifact_id)] = {
            "artifact_type": "test_plan",
            "uid": tp.uid,
            "title": tp.title,
            "description": tp.description,
            "test_levels": list(tp.test_levels or []),
            "entry_criteria": tp.entry_criteria,
            "exit_criteria": tp.exit_criteria,
            "risk_class": tp.risk_class,
            "environments": list(tp.environments or []),
            "status": tp_states.get(str(tp.id)) or tp_initial_state,
            "lifecycle_status": artifact_lifecycle.get(str(tp.artifact_id), "active"),
            "version": tp.version,
        }

    # Icd (Ext layer, Artifact-backed). Plan F F4.1 (R-F4-2): project and global
    # scope used to capture an ICD only as a bare Artifact hull, so the whole
    # Design-by-Contract payload was invisible to a baseline diff and to a
    # rollback. The contract keys come from the same helper the ``icd``
    # entity_type handler uses (``_icd_contract_state``) — no duplication.
    # SA-21: resolved via the Layer-0 domain-model registry, and ``None`` when
    # the optional icd app is absent. The query is skipped entirely when no
    # captured artifact is an Icd ("Typ:Subtag" tags are stripped, see
    # ``link_types.catalog.normalize_artifact_type``), which keeps capturing a
    # workspace without ICDs at the same number of queries as before.
    from persistence.domain_model_registry import get_model

    Icd = get_model("Icd")
    has_icd = any(
        (header["artifact_type_raw"] or "").split(":", 1)[0] == "Icd"
        for header in artifact_header_by_id.values()
    )
    if Icd is not None and has_icd:
        for icd in Icd.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id):
            if icd.artifact_id is None:  # pragma: no cover - defensive
                continue
            header = artifact_header_by_id.get(str(icd.artifact_id))
            states[str(icd.artifact_id)] = _icd_contract_state(
                icd,
                header["artifact_type_raw"] if header else "Icd",
            )

    # Merge the shared Artifact envelope into every captured state and give
    # bare artifacts (no domain entity found) at least that envelope, so their
    # entry is not left effectively stateless.
    for item_id in item_ids:
        header = artifact_header_by_id.get(item_id)
        if header is None:
            continue
        state = states.get(item_id)
        if state is None:
            state = {"artifact_type": header["artifact_type_raw"]}
            states[item_id] = state
        # Plan F F4.1 (R-F4-1): the Artifact-level system fields. ``setdefault``
        # is deliberate, not defensive: Risk already publishes its legacy
        # free-text owner (``Risk.owner_name``, renamed in WS7 #940 but captured
        # under the published key ``owner``). Overwriting that key with the
        # Actor UUID would change a published value shape and make every diff
        # that straddles this change report a spurious change. Additive means
        # never clobbering an existing key.
        system = artifact_system_by_id.get(item_id, {})
        state.setdefault("owner", system.get("owner"))
        state.setdefault("reporter", system.get("reporter"))
        state.setdefault("priority", system.get("priority"))
        state.setdefault("stakeholder", system.get("stakeholder", []))
        state["custom_fields"] = header["custom_fields"]
        state["artifact_parent_id"] = header["artifact_parent_id"]
        state["sort_key"] = header["sort_key"]

    return states


def _capture_application_entities(
    uuids: list[uuid.UUID],
    tenant_id: uuid.UUID,
    artifact_header_by_id: dict[str, dict[str, Any]],
    artifact_lifecycle: dict[str, str],
) -> dict[str, dict[str, Any]]:
    """Capture Artifact-backed entities that live in ``application.models``.

    ADR / Risk / Issue / Goal / MainGoal each own a backing Artifact (their
    ``artifact`` OneToOne) and therefore appear in every project and global
    baseline — but none of them had a state capture, so their entire content
    was invisible to a baseline diff (issue #398).

    One batched query per table, matching the pattern above. These models are
    plain (non-tenant-scoped) ``models.Model`` subclasses with a flat
    ``tenant_id`` UUID column, so the tenant filter is applied explicitly.

    ``artifact_type`` deliberately echoes the raw ``Artifact.artifact_type``
    string rather than a normalized label: these entries used to fall through
    to the bare-artifact branch, which stored exactly that raw value. Keeping
    it identical means a diff that straddles this change sees only *added*
    keys (which ``_field_diff`` ignores) instead of a spurious
    ``artifact_type: "Adr" -> "adr"`` change on every ADR in the workspace.

    SA-21: the five models are resolved via the Layer-0 domain-model
    registry rather than importing application.models directly (Layer 1 ->
    Layer 2) — see persistence.domain_model_registry's module docstring.
    """
    from persistence.domain_model_registry import get_models

    app_models = get_models("Adr", "Risk", "Issue", "Goal", "MainGoal")
    Adr = app_models["Adr"]
    Risk = app_models["Risk"]
    Issue = app_models["Issue"]
    Goal = app_models["Goal"]
    MainGoal = app_models["MainGoal"]

    states: dict[str, dict[str, Any]] = {}

    def _raw_type(artifact_id: Any, fallback: str) -> str:
        header = artifact_header_by_id.get(str(artifact_id))
        if header is None:
            return fallback
        return header.get("artifact_type_raw") or fallback

    adrs = list(Adr.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id))
    adr_states = _engine_status("Adr", [adr.id for adr in adrs])
    adr_initial_state = state_reader.initial_state("Adr")
    for adr in adrs:
        states[str(adr.artifact_id)] = {
            "artifact_type": _raw_type(adr.artifact_id, "Adr"),
            "uid": adr.uid,
            "title": adr.title,
            "description": adr.description,
            "context": adr.context,
            "decision": adr.decision,
            "consequences": adr.consequences,
            "status": adr_states.get(str(adr.id)) or adr_initial_state,
            "lifecycle_status": artifact_lifecycle.get(str(adr.artifact_id), "active"),
            "version": adr.version,
        }

    risks = list(Risk.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id))
    risk_states = _engine_status("Risk", [risk.id for risk in risks])
    risk_initial_state = state_reader.initial_state("Risk")
    for risk in risks:
        states[str(risk.artifact_id)] = {
            "artifact_type": _raw_type(risk.artifact_id, "Risk"),
            "uid": risk.uid,
            "title": risk.title,
            "description": risk.description,
            "category": risk.category,
            "probability": risk.probability,
            "impact": risk.impact,
            "detection": risk.detection,
            "risk_score": risk.risk_score,
            "severity": risk.severity,
            # Attribut v3 WS7 (#940): Risk.owner was renamed to owner_name (same
            # DB column); the captured baseline key keeps its published name.
            "owner": risk.owner_name,
            "owner_user_id": str(risk.owner_user_id) if risk.owner_user_id else None,
            "mitigation_strategy": risk.mitigation_strategy,
            "status": risk_states.get(str(risk.id)) or risk_initial_state,
            "lifecycle_status": artifact_lifecycle.get(str(risk.artifact_id), "active"),
            "version": risk.version,
        }

    issues = list(Issue.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id))
    issue_states = _engine_status("Issue", [issue.id for issue in issues])
    issue_initial_state = state_reader.initial_state("Issue")
    for issue in issues:
        states[str(issue.artifact_id)] = {
            "artifact_type": _raw_type(issue.artifact_id, "Issue"),
            "uid": issue.uid,
            "title": issue.title,
            "description": issue.description,
            "severity": issue.severity,
            "category": issue.category,
            "assignee_id": str(issue.assignee_id) if issue.assignee_id else None,
            # Plan F F4.1: service-owned bookkeeping (IssueService.assign_issue)
            # is still editable state a rollback must be able to read back.
            "assignee_changed_date": (
                issue.assignee_changed_date.isoformat()
                if issue.assignee_changed_date
                else None
            ),
            "due_date": issue.due_date.isoformat() if issue.due_date else None,
            "tags": issue.tags,
            "status": issue_states.get(str(issue.id)) or issue_initial_state,
            "lifecycle_status": artifact_lifecycle.get(
                str(issue.artifact_id), "active"
            ),
            "version": issue.version,
        }

    goals = list(Goal.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id))
    goal_states = _engine_status("Goal", [goal.id for goal in goals])
    goal_initial_state = state_reader.initial_state("Goal")
    for goal in goals:
        states[str(goal.artifact_id)] = {
            "artifact_type": _raw_type(goal.artifact_id, "Goal"),
            "lineage_id": str(goal.lineage_id),
            "sequence_number": goal.sequence_number,
            "title": goal.title,
            "description": goal.description,
            "status": goal_states.get(str(goal.id)) or goal_initial_state,
            "version": goal.version,
        }

    main_goals = list(
        MainGoal.unscoped.filter(artifact_id__in=uuids, tenant_id=tenant_id)
    )
    mg_states = _engine_status("MainGoal", [mg.id for mg in main_goals])
    mg_initial_state = state_reader.initial_state("MainGoal")
    for mg in main_goals:
        states[str(mg.artifact_id)] = {
            "artifact_type": _raw_type(mg.artifact_id, "MainGoal"),
            "sequence_number": mg.sequence_number,
            "content": mg.content,
            "source": mg.source,
            "generated_from_goal_ids": mg.generated_from_goal_ids,
            "status": mg_states.get(str(mg.id)) or mg_initial_state,
            "version": mg.version,
        }

    return states


# ---------------------------------------------------------------------------
# entity_type = "trace_link"
# ---------------------------------------------------------------------------


def _capture_trace_links(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for TraceLink entries in one batched query."""
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    from persistence.models import TraceLink

    states: dict[str, dict[str, Any]] = {}
    for tl in TraceLink.unscoped.filter(id__in=uuids, tenant_id=tenant_id):
        states[str(tl.id)] = {
            "artifact_type": "trace_link",
            "source_id": str(tl.source_id),
            "target_id": str(tl.target_id),
            "link_type": tl.link_type,
            "version": tl.version,
        }
    return states


# ---------------------------------------------------------------------------
# entity_type = "glossary_term"
# ---------------------------------------------------------------------------


def _capture_glossary_terms(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for GlossaryTerm entries in one batched query."""
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    from persistence.models import Artifact, GlossaryTerm

    terms = list(GlossaryTerm.unscoped.filter(id__in=uuids, tenant_id=tenant_id))

    # R4 precondition (F4.4): a term's soft-delete flag lives on its backing
    # Artifact, exactly like the other artifact-backed types (see
    # ``application.glossary_service``: ``term.artifact.lifecycle_status if
    # term.artifact_id else "active"``). Resolved in one batched query, so the
    # capture stays O(1) in the number of terms.
    term_artifact_ids = [gt.artifact_id for gt in terms if gt.artifact_id]
    lifecycle_by_artifact: dict[str, str] = {}
    if term_artifact_ids:
        lifecycle_by_artifact = {
            str(art_id): status
            for art_id, status in Artifact.unscoped.filter(
                id__in=term_artifact_ids, tenant_id=tenant_id
            ).values_list("id", "lifecycle_status")
        }

    states: dict[str, dict[str, Any]] = {}
    for gt in terms:
        states[str(gt.id)] = {
            "artifact_type": "glossary_term",
            "term": gt.term,
            "definition": gt.definition,
            "synonyms": gt.synonyms,
            "abbreviation": gt.abbreviation,
            "lifecycle_status": (
                lifecycle_by_artifact.get(str(gt.artifact_id), "active")
                if gt.artifact_id
                else "active"
            ),
            "version": gt.version,
        }
    return states


# ---------------------------------------------------------------------------
# entity_type = "icd" (defensive; not currently produced by ScopeResolver)
# ---------------------------------------------------------------------------


def _icd_contract_state(icd: Any, artifact_type: str) -> dict[str, Any]:
    """Return the captured Design-by-Contract state of one :class:`Icd`.

    Single source for both ICD capture paths: the defensive ``icd`` entity_type
    handler (:func:`_capture_icd_versions`, ``artifact_type="icd"``) and the
    Artifact-backed ``item`` path (Plan F F4.1 / R-F4-2, where the caller passes
    the raw ``Artifact.artifact_type`` so an existing entry keeps its published
    value instead of flipping to ``"icd"`` on every diff).

    Datenmodell-Konsolidierung Task 28c-2: reads the contract off the ``Icd``
    header, which is where it lives now that ``IcdVersion`` is retired. The
    captured keys are unchanged, so any stored baseline state stays comparable.
    """
    return {
        "artifact_type": artifact_type,
        "version_number": icd.current_revision,
        "direction": icd.direction,
        "interface_type": icd.interface_type,
        "semantic_description": icd.semantic_description,
        "preconditions": icd.preconditions,
        "postconditions": icd.postconditions,
        "invariants": icd.invariants,
    }


def _capture_icd_versions(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for ICD entries in one batched query.

    ``item_id`` is expected to be an :class:`icd.models.Icd` UUID. This handler
    is included for completeness — the current ScopeResolver does not emit
    ``icd`` entries, but keeping the capture logic here means the feature works
    the moment they are added, without touching this module again.

    The payload is built by :func:`_icd_contract_state`, shared with the
    Artifact-backed ``item`` path so both entry kinds stay identical.
    """
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    # SA-21: resolved via the Layer-0 domain-model registry rather than
    # importing icd.models directly (Layer 1 -> Layer 1 sibling) — see
    # persistence.domain_model_registry's module docstring. Preserves the
    # previous "icd app optional" degrade-gracefully behaviour: a name that
    # was never registered (icd app absent) comes back None.
    from persistence.domain_model_registry import get_model

    Icd = get_model("Icd")
    if Icd is None:  # pragma: no cover - icd app optional
        return {}

    states: dict[str, dict[str, Any]] = {}
    for icd in Icd.unscoped.filter(id__in=uuids, tenant_id=tenant_id):
        states[str(icd.id)] = _icd_contract_state(icd, "icd")
    return states


# ---------------------------------------------------------------------------
# entity_type = "test_run" (REQ-155)
# ---------------------------------------------------------------------------


def _capture_test_runs(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for TestRun entities in one batched query.

    REQ-155: TestRun entities are operational records not backed by an Artifact.
    Captured fields represent the full execution context at snapshot time.
    """
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    from persistence.models import TestRun

    states: dict[str, dict[str, Any]] = {}
    for tr in TestRun.unscoped.filter(id__in=uuids, tenant_id=tenant_id):
        states[str(tr.id)] = {
            "entity_type": "test_run",
            "uid": tr.uid,
            "name": tr.name,
            "status": tr.status,
            "started_at": tr.started_at.isoformat() if tr.started_at else None,
            "finished_at": tr.finished_at.isoformat() if tr.finished_at else None,
            "ci_job_id": tr.ci_job_id,
            "workspace_id": str(tr.workspace_id),
            "version": tr.version,
        }
    return states


# ---------------------------------------------------------------------------
# entity_type = "test_run_result" (REQ-155)
# ---------------------------------------------------------------------------


def _capture_test_run_results(
    item_ids: list[str], tenant_id: uuid.UUID
) -> dict[str, dict[str, Any]]:
    """Capture state for TestRunResult entities in one batched query.

    REQ-155: TestRunResult entries are the per-test-case outcomes within a run.
    """
    uuids = _to_uuids(item_ids)
    if not uuids:
        return {}

    from persistence.models import TestRunResult

    states: dict[str, dict[str, Any]] = {}
    for trr in TestRunResult.unscoped.filter(id__in=uuids, tenant_id=tenant_id):
        states[str(trr.id)] = {
            "entity_type": "test_run_result",
            "test_run_id": str(trr.test_run_id),
            "test_case_id": str(trr.test_case_id) if trr.test_case_id else None,
            "test_case_title": trr.test_case_title,
            "status": trr.status,
            "executed_at": trr.executed_at.isoformat() if trr.executed_at else None,
            "duration_ms": trr.duration_ms,
            "message": trr.message,
            "version": trr.version,
        }
    return states


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _engine_status(item_type: str, entity_ids: list) -> dict[str, str]:
    """Resolve the workflow state of *entity_ids* keyed by ``str(entity_id)``.

    Datenmodell-Konsolidierung Phase 1: baselines used to snapshot the
    denormalized ``status`` column directly. ``WorkflowItemState`` is now the
    source of truth for a captured item's status; callers fall back to
    ``state_reader.initial_state`` (Task 12: the column is dropped) for items
    the engine does not track (e.g. no ``WorkflowItemState`` row yet, or a
    definition-less workspace) — mirroring ``rest_api.mixins.workflow_state``
    and every Phase-1 service migration (D-1: same value vocabulary, only the
    source changes). One query per entity type keeps capture O(types), not
    O(rows).
    """
    return state_reader.current_states(item_type, entity_ids)


def _to_uuids(item_ids: list[str]) -> list[uuid.UUID]:
    """Convert string ids to UUIDs, skipping malformed values."""
    result: list[uuid.UUID] = []
    for raw in item_ids:
        parsed = _safe_uuid(raw)
        if parsed is not None:
            result.append(parsed)
    return result


def _safe_uuid(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except (ValueError, AttributeError, TypeError):
        return None


__all__ = ["capture_states"]
