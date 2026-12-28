"""
COMP-AS-009 ImportService — Atomic CSV bulk import.

leaf_id : COMP-AS-009
req_id  : REQ-L1-021, REQ-L2-AppSvc-014, REQ-L3-IMP-001, REQ-L3-IMP-002,
          REQ-L3-IMP-003, REQ-L3-IMP-004

Imports StakeholderNeeds, Requirements, ArchitectureElements, TestCases (persistence
app) and Adrs, Risks, Issues (application app) from CSV. Validates every row
(RFC 4180, required fields, type checks) and writes all valid rows in a single
transaction (all-or-nothing, REQ-L3-IMP-002). Supports up to 1000 rows per call.

Round-trip fidelity (COMP-AS-008 → COMP-AS-009): when a row carries the
identity/audit columns emitted by ExportService (id, artifact_id, version,
created_at and the model's modified timestamp), those values are preserved so an
``export -> import`` cycle reproduces the original record exactly — the safety
net for the ReqFlow self-migration. The field set is driven by the shared
``application.export_service.ENTITY_FIELD_SPECS`` registry.

Collision-safe identity (ADR-014 §3, issue #1194): a preserved ``id`` /
``artifact_id`` is adopted only while it is still free. Re-importing an export
into another workspace (or anywhere the source row still exists) otherwise
reuses the source primary keys and aborts the atomic batch on the global
``pl_artifact_pkey`` / entity PK; a taken id therefore falls back to a freshly
allocated UUID instead of failing.

Strict cell values (backend review S1/S2): every cell is converted to its
column's declared type *before* anything is written. A value that does not
convert (``int("abc")``, a malformed UUID or timestamp) or that is not a
documented token (a boolean outside ``true/false/1/0/yes/no``, an unknown
``lifecycle_status``) fails only its own row as ``INVALID_VALUE`` — it is never
silently replaced by a default, and it never turns into a whole-batch
persistence rollback. The atomic batch is reserved for real persistence errors.

Interface contracts implemented:
  IF-AS-EXT-IN-001  — inbound: import_csv(csv_text, entity_type, workspace_id, ctx)
  IF-AS-EXT-OUT-007 — outbound: persistence ORM (Artifact + entity creates)
  IF-AS-EXT-OUT-006 — outbound: DomainEventBus (batch import event)

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/Components/
    COMP-AS-009_ImportService/
"""
from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime

from auth_tenancy.context import AuthContext

# Backward-compat alias used by tests that patch 'application.import_service.TenantContext'
TenantContext = AuthContext

from application.base import (
    NotFoundError,
    PermissionDeniedError,
    ServiceBase,
    ValidationError,
)
from application.export_service import (
    _APP_ENTITY_TYPES,
    _PERSISTENCE_ENTITY_TYPES,
    ENTITY_FIELD_SPECS,
)
from application.reqif_import_service import (
    _apply_imported_workflow_state,
    _map_status,
)
from application.test_service import canonical_test_type_or_none

logger = logging.getLogger(__name__)

# Maximum rows in a single import call (REQ-L3-IMP-003)
_MAX_ROWS = 1000

# ADR-014 (accepted) contract id for the import result envelope.
CONTRACT_VERSION = "v2"

# Stable, machine-readable cause codes (ADR-014 §1). Kept as module constants
# so the REST layer and tests share one spelling.
CAUSE_DUPLICATE = "DUPLICATE"
CAUSE_PERSISTENCE_ERROR = "PERSISTENCE_ERROR"
CAUSE_MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"
CAUSE_INVALID_VALUE = "INVALID_VALUE"
CAUSE_QUOTING_ERROR = "QUOTING_ERROR"
CAUSE_UNKNOWN_TYPE = "UNKNOWN_TYPE"
CAUSE_BOM_DETECTED = "BOM_DETECTED"
# P4 / D2: a row whose exported version diverges from the target row is a
# conflict, not a silent duplicate.
CAUSE_VERSION_CONFLICT = "VERSION_CONFLICT"

# P4 / D2 conflict policies. ``version-guard`` is the default: a divergent
# exported version refuses the row; ``update`` is the explicit opt-in that
# applies all exported fields authoritatively (D12/D12b). ``skip``/``error``
# are the optional variants named in D2.
CONFLICT_VERSION_GUARD = "version-guard"
CONFLICT_UPDATE = "update"
CONFLICT_SKIP = "skip"
CONFLICT_ERROR = "error"
VALID_CONFLICT_POLICIES = frozenset(
    {CONFLICT_VERSION_GUARD, CONFLICT_UPDATE, CONFLICT_SKIP, CONFLICT_ERROR}
)

# P4 / D3/D3b: reconciliation never deletes. Items absent from the source are
# moved to a type-specific terminal state and carry this flag in their backing
# Artifact's custom_fields so the reason is queryable.
NOT_IN_SOURCE_FIELD = "not_in_source"
NOT_IN_SOURCE_STATUS_FIELD = "not_in_source_status"
_RECONCILE_STATUS_BY_TYPE: dict[str, str] = {
    "Requirement": "outdated",
    "StakeholderNeed": "outdated",
    "ArchitectureElement": "outdated",
    "TestCase": "deprecated",
    "Adr": "outdated",
    "Risk": "outdated",
    "Issue": "outdated",
}

# Prefix shared by every "required field missing" message produced by
# ``_validate_row`` and the attribute gate (the wording issue #1195 aligned).
# Used to derive the per-row cause code: a row whose errors include a
# missing-required entry is ``MISSING_REQUIRED_FIELD``, any other validation
# failure is ``INVALID_VALUE`` (review I1).
_MISSING_REQUIRED_PREFIX = "Required field '"

# Client-facing text for a rolled-back persistence error (CWE-209, issue #1185).
# The database exception's type/message/traceback can carry psycopg/SQL internals
# and must never travel in the HTTP body; only the stable ``CAUSE_PERSISTENCE_ERROR``
# code and this generic sentence are exposed. The full error is logged via
# ``logger.exception`` in the atomic-insert handler.
PERSISTENCE_ERROR_MESSAGE = (
    "Import rolled back after a persistence error. No changes were applied."
)

# Required fields per entity type (REQ-L3-IMP-001). Derived from the shared
# round-trip field registry so importer and exporter cannot drift apart; every
# supported entity requires a non-empty ``title``.
_REQUIRED_FIELDS: dict[str, list[str]] = {
    entity_type: ["title"] for entity_type in ENTITY_FIELD_SPECS
}

# Valid entity types
_VALID_ENTITY_TYPES = set(_REQUIRED_FIELDS.keys())

# Derived, export-only columns that a round-trip CSV legitimately carries but
# the importer must never consume: they are computed at export time from other
# data, not model columns. ``tier_name`` is the workspace ladder's display label
# for ``tier_key`` (P2/V4/V5) — importing it as a create kwarg would fail, and
# re-deriving it from ``tier_key`` is the only correct behaviour. Excluding it
# here keeps the export -> import round-trip warning-free instead of reporting
# it as an "Unrecognized column".
_DERIVED_EXPORT_COLUMNS: frozenset[str] = frozenset({"tier_name"})

# Identity / audit columns handled specially by _insert_rows (not passed through
# as plain content create kwargs).
_IDENTITY_COLUMNS = frozenset(
    {
        "id",
        "artifact_id",
        "version",
        "created_at",
        "modified_at",
        "updated_at",
        "created_by_name",
    }
)


# Explicit token sets for boolean cells (backend review S2). The previous
# ``in ("true", "1", "yes")`` expression made *every* other value ``False``, so
# a typo such as "ture" or "maybe" imported silently as ``False``. Only these
# tokens are booleans now; any other non-empty cell is a per-row
# ``INVALID_VALUE`` error instead of a silent rewrite.
_BOOL_TRUE_TOKENS: frozenset[str] = frozenset({"true", "1", "yes"})
_BOOL_FALSE_TOKENS: frozenset[str] = frozenset({"false", "0", "no"})

#: Human-readable type name per CSV column kind, used in coercion messages.
_KIND_LABELS: dict[str, str] = {
    "int": "integer",
    "bool": "boolean (true/false/1/0/yes/no)",
    "datetime": "ISO-8601 timestamp",
    "uuid": "UUID",
}


class _CellValueError(ValueError):
    """One CSV cell cannot be converted to its column's declared type.

    Backend review S1/S2: the conversion used to raise a bare ``ValueError``
    from inside the atomic insert (reclassified as a whole-batch
    ``PERSISTENCE_ERROR``) or to silently substitute a default (``False`` for an
    unknown boolean, ``None`` for an unparseable timestamp). A conversion
    failure is a *value* defect of one row, so it is raised as this dedicated
    type, which the validation phase turns into a per-row ``INVALID_VALUE``.

    Still a ``ValueError`` subclass, so any caller that caught the historic
    ``ValueError`` keeps working.
    """

    def __init__(self, column: str, kind: str, value: str) -> None:
        self.column = column
        self.kind = kind
        self.value = value
        label = _KIND_LABELS.get(kind, kind)
        super().__init__(
            f"Field '{column}': {value!r} is not a valid {label} value."
        )


def _import_value(cell: Any, kind: str, *, column: str = "") -> Any:
    """Deserialise a single CSV *cell* string to its typed value per *kind*.

    Inverse of :func:`application.export_service._csv_cell` /
    :func:`~application.export_service._export_value`. Empty cells become ``None``
    (text/int/bool/uuid/datetime) or ``[]`` (json) so that absent values fall
    back to the model default on create.

    ``column`` only names the offending column in a :class:`_CellValueError`;
    a cell that is neither empty nor a member of the kind's explicit token set
    (booleans), or that fails its type conversion (int/uuid/datetime), raises
    that error instead of silently substituting a value (backend review S1/S2).
    """
    text = "" if cell is None else str(cell)
    stripped = text.strip()
    if kind in ("str", "nstr"):
        # Preserve exact (unstripped) content when present; empty -> None so the
        # model default applies on create.
        return text if stripped else None
    if kind == "int":
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError as exc:
            raise _CellValueError(column, kind, stripped) from exc
    if kind == "bool":
        if not stripped:
            return None
        token = stripped.casefold()
        if token in _BOOL_TRUE_TOKENS:
            return True
        if token in _BOOL_FALSE_TOKENS:
            return False
        raise _CellValueError(column, kind, stripped)
    if kind == "json":
        if not stripped:
            return []
        try:
            return json.loads(stripped)
        except (ValueError, TypeError) as exc:
            raise _CellValueError(column, kind, stripped) from exc
    if kind == "datetime":
        if not stripped:
            return None
        parsed = parse_datetime(stripped)
        if parsed is None:
            # ``parse_datetime`` signals "not ISO-8601" with ``None``. The old
            # code returned it verbatim, which emptied the column (model
            # default) without a word — a silent data loss.
            raise _CellValueError(column, kind, stripped)
        return parsed
    if kind == "uuid":
        if not stripped:
            return None
        try:
            return UUID(stripped)
        except ValueError as exc:
            raise _CellValueError(column, kind, stripped) from exc
    return text


# ---------- DTOs ----------


@dataclass
class ImportRowError:
    """Validation error for a single CSV row."""

    row_number: int
    field: str
    message: str


def _cell_coercion_errors(
    row_number: int, row: Mapping[str, Any], entity_type: str
) -> list[ImportRowError]:
    """Report every cell that violates its column's type or vocabulary.

    Backend review S1/S2. Two defects are fixed here, both *before* any write:

    * **S1** — ``_import_value`` raised a bare ``ValueError`` for
      ``int("abc")`` / ``UUID("not-a-uuid")``. The parse ran inside
      ``transaction.atomic()``, so the broad persistence handler turned one bad
      cell into a whole-batch rollback (``PERSISTENCE_ERROR``). Converted here,
      the defect fails only its own row, as ``INVALID_VALUE``.
    * **S2** — the conversion used to replace unknown values silently
      (``"ture"`` -> ``False``, an unparseable timestamp -> ``None`` = model
      default, an unknown ``lifecycle_status`` -> forced ``ACTIVE``). Nothing is
      substituted any more: an unknown value is reported.

    The derived cause code is the existing ``CAUSE_INVALID_VALUE``: these
    messages never start with :data:`_MISSING_REQUIRED_PREFIX`, so
    :meth:`ImportService._cause_code_for_errors` classifies the row correctly
    without a second error class.
    """
    errors: list[ImportRowError] = []
    for col, kind in ENTITY_FIELD_SPECS.get(entity_type, []):
        if col not in row:
            continue
        try:
            _import_value(row.get(col), kind, column=col)
        except _CellValueError as exc:
            errors.append(
                ImportRowError(row_number=row_number, field=col, message=str(exc))
            )

    # ``lifecycle_status`` is a ``str`` column whose value must be a member of
    # the soft-delete vocabulary; the vocabulary lives on the TextChoices class,
    # so it is imported lazily (no module-level model import).
    if "lifecycle_status" in row:
        raw = (row.get("lifecycle_status") or "").strip()
        if raw:
            from persistence.models import LifecycleStatus

            if raw.casefold() not in {
                str(value).casefold() for value in LifecycleStatus.values
            }:
                errors.append(
                    ImportRowError(
                        row_number=row_number,
                        field="lifecycle_status",
                        message=(
                            f"Field 'lifecycle_status': {raw!r} is not a valid "
                            f"lifecycle status. Allowed: "
                            f"{', '.join(LifecycleStatus.values)}."
                        ),
                    )
                )
    return errors


@dataclass
class ImportResult:
    """Result of a CSV import operation.

    Legacy (pre-ADR-014) fields — kept unchanged and additive so every existing
    consumer keeps working during the §5 deprecation window:

        success: True if all valid rows were persisted and nothing failed.
            Duplicates skipped by the natural-key dedupe do **not** make the
            result a failure (ADR-014 §1: ``skipped`` is neutral).
        imported_count: Number of rows persisted.
        skipped_count: Number of rows not persisted. On the success path this
            is the duplicate count; on the validation path it stays the legacy
            ``len(rows)`` value (all rows were rejected as a batch).
        errors: Per-row error list (empty unless a row really failed). Never
            empty for ``status="rollback"`` (ADR-014 §2.3, Finding 079).
        status: "ok" | "validation_error" | "rollback"
        warnings: Non-fatal notices, e.g. unrecognised CSV columns (fix #120)
            or a stripped UTF-8 BOM. Always populated when applicable, even on
            a fully successful import.

    Contract-v2 fields (ADR-014 §1, additive; consumed under
    ``IMPORT_CONTRACT_V2``):

        failed_count: Rows that failed (validation/persistence).
        duplicate_count: Rows skipped as duplicates (natural key hit).
        items: Structured per-row outcomes for every non-succeeded row
            (``{"row", "identifier", "kind", "status", "cause"}``).
        request_id: Correlation id (INT-06).
        idempotent_replay: True when served from the ``Idempotency-Key`` cache.
        contract: Envelope contract id ("v2").
        total_count: Number of data rows in the uploaded file (issue #1195),
            counted before any write and unaffected by a rollback.
    """

    success: bool
    imported_count: int
    skipped_count: int
    errors: list[ImportRowError] = field(default_factory=list)
    status: str = "ok"
    warnings: list[str] = field(default_factory=list)
    # --- ADR-014 v2 (additive) ---
    failed_count: int = 0
    duplicate_count: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    request_id: str = ""
    idempotent_replay: bool = False
    contract: str = CONTRACT_VERSION
    # Number of data rows in the uploaded file, counted once before any write
    # and independent of a later rollback (issue #1195). ``0`` means "unset";
    # ``counts`` then falls back to deriving the total from the outcome counters.
    total_count: int = 0
    # --- P4 (D2/D5/D6): additive import semantics ---
    dry_run: bool = False
    updated_count: int = 0
    reconciled_count: int = 0
    conflicts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        """v2 result counters (ADR-014 §1): succeeded/skipped/failed/total.

        ``skipped`` counts only duplicates (successful rows that were skipped
        deliberately); failed rows count as ``failed``. ``total`` is the number
        of **data rows in the uploaded file** (issue #1195), not the sum of the
        outcomes: the sum drifts when one row carries several errors or when a
        batch rollback reclassifies rows, so it must not be used as the file's
        row count.
        """
        succeeded = self.imported_count + self.updated_count
        skipped = self.duplicate_count
        failed = self.failed_count
        total = (
            self.total_count
            if self.total_count > 0
            else succeeded + skipped + failed
        )
        return {
            "succeeded": succeeded,
            "skipped": skipped,
            "failed": failed,
            "total": total,
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the v2 envelope with legacy keys kept additive (§5)."""
        return {
            "success": self.success,
            "contract": self.contract,
            "dry_run": self.dry_run,
            "counts": self.counts,
            "items": list(self.items),
            "warnings": list(self.warnings),
            # P4 additions (additive; old consumers ignore unknown keys).
            "conflicts": list(self.conflicts),
            "updated_count": self.updated_count,
            "reconciled_count": self.reconciled_count,
            "idempotent_replay": self.idempotent_replay,
            "request_id": self.request_id,
            # Legacy additive keys (unchanged meaning).
            "imported_count": self.imported_count,
            "skipped_count": self.skipped_count,
            "status": self.status,
            "errors": [
                {
                    "row_number": e.row_number,
                    "field": e.field,
                    "message": e.message,
                }
                for e in self.errors
            ],
        }


# ---------------------------------------------------------------------------
# Insert-path design contract
# ---------------------------------------------------------------------------
# This used to be the 40-line docstring of ``ImportService._insert_rows``. It
# is kept verbatim at module scope so the design rationale stays discoverable
# without inflating the orchestration method that now consumes it. See
# :data:`_INSERT_ROWS_CONTRACT` and the short docstring on ``_insert_rows``.
_INSERT_ROWS_CONTRACT = """
Insert all rows as Artifact + entity pairs. Must run inside atomic().

IF-AS-EXT-OUT-007: persistence / application ORM writes.

Round-trip fidelity (COMP-AS-008 → COMP-AS-009): when a row carries the
identity/audit columns produced by ExportService (``id``, ``artifact_id``,
``version``, ``created_at`` and the model's modified timestamp), those values
are preserved so ``export -> import`` reproduces the original record exactly.
Rows without those columns (e.g. a hand-authored CSV) keep the previous
behaviour: fresh UUIDs, version 1 and current timestamps.

Collision-safe identity (ADR-014 §3, issue #1194): a preserved ``id`` /
``artifact_id`` is adopted **only while it is still free** in the database.
Re-importing an export into another workspace — or anywhere the source row
still exists — otherwise reuses the source primary keys and violates the
global ``pl_artifact_pkey`` / entity PK, aborting the whole atomic batch. The
exported identity is therefore a hint, not an authority: a taken id falls back
to a freshly allocated UUID so the file works as a migration path. ``version``
and the audit timestamps are data (not keys) and are always carried over.

``auto_now`` / ``auto_now_add`` on ``created_at``/``modified_at``/
``updated_at`` are bypassed with a follow-up ``QuerySet.update()`` (which does
not touch auto timestamps), the only way to write caller-supplied audit
timestamps.

Supported entity types: StakeholderNeed, Requirement, ArchitectureElement,
TestCase (persistence app) and Adr, Risk, Issue (application app).

Status / WorkflowItemState (REQ-143, issue #113): ``status`` is never written
as a plain content column — it mirrors reqif_import_service so imported rows
land in the same state-mirror as ReqIF imports (workflow-alive and
baseline-capable): the raw ``status`` cell is mapped onto the workspace's
``WorkflowEngineDefinition`` states (if one exists) via ``_map_status``, and a
matching ``WorkflowItemState`` row is created. Adr/Risk/Issue use their own
free-text status vocabularies; ``_map_status`` is passed *this workspace's own*
definition states, so it validates against the right vocabulary. Task 12
dropped the ``status`` column from all six types, so without a definition the
imported status has nowhere to be persisted and is discarded — a documented,
reviewed data-loss tradeoff (Task 12 report Finding 2).

Returns count of inserted rows.
""".lstrip()


# ---------------------------------------------------------------------------
# Insert-path collaborators (R2C-006: split the 333-line _insert_rows body)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ImportModelRegistry:
    """Django model classes used by the CSV insert path.

    Injected at service construction (see :class:`ImportService.__init__`) so
    the ORM classes no longer need six function-local imports in
    ``_insert_rows``. The default instance is assembled lazily by
    :func:`_build_default_model_registry` to preserve the import discipline of
    the sibling services (no module-level model imports).
    """

    artifact: Any
    workspace: Any
    lifecycle_status: Any
    definition_model: Any
    persistence_models: Mapping[str, Any]
    app_models: Mapping[str, Any]

    def entity_model(self, entity_type: str) -> Any:
        """Return the concrete entity model for *entity_type*."""
        models = (
            self.persistence_models
            if entity_type in _PERSISTENCE_ENTITY_TYPES
            else self.app_models
        )
        return models[entity_type]


def _build_default_model_registry() -> _ImportModelRegistry:
    """Import Django models lazily and assemble the insert-path registry."""
    from application.models import Adr, Issue, Risk
    from persistence.models import (
        ArchitectureElement,
        Artifact,
        LifecycleStatus,
        Requirement,
        StakeholderNeed,
        TestCase,
        Workspace,
    )
    from workflow.models import WorkflowEngineDefinition

    return _ImportModelRegistry(
        artifact=Artifact,
        workspace=Workspace,
        lifecycle_status=LifecycleStatus,
        definition_model=WorkflowEngineDefinition,
        persistence_models={
            "StakeholderNeed": StakeholderNeed,
            "Requirement": Requirement,
            "ArchitectureElement": ArchitectureElement,
            "TestCase": TestCase,
        },
        app_models={"Adr": Adr, "Risk": Risk, "Issue": Issue},
    )


@dataclass(frozen=True)
class _ImportRow:
    """One CSV row projected onto the inputs of the entity-pair create.

    ``identity`` holds the specially-handled audit/identity columns,
    ``content`` the plain model columns (``status`` and ``lifecycle_status``
    already removed, ``test_type`` already normalized). ``mapped_status`` and
    ``lifecycle_status_value`` are the workflow / soft-delete projections.
    """

    identity: dict[str, Any]
    content: dict[str, Any]
    mapped_status: str | None
    lifecycle_status_value: Any


@dataclass(frozen=True)
class _ImportContext:
    """Immutable per-import configuration plus the mutable collision sets."""

    entity_type: str
    spec: Sequence[tuple[str, str]]
    workspace: Any
    tenant: Any
    artifact_type_tag: str
    definition: Any
    valid_states: list[str] | None
    has_status_column: bool
    has_lifecycle_status_column: bool
    entity_model: Any
    lifecycle_status_model: Any
    models: _ImportModelRegistry
    # A preserved id is adopted only while free; these sets are mutated as
    # rows are inserted so a duplicated id in the same file cannot be reused.
    taken_artifact_ids: set[str]
    taken_entity_ids: set[str]


def _resolve_import_identity(
    rows: Sequence[tuple[int, Mapping[str, str]]],
    spec: Sequence[tuple[str, str]],
    *,
    artifact_model: Any,
    entity_model: Any,
) -> tuple[set[str], set[str]]:
    """Return ``(taken_artifact_ids, taken_entity_ids)`` for preserved PKs.

    Collision-safe identity (ADR-014 §3, issue #1194): exported identity
    columns are a *hint*. In two batched queries this resolves which of them
    are still free; a taken id falls through to a fresh UUID on insert. A
    same-workspace hit never reaches here — the natural-key dedupe already
    turned it into a ``DUPLICATE`` skip.

    The lookup deliberately uses ``unscoped`` (every tenant): ``id`` is the
    entity's / ``Artifact``'s *global* primary key, so an id already taken in
    **another** tenant must be detected too — otherwise adopting it violates
    ``pl_artifact_pkey`` and rolls back the whole batch. Scoping this query to
    the importing tenant (backend review S4: cross-tenant existence oracle)
    would trade a weak, internal side channel for a hard import failure and is
    therefore not done; the response never names the hit.
    """
    preserved_artifact_ids: list[Any] = []
    preserved_entity_ids: list[Any] = []
    identity_columns = {
        col: kind for col, kind in spec if col in _IDENTITY_COLUMNS
    }
    for _row_num, row in rows:
        for col, kind in identity_columns.items():
            if col not in row:
                continue
            try:
                value = _import_value(row.get(col), kind, column=col)
            except _CellValueError:
                # Backend review S1: a malformed identity cell must not abort
                # the batch here. Identity columns are a *hint* (ADR-014 §3), and
                # the row is already rejected by ``_cell_coercion_errors`` before
                # it can reach the insert path; skipping keeps this helper safe
                # for a direct caller that skips validation.
                continue
            if value is None:
                continue
            if col == "artifact_id":
                preserved_artifact_ids.append(value)
            elif col == "id":
                preserved_entity_ids.append(value)

    taken_artifact_ids = (
        {
            str(pk)
            for pk in artifact_model.unscoped.filter(
                id__in=preserved_artifact_ids
            ).values_list("id", flat=True)
        }
        if preserved_artifact_ids
        else set()
    )
    taken_entity_ids = (
        {
            str(pk)
            for pk in entity_model.unscoped.filter(
                id__in=preserved_entity_ids
            ).values_list("id", flat=True)
        }
        if preserved_entity_ids
        else set()
    )
    return taken_artifact_ids, taken_entity_ids


def _canonical_lifecycle_status(raw: Any, lifecycle_status_model: Any) -> Any:
    """Map a CSV ``lifecycle_status`` cell onto the model's enum value.

    Backend review S2: the previous expression forced ``ACTIVE`` for every value
    outside ``model.values`` — a typo such as ``"activ"`` silently reactivated
    an artifact. Now:

    * empty/absent cell -> ``None`` (the caller then leaves ``Artifact`` at its
      model default),
    * a known value (case-insensitively, folded onto the canonical spelling) ->
      that value,
    * anything else -> ``None`` as well, because such a row is already rejected
      by :func:`_cell_coercion_errors` before any insert. Returning ``None``
      keeps this helper from *ever* substituting a value on its own.
    """
    token = "" if raw is None else str(raw).strip()
    if not token:
        return None
    for value in lifecycle_status_model.values:
        if token.casefold() == str(value).casefold():
            return value
    return None


def _parse_import_row(
    row: Mapping[str, str], *, ic: _ImportContext
) -> _ImportRow:
    """Parse one CSV row into identity, content and workflow projections."""
    identity: dict[str, Any] = {}
    content: dict[str, Any] = {}
    for col, kind in ic.spec:
        if col not in row:
            continue
        value = _import_value(row.get(col), kind, column=col)
        if col in _IDENTITY_COLUMNS:
            identity[col] = value
        elif value is None and kind != "json":
            # Empty optional value -> fall back to the model default. Booleans
            # are covered: an empty ``suspect`` cell means "not supplied", so
            # the model default (``False``) applies — it is never an assertion
            # that the flag is off (backend review S2).
            continue
        else:
            content[col] = value

    # Status is a workflow mirror, not a plain field (REQ-143). Task 12:
    # never put "status" back into *content* — the column is dropped.
    mapped_status = None
    if ic.has_status_column:
        status_raw = content.pop("status", None)
        mapped_status = _map_status(status_raw or "", ic.valid_states)

    lifecycle_status_value = None
    if ic.has_lifecycle_status_column:
        lifecycle_status_value = _canonical_lifecycle_status(
            content.pop("lifecycle_status", None), ic.lifecycle_status_model
        )

    # TestCase type normalisation (#816, #953): fold the CSV cell onto the
    # canonical lowercase vocabulary; drop a retired alias rather than abort.
    if ic.entity_type == "TestCase":
        raw_test_type = content.get("test_type")
        if raw_test_type is not None:
            canonical_test_type = canonical_test_type_or_none(raw_test_type)
            if canonical_test_type is None:
                content.pop("test_type", None)
            else:
                content["test_type"] = canonical_test_type

    return _ImportRow(
        identity=identity,
        content=content,
        mapped_status=mapped_status,
        lifecycle_status_value=lifecycle_status_value,
    )


def _create_entity_pair(
    parsed: _ImportRow, *, ic: _ImportContext, ctx: AuthContext
) -> Any:
    """Create the backing Artifact and its specialised entity, return entity.

    Collision-safe identity is applied here (adopt a preserved id only while
    free) and caller-supplied audit timestamps are written with a follow-up
    ``QuerySet.update()`` to bypass ``auto_now``/``auto_now_add``.
    """
    identity = parsed.identity
    preserved_id = identity.get("id")
    preserved_artifact_id = identity.get("artifact_id")
    version = identity.get("version")
    created_at = identity.get("created_at")
    modified_at = identity.get("modified_at") or identity.get("updated_at")

    # ---- Backing Artifact (every entity type has one) ----
    artifact_kwargs: dict[str, Any] = dict(
        tenant=ic.tenant,
        workspace=ic.workspace,
        artifact_type=ic.artifact_type_tag,
    )
    if (
        preserved_artifact_id is not None
        and str(preserved_artifact_id) not in ic.taken_artifact_ids
    ):
        artifact_kwargs["id"] = preserved_artifact_id
        ic.taken_artifact_ids.add(str(preserved_artifact_id))
    if parsed.lifecycle_status_value is not None:
        artifact_kwargs["lifecycle_status"] = parsed.lifecycle_status_value
    artifact = ic.models.artifact.objects.create(**artifact_kwargs)

    # ---- Entity row ----
    if ic.entity_type in _PERSISTENCE_ENTITY_TYPES:
        model = ic.entity_model
        create_kwargs: dict[str, Any] = dict(
            tenant=ic.tenant, artifact=artifact, **parsed.content
        )
        # #133/#1402: carry the denormalized workspace FK (backs the
        # (workspace, uid) partial UniqueConstraint); content must not decide it.
        create_kwargs["workspace"] = ic.workspace
        mod_field = "modified_at"
    else:  # Adr / Risk / Issue
        model = ic.entity_model
        create_kwargs = dict(
            artifact=artifact,
            workspace_id=ic.workspace.id,
            tenant_id=ic.tenant.id,
            **parsed.content,
        )
        # Preserve exported author, else attribute to the importing user.
        created_by = identity.get("created_by_name")
        create_kwargs["created_by_name"] = (
            created_by if created_by else str(ctx.user_id)
        )
        mod_field = "updated_at"

    if preserved_id is not None and str(preserved_id) not in ic.taken_entity_ids:
        create_kwargs["id"] = preserved_id
        ic.taken_entity_ids.add(str(preserved_id))
    if version is not None:
        create_kwargs["version"] = version

    obj = model.objects.create(**create_kwargs)

    # ---- Preserve audit timestamps (bypass auto_now/auto_now_add) ----
    ts_updates: dict[str, Any] = {}
    if created_at is not None:
        ts_updates["created_at"] = created_at
    if modified_at is not None:
        ts_updates[mod_field] = modified_at
    if ts_updates:
        model.objects.filter(pk=obj.pk).update(**ts_updates)

    return obj


# ---------- Service ----------


class ImportService(ServiceBase):
    """Atomic CSV bulk import for domain entities.

    COMP-AS-009. REQ-L3-IMP-001 (parsing), REQ-L3-IMP-002 (atomicity),
    REQ-L3-IMP-003 (1000-row limit), REQ-L3-IMP-004 (audit).

    Usage::

        svc = ImportService()
        result = svc.import_csv(
            csv_text=file_content,
            entity_type="Requirement",
            workspace_id=ws_uuid,
            ctx=auth_ctx,
        )
        if not result.success:
            print(result.errors)
    """

    def __init__(self, models: _ImportModelRegistry | None = None) -> None:
        """Create the importer, optionally injecting the ORM model registry.

        ``models`` is the seam that keeps the six Django-model imports out of
        the hot insert path (R2C-006). It is lazy by default so plain
        ``ImportService()`` construction stays identical for all callers.
        """
        self._models = models

    @property
    def _model_registry(self) -> _ImportModelRegistry:
        """Return the injected registry, building the default one on first use."""
        if self._models is None:
            self._models = _build_default_model_registry()
        return self._models

    def import_csv(
        self,
        csv_text: str,
        entity_type: str,
        workspace_id: UUID | str,
        ctx: AuthContext,
        artifact_type_tag: str = "",
        *,
        dry_run: bool = False,
        conflict_policy: str = CONFLICT_VERSION_GUARD,
        reconcile_status: bool = False,
    ) -> ImportResult:
        """Parse, validate, and atomically persist CSV rows.

        REQ-L3-IMP-001: validation with full error report.
        REQ-L3-IMP-002: single transaction.atomic() for all inserts.
        REQ-L3-IMP-003: max 1000 rows enforced before any DB write.

        Args:
            csv_text: Raw CSV content string (RFC 4180).
            entity_type: "Requirement" | "ArchitectureElement" | "TestCase"
            workspace_id: Target workspace UUID.
            ctx: AuthContext for tenant scoping and audit.
            artifact_type_tag: Optional artifact_type tag string.

        Returns:
            ImportResult with success flag, counts, and per-row errors.

        Raises:
            ValidationError: entity_type invalid, workspace_id malformed, or row
                count exceeds limit.
            NotFoundError: the workspace does not exist or belongs to another
                tenant.
        """
        ws_uuid = self._prepare_import(entity_type, workspace_id, ctx)

        # ---------- BOM handling (Finding 083) ----------
        # Excel writes a UTF-8 BOM (U+FEFF). Without stripping it the first
        # header cell becomes "\ufefftitle", every row's title lookup misses and
        # the import reports the misleading "title is missing or empty" instead
        # of naming the real cause. The REST layer decodes with ``utf-8-sig``;
        # stripping here too keeps direct service callers (and tests) correct.
        warnings: list[str] = []
        if csv_text.startswith("\ufeff"):
            csv_text = csv_text[1:]
            warnings.append(
                "UTF-8 BOM detected and removed from the uploaded file."
            )

        # ---------- Parse CSV (RFC 4180) ----------
        rows, parse_errors, header_fields = self._parse_csv(csv_text)

        return self._import_parsed(
            rows=rows,
            entity_type=entity_type,
            workspace_id=ws_uuid,
            ctx=ctx,
            artifact_type_tag=artifact_type_tag,
            header_fields=header_fields,
            warnings=warnings,
            parse_errors=parse_errors,
            max_rows=_MAX_ROWS,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
            reconcile_status=reconcile_status,
        )

    def import_rows(
        self,
        rows: Sequence[Mapping[str, str]],
        entity_type: str,
        workspace_id: UUID | str,
        ctx: AuthContext,
        artifact_type_tag: str = "",
        *,
        max_rows: int = _MAX_ROWS,
        dry_run: bool = False,
        conflict_policy: str = CONFLICT_VERSION_GUARD,
        reconcile_status: bool = False,
    ) -> ImportResult:
        """Validate and atomically persist already-parsed rows.

        The native counterpart of :meth:`import_csv` (plan F1.3-T2): callers
        that build their rows in Python (``migrate_se_docs``) no longer have to
        serialise them to CSV and let the parser read them back. Both entry
        points feed the exact same private pipeline, so there is one
        validator, one attribute gate (#881), one natural-key dedupe
        (ADR-014 §3) and one atomic insert.

        Row numbers are 1-based (matching a caller's own indexing) and the
        header-field list is the union of all row keys in first-seen order, so
        the unrecognised-column warning keeps working for native callers too.

        Args:
            rows: Already-parsed records (``Mapping`` of cell name -> text).
            entity_type: "Requirement" | "ArchitectureElement" | "TestCase" | …
            workspace_id: Target workspace UUID.
            ctx: AuthContext for tenant scoping and audit.
            artifact_type_tag: Optional artifact_type tag string.
            max_rows: Row ceiling for this call (default ``_MAX_ROWS``).

        Returns:
            ImportResult with success flag, counts, and per-row errors.

        Raises:
            ValidationError: entity_type invalid, workspace_id malformed, or row
                count exceeds limit.
            NotFoundError: the workspace does not exist or belongs to another
                tenant.
        """
        ws_uuid = self._prepare_import(entity_type, workspace_id, ctx)

        numbered = [(index, dict(row)) for index, row in enumerate(rows, start=1)]
        header_fields = list(dict.fromkeys(key for _, row in numbered for key in row))

        return self._import_parsed(
            rows=numbered,
            entity_type=entity_type,
            workspace_id=ws_uuid,
            ctx=ctx,
            artifact_type_tag=artifact_type_tag,
            header_fields=header_fields,
            warnings=[],
            parse_errors=[],
            max_rows=max_rows,
            dry_run=dry_run,
            conflict_policy=conflict_policy,
            reconcile_status=reconcile_status,
        )

    def _prepare_import(
        self,
        entity_type: str,
        workspace_id: UUID | str,
        ctx: AuthContext,
    ) -> UUID:
        """Shared pre-flight for every import entry point.

        Tenant propagation, the write-permission check, the entity-type guard
        and the workspace-id shape check run in the same order for
        :meth:`import_csv` and :meth:`import_rows`, so neither path can bypass a
        check the other one applies (REQ-L2-AS-021/022, REQ-L3-IMP-001).

        Backend review S3: ``UUID(str(workspace_id))`` used to raise a bare
        ``ValueError`` that escaped as an unhandled 500. A malformed id is a
        request defect, hence ``ValidationError`` (400). Whether the id *exists*
        (and belongs to the caller's tenant) is answered by
        :meth:`_prepare_import_context`, which turns ``DoesNotExist`` into
        ``NotFoundError`` (404).
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        if entity_type not in _VALID_ENTITY_TYPES:
            raise ValidationError(
                f"Unsupported entity_type '{entity_type}'. "
                f"Allowed: {sorted(_VALID_ENTITY_TYPES)}"
            )

        try:
            return UUID(str(workspace_id))
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                f"Invalid workspace_id {workspace_id!r}: expected a UUID."
            ) from exc

    def _import_parsed(
        self,
        *,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        ctx: AuthContext,
        artifact_type_tag: str = "",
        header_fields: Sequence[str],
        warnings: list[str],
        parse_errors: list[ImportRowError],
        max_rows: int = _MAX_ROWS,
        dry_run: bool = False,
        conflict_policy: str = CONFLICT_VERSION_GUARD,
        reconcile_status: bool = False,
    ) -> ImportResult:
        """The single validation + insert pipeline shared by every entry point.

        ``rows`` are ``(row_number, cell-dict)`` pairs, ``parse_errors`` are the
        parser's RFC 4180 findings (empty for the native path) and ``warnings``
        carries notices the caller collected before parsing (e.g. the BOM
        message). Must be called after :meth:`_prepare_import`; it does no
        pre-flight checks of its own beyond the row ceiling.

        REQ-L3-IMP-001: validation with a full per-row error report.
        REQ-L3-IMP-002: single transaction.atomic() for all inserts.
        REQ-L3-IMP-003: row ceiling enforced before any DB write.

        P4 (D2/D3/D5/D6): ``dry_run`` runs the full pipeline and rolls it back;
        ``conflict_policy`` selects version-guard (default) / update / skip /
        error; ``reconcile_status`` soft-marks absent rows instead of deleting.
        """
        if conflict_policy not in VALID_CONFLICT_POLICIES:
            raise ValidationError(
                f"Unsupported conflict_policy {conflict_policy!r}; allowed: "
                f"{sorted(VALID_CONFLICT_POLICIES)}."
            )
        # fix #120: unrecognised header columns (typos, un-mapped German
        # labels like "Beschreibung") are silently dropped by _insert_rows'
        # spec-driven loop, which iterates ENTITY_FIELD_SPECS rather than the
        # row's own keys. Surface them as a warning so an import that quietly
        # lost an entire column's data isn't reported as a clean success.
        unknown_columns = self._unknown_columns(header_fields, entity_type)
        if unknown_columns:
            warnings.append(
                "Unrecognized column(s) ignored, their data was NOT imported: "
                f"{', '.join(unknown_columns)}. Expected columns for "
                f"'{entity_type}': {', '.join(sorted(c for c, _ in ENTITY_FIELD_SPECS[entity_type]))}."
            )

        if parse_errors:
            return self._failure_result(
                entity_type=entity_type,
                rows=rows,
                errors=parse_errors,
                cause_code=CAUSE_QUOTING_ERROR,
                status="validation_error",
                warnings=warnings,
            )

        if len(rows) > max_rows:
            raise ValidationError(
                f"CSV exceeds maximum row limit of {max_rows} "
                f"(got {len(rows)} data rows)."
            )

        # ---------- Validate all rows, collect a per-row error report ----------
        # ADR-014 §2 / REQ-L3-IMP-001 (issue #1195): a validation error fails
        # only its own row; the remaining valid rows are still persisted
        # (partial success => 207). Grouping by row number also yields exactly
        # one ``items`` entry per failed row instead of one per error.
        row_errors: dict[int, list[ImportRowError]] = {}
        for row_num, row in rows:
            for err in self._validate_row(row_num, row, entity_type):
                row_errors.setdefault(row_num, []).append(err)

        # Ledger gap #1 / issue #881: same central gate the REST ViewSets
        # (WorkflowTransitionsMixin._validate_attribute_definition) and the
        # MCP artifact-write tools (mcp_server.tools.base.validate_artifact_write)
        # go through -- CSV bulk import used to bypass it entirely.
        for err in self._validate_attribute_definitions(rows, entity_type, workspace_id, ctx):
            row_errors.setdefault(err.row_number, []).append(err)

        # A missing required field is reported by both ``_validate_row`` and the
        # shared attribute gate; collapse the duplicate wording per row so one
        # row maps to one non-redundant cause (issue #1195).
        for row_num, errs in row_errors.items():
            row_errors[row_num] = self._dedupe_row_errors(errs)

        validation_errors: list[ImportRowError] = [
            err for errs in row_errors.values() for err in errs
        ]
        failed_count = len(row_errors)
        valid_rows = [(num, row) for num, row in rows if num not in row_errors]
        total_count = len(rows)

        # ---------- P4/D2: version-guard vs. explicit update ----------
        # Determine which valid rows already have a counterpart in the target
        # workspace. A divergent exported ``version`` is a VERSION_CONFLICT
        # under the default policy; ``update`` routes the row to the authoritative
        # in-place updater instead of the create path (D12/D12b).
        (
            valid_rows,
            update_rows,
            conflict_items,
            skipped_conflict_items,
            failed_delta,
        ) = self._classify_conflict_rows(
            valid_rows=valid_rows,
            entity_type=entity_type,
            workspace_id=workspace_id,
            conflict_policy=conflict_policy,
        )
        failed_count += failed_delta

        # ---------- Natural-key dedupe (ADR-014 §3, Finding 072) ----------
        # A repeated upload (or a file with repeated rows) must not duplicate
        # entities: the second occurrence of an entity's natural key (``uid``
        # > ``id`` > normalised ``title``) is skipped as ``DUPLICATE``. This
        # runs before any write, so a full re-import of the same file is a
        # no-op instead of an IntegrityError or a silent duplicate. Only
        # validation-clean rows are candidates -- a failed row is reported as
        # failed, never folded into the skip count.
        if valid_rows:
            kept_rows, duplicate_items = self._dedupe_rows(
                rows=valid_rows, entity_type=entity_type, workspace_id=workspace_id
            )
        else:
            kept_rows, duplicate_items = [], []
        duplicate_count = len(duplicate_items)
        failed_items = self._failed_items(
            entity_type=entity_type,
            rows=rows,
            row_errors=row_errors,
            cause_code=CAUSE_MISSING_REQUIRED_FIELD,
        ) + conflict_items

        if conflict_policy == CONFLICT_ERROR and conflict_items:
            # D2 optional variant: a single divergent version rejects the
            # whole batch. No write has happened yet, so imported_count is 0.
            return self._result(
                success=False,
                imported_count=0,
                errors=validation_errors,
                status="validation_error",
                warnings=warnings,
                failed_count=failed_count,
                duplicate_count=duplicate_count,
                failed_items=failed_items,
                extra_items=conflict_items,
                skipped_conflict_items=skipped_conflict_items,
                duplicate_items=duplicate_items,
                total_count=total_count,
                dry_run=dry_run,
                conflicts=conflict_items,
            )

        if failed_count and not kept_rows and not update_rows:
            # Nothing was (or can be) persisted: every validation-clean row is
            # itself a duplicate. ``failed > 0`` => 422 (ADR-014 §2); the
            # duplicates stay ``skipped`` and neutral.
            return self._result(
                success=False,
                imported_count=0,
                errors=validation_errors,
                status="validation_error",
                warnings=warnings,
                failed_count=failed_count,
                duplicate_count=duplicate_count,
                failed_items=failed_items,
                skipped_conflict_items=skipped_conflict_items,
                duplicate_items=duplicate_items,
                total_count=total_count,
                dry_run=dry_run,
                conflicts=conflict_items,
            )

        if not kept_rows and not update_rows and not reconcile_status:
            # No failures and no insertable rows: either the file had no data
            # rows or every row was a duplicate. No write effect, no failure
            # (ADR-014 §1/§2).
            return self._result(
                success=True,
                imported_count=0,
                errors=[],
                status="ok",
                warnings=warnings,
                duplicate_count=duplicate_count,
                skipped_conflict_items=skipped_conflict_items,
                duplicate_items=duplicate_items,
                total_count=total_count,
                dry_run=dry_run,
                conflicts=conflict_items,
            )

        # ---------- Atomic insert / update / reconcile of all valid rows ----------
        try:
            with transaction.atomic():
                imported = self._insert_rows(
                    rows=kept_rows,
                    entity_type=entity_type,
                    workspace_id=workspace_id,
                    ctx=ctx,
                    artifact_type_tag=artifact_type_tag or entity_type,
                )
                updated = self._update_rows(
                    rows=update_rows,
                    entity_type=entity_type,
                    workspace_id=workspace_id,
                    ctx=ctx,
                    artifact_type_tag=artifact_type_tag or entity_type,
                )
                reconciled = (
                    self._reconcile_not_in_source(
                        rows=rows,
                        entity_type=entity_type,
                        workspace_id=workspace_id,
                        ctx=ctx,
                    )
                    if reconcile_status
                    else 0
                )

                # REQ-L3-IMP-004: batch audit event (suppressed on dry-run — the
                # enclosing transaction is rolled back anyway).
                if not dry_run:
                    self._audit(
                        ctx=ctx,
                        operation="create",
                        entity_type=entity_type,
                        entity_id=workspace_id,  # workspace as aggregate entity_id for batch
                        details={
                            "workspace_id": str(workspace_id),
                            "imported_count": imported,
                            "updated_count": updated,
                            "duplicate_count": duplicate_count,
                            "reconciled_count": reconciled,
                            "conflict_policy": conflict_policy,
                            "dry_run": dry_run,
                            "operation_type": "bulk_import",
                        },
                    )

                if dry_run:
                    # D5: the full pipeline (including per-row writes and
                    # reconciliation) really executes so the report is exact;
                    # only the final commit is withheld.
                    transaction.set_rollback(True)

        except (ValidationError, NotFoundError, PermissionDeniedError):
            # Backend review S3: a *domain* refusal resolved inside the insert
            # path (an unknown or foreign-tenant workspace -> NotFoundError) is
            # not a persistence failure. It must keep its own status (404/400/
            # 403) instead of being flattened into a batch-rollback envelope,
            # which the REST layer could only answer with 422. The atomic block
            # is already rolled back when this handler runs.
            raise
        except (TypeError, ValueError, AttributeError, KeyError, IndexError):
            raise
        except Exception as exc:
            # Finding 079: a rollback must name its cause. The previous empty
            # ``errors`` list made a failed import indistinguishable from a
            # clean one for any caller that only read ``errors``.
            #
            # CWE-209 (issue #1185): the exception's type/message/traceback can
            # contain psycopg/SQL internals. It is logged in full here and only
            # the stable ``CAUSE_PERSISTENCE_ERROR`` code plus a generic sentence
            # reach the client-facing result.
            logger.exception(
                "ImportService: DB error during atomic insert, rolling back. "
                "entity_type=%s workspace_id=%s error_type=%s",
                entity_type,
                workspace_id,
                type(exc).__name__,
            )
            message = PERSISTENCE_ERROR_MESSAGE
            persistence_item = self._failed_item(
                entity_type, 0, None, CAUSE_PERSISTENCE_ERROR, message
            )
            # A rollback voids every write of the batch: all rows that were not
            # skipped as duplicates are failed, independent of whether they had
            # passed validation or were about to be inserted (ADR-014 §2).
            rollback_failed = (
                total_count - duplicate_count
                or failed_count
                or len(kept_rows)
            )
            return self._result(
                success=False,
                imported_count=0,
                errors=[
                    ImportRowError(
                        row_number=0, field="persistence", message=message
                    )
                ],
                status="rollback",
                warnings=warnings,
                failed_count=rollback_failed,
                duplicate_count=duplicate_count,
                leading_items=[persistence_item],
                failed_items=failed_items,
                skipped_conflict_items=skipped_conflict_items,
                duplicate_items=duplicate_items,
                total_count=total_count,
                dry_run=dry_run,
                conflicts=conflict_items,
            )

        return self._result(
            success=(failed_count == 0),
            imported_count=imported,
            errors=validation_errors,
            status="ok" if failed_count == 0 else "validation_error",
            warnings=warnings,
            failed_count=failed_count,
            duplicate_count=duplicate_count,
            failed_items=failed_items,
            skipped_conflict_items=skipped_conflict_items,
            duplicate_items=duplicate_items,
            total_count=total_count,
            dry_run=dry_run,
            conflicts=conflict_items,
            updated_count=updated,
            reconciled_count=reconciled,
        )

    # ---------- Private helpers ----------

    def _classify_conflict_rows(
        self,
        *,
        valid_rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        conflict_policy: str,
    ) -> tuple[
        list[tuple[int, dict[str, str]]],
        list[tuple[int, dict[str, str]]],
        list[dict[str, Any]],
        list[dict[str, Any]],
        int,
    ]:
        """Split validated rows into create / update / conflict / skip buckets.

        P4/D2: a row whose natural key already exists in the workspace is
        routed by ``conflict_policy``:

        - ``update``: to the in-place updater (returned as the second list),
        - ``skip``: to the neutral conflict skips when the exported version
          diverges (third/fourth lists),
        - version-guard (default) / ``error``: to the hard conflicts; ``error``
          additionally aborts the whole batch in the caller.

        Rows with no counterpart (or no exported version to compare) stay in
        the first list. Returns ``(rows_to_create, rows_to_update,
        conflict_items, skipped_conflict_items, failed_delta)``, where
        ``failed_delta`` is the number of rows the version guard counted as
        failures.
        """
        update_rows: list[tuple[int, dict[str, str]]] = []
        conflict_items: list[dict[str, Any]] = []
        skipped_conflict_items: list[dict[str, Any]] = []
        failed_delta = 0
        if not valid_rows:
            return (
                valid_rows,
                update_rows,
                conflict_items,
                skipped_conflict_items,
                failed_delta,
            )

        existing_by_key = self._existing_entities_by_key(
            valid_rows, entity_type, workspace_id
        )
        kept_for_policy: list[tuple[int, dict[str, str]]] = []
        for row_num, row in valid_rows:
            key = self._natural_key(row)
            lookup_key = (key[0], key[1].casefold()) if key else None
            existing = existing_by_key.get(lookup_key) if lookup_key else None
            if existing is None:
                kept_for_policy.append((row_num, row))
                continue
            if conflict_policy == CONFLICT_UPDATE:
                update_rows.append((row_num, row))
                continue
            source_version = (row.get("version") or "").strip()
            stored_version = str(getattr(existing, "version", "") or "")
            if source_version and source_version != stored_version:
                message = (
                    f"Version conflict for {key[0]}={key[1]!r}: source "
                    f"version {source_version} != target version "
                    f"{stored_version}. Re-upload with conflict_policy=update "
                    "to overwrite."
                )
                conflict_item = self._failed_item(
                    entity_type,
                    row_num,
                    key[1],
                    CAUSE_VERSION_CONFLICT,
                    message,
                )
                if conflict_policy == CONFLICT_SKIP:
                    # D2 optional variant: a divergent version is a neutral
                    # skip, not a batch failure. Keep the target row intact.
                    skipped_conflict_items.append(conflict_item)
                    continue
                # version-guard (default) and error both record a failure;
                # `error` additionally aborts the whole batch in the caller.
                conflict_items.append(conflict_item)
                failed_delta += 1
                continue
            # No exported version to compare: fall through to the existing
            # natural-key dedupe (DUPLICATE), which is a neutral skip.
            kept_for_policy.append((row_num, row))

        return (
            kept_for_policy,
            update_rows,
            conflict_items,
            skipped_conflict_items,
            failed_delta,
        )

    def _update_rows(
        self,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        ctx: AuthContext,
        artifact_type_tag: str,
    ) -> int:
        """D2/D12: apply exported fields authoritatively to existing rows.

        Only reached with ``conflict_policy='update'``. Identity (``id`` /
        ``artifact_id``) and FK targets are never rewritten — D12b remaps them
        only for cross-workspace copies, which this in-place update is not.
        The source ``version`` is authoritative data (D12) and is carried over.
        """
        if not rows:
            return 0
        ic = self._prepare_import_context(
            rows, entity_type, workspace_id, artifact_type_tag
        )
        model_fields = {f.name for f in ic.entity_model._meta.fields}
        forbidden_fields = {"id", "tenant_id", "workspace_id", "artifact_id"}
        # H-227: resolve each target exactly like ``_split_by_conflict_policy``
        # matched it -- by case-folded natural key. The split matches
        # case-insensitively ("req-1" finds the stored "REQ-1"), so an
        # exact-match lookup here misses that row and silently drops it:
        # neither updated nor created. Reusing the split's own resolver keeps
        # both halves on one identity rule (and stays a bounded query count).
        existing_by_key = self._existing_entities_by_key(
            rows, entity_type, workspace_id
        )
        updated = 0
        for _row_num, row in rows:
            parsed = _parse_import_row(row, ic=ic)
            key = self._natural_key(row)
            if key is None:
                continue
            entity = existing_by_key.get((key[0], key[1].casefold()))
            if entity is None:
                continue
            for field, field_value in parsed.content.items():
                if field in model_fields and field not in forbidden_fields:
                    setattr(entity, field, field_value)
            source_version = parsed.identity.get("version")
            if source_version is not None and "version" in model_fields:
                entity.version = source_version
            entity.save()

            artifact_id = getattr(entity, "artifact_id", None)
            if artifact_id and parsed.lifecycle_status_value is not None:
                ic.models.artifact.objects.filter(pk=artifact_id).update(
                    lifecycle_status=parsed.lifecycle_status_value
                )
            if ic.definition is not None and parsed.mapped_status is not None:
                _apply_imported_workflow_state(
                    entity_id=entity.id,
                    item_type=entity_type,
                    workspace_id=workspace_id,
                    tenant=ic.tenant,
                    definition=ic.definition,
                    mapped_state=parsed.mapped_status,
                    source="CSV update",
                )
            updated += 1
        return updated

    @classmethod
    def _reconcile_not_in_source(
        cls,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        ctx: AuthContext,
    ) -> int:
        """D3/D3b: soft-mark rows absent from the source — never delete them.

        Every row of this type in the target workspace whose natural key is not
        among ``rows`` is moved to the type-specific terminal state (Requirement
        -> outdated, TestCase -> deprecated, …) and its backing Artifact carries
        ``not_in_source`` plus ``not_in_source_status`` in ``custom_fields``.
        Already-marked rows are skipped, which makes reconciliation idempotent.
        """
        from persistence.models import Artifact
        from workflow.models import WorkflowEngineDefinition

        target_status = _RECONCILE_STATUS_BY_TYPE.get(entity_type, "outdated")
        model = cls._entity_model(entity_type)
        scope = cls._workspace_filter(entity_type, workspace_id)
        source_keys: set[tuple[str, str]] = set()
        for _num, row in rows:
            key = cls._natural_key(row)
            if key is not None:
                source_keys.add((key[0], key[1].casefold()))

        definition = WorkflowEngineDefinition.objects.filter(
            workspace_id=str(workspace_id), item_type=entity_type
        ).first()

        entity_qs = model.objects.filter(**scope)
        artifact_ids = entity_qs.exclude(artifact_id__isnull=True).values_list(
            "artifact_id", flat=True
        )
        artifacts_by_id = {
            str(pk): artifact
            for pk, artifact in Artifact.unscoped.filter(pk__in=artifact_ids).in_bulk().items()
        }

        reconciled = 0
        for entity in entity_qs.iterator():
            candidates: list[tuple[str, str]] = []
            uid = getattr(entity, "uid", None)
            if uid:
                candidates.append(("uid", str(uid).casefold()))
            candidates.append(("id", str(entity.pk).casefold()))
            title = getattr(entity, "title", None)
            if title:
                candidates.append(("title", str(title).casefold()))
            if any(key in source_keys for key in candidates):
                continue

            artifact_id = getattr(entity, "artifact_id", None)
            if artifact_id is None:
                continue
            artifact = artifacts_by_id.get(str(artifact_id))
            if artifact is None:
                continue
            custom_fields = dict(artifact.custom_fields or {})
            if custom_fields.get(NOT_IN_SOURCE_FIELD) is True:
                continue
            custom_fields[NOT_IN_SOURCE_FIELD] = True
            custom_fields[NOT_IN_SOURCE_STATUS_FIELD] = target_status
            artifact.custom_fields = custom_fields
            artifact.save(update_fields=["custom_fields"])

            if definition is not None:
                valid_states = list(
                    (definition.workflow_json or {}).get("states", [])
                )
                mapped = _map_status(target_status, valid_states)
                _apply_imported_workflow_state(
                    entity_id=entity.id,
                    item_type=entity_type,
                    workspace_id=workspace_id,
                    tenant=artifact.tenant,
                    definition=definition,
                    mapped_state=mapped,
                    source="CSV reconcile",
                )
            reconciled += 1
        return reconciled

    @staticmethod
    def _failed_item(
        entity_type: str,
        row_number: int,
        identifier: str | None,
        cause_code: str,
        message: str,
        status_value: str = "failed",
    ) -> dict[str, Any]:
        """Build one structured v2 outcome entry (ADR-014 §1)."""
        return {
            "row": row_number,
            "identifier": identifier,
            "kind": entity_type,
            "status": status_value,
            "cause": {"code": cause_code, "message": message},
        }

    @staticmethod
    def _dedupe_row_errors(errors: list[ImportRowError]) -> list[ImportRowError]:
        """Collapse duplicate messages for a single row, first-seen order kept.

        ``_validate_row`` and the shared attribute gate independently report the
        same missing required field with different wording; once the attribute
        wrap names the field the two messages are identical and this drops the
        second (issue #1195).
        """
        seen: set[str] = set()
        unique: list[ImportRowError] = []
        for error in errors:
            key = error.message.strip().casefold()
            if key in seen:
                continue
            seen.add(key)
            unique.append(error)
        return unique

    @staticmethod
    def _row_error_message(errors: list[ImportRowError]) -> str:
        """Join one row's distinct error messages into a single full message."""
        messages: list[str] = []
        for error in errors:
            if error.message and error.message not in messages:
                messages.append(error.message)
        return "; ".join(messages) if messages else "Row failed validation."

    @staticmethod
    def _cause_code_for_errors(
        errors: list[ImportRowError], default: str
    ) -> str:
        """Return the machine-readable cause code for one row's error list.

        ADR-014 §1 defines ``MISSING_REQUIRED_FIELD`` and ``INVALID_VALUE`` as
        distinct causes, but ``_failed_items`` used to stamp every failed
        validation row with ``MISSING_REQUIRED_FIELD`` — even when the row only
        tripped a length, enum or attribute-gate rule (review I1). Derive the
        code per row instead: ``MISSING_REQUIRED_FIELD`` when the row carries
        at least one missing-required error, otherwise ``INVALID_VALUE``.

        A caller ``default`` other than ``MISSING_REQUIRED_FIELD`` is left
        untouched, so non-validation causes (e.g. the parse path's
        ``QUOTING_ERROR``) keep their exact code.
        """
        if default != CAUSE_MISSING_REQUIRED_FIELD:
            return default
        if any(
            error.message.startswith(_MISSING_REQUIRED_PREFIX) for error in errors
        ):
            return CAUSE_MISSING_REQUIRED_FIELD
        return CAUSE_INVALID_VALUE

    @classmethod
    def _failed_items(
        cls,
        *,
        entity_type: str,
        rows: list[tuple[int, dict[str, str]]],
        row_errors: dict[int, list[ImportRowError]],
        cause_code: str,
    ) -> list[dict[str, Any]]:
        """Build exactly one structured outcome entry per failed row.

        Each entry carries the row's full message (all distinct causes joined)
        so a row with several errors does not fan out into several ``items``
        (issue #1195).
        """
        row_by_number = {num: row for num, row in rows}
        items: list[dict[str, Any]] = []
        for row_number, errors in row_errors.items():
            row = row_by_number.get(row_number)
            identifier = None
            if row is not None:
                identifier = (
                    (row.get("uid") or "").strip()
                    or (row.get("id") or "").strip()
                    or (row.get("title") or "").strip()
                    or None
                )
            items.append(
                cls._failed_item(
                    entity_type,
                    row_number,
                    identifier,
                    cls._cause_code_for_errors(errors, cause_code),
                    cls._row_error_message(errors),
                )
            )
        return items

    @staticmethod
    def _result(
        *,
        success: bool,
        imported_count: int,
        errors: list[ImportRowError],
        status: str,
        warnings: list[str],
        total_count: int,
        duplicate_count: int = 0,
        failed_count: int = 0,
        skipped_conflict_items: Sequence[dict[str, Any]] = (),
        failed_items: Sequence[dict[str, Any]] = (),
        duplicate_items: Sequence[dict[str, Any]] = (),
        extra_items: Sequence[dict[str, Any]] = (),
        leading_items: Sequence[dict[str, Any]] = (),
        dry_run: bool = False,
        conflicts: list[dict[str, Any]] | None = None,
        updated_count: int = 0,
        reconciled_count: int = 0,
        skipped_count: int | None = None,
    ) -> ImportResult:
        """Single construction point for every ``ImportResult`` envelope.

        ``_import_parsed`` and ``_failure_result`` used to repeat the same two
        expressions at every exit; they live here once:

        * ``skipped_count`` — the neutral duplicate total plus the conflict rows
          a ``skip`` policy set aside. ``_failure_result`` overrides it with the
          legacy pre-ADR ``len(rows)`` value.
        * ``items`` — the per-row outcome groups concatenated in a fixed order:
          ``leading_items`` (the synthetic persistence row of a rollback), then
          ``failed_items``, ``extra_items`` (conflict rows the ``error`` policy
          lists a second time), ``skipped_conflict_items`` and
          ``duplicate_items``.

        ``errors``/``warnings``/``status``/``total_count`` stay mandatory so a
        caller can never inherit a default that contradicts its own contract;
        every other field keeps the dataclass default. Lists are passed through
        as given (no copy); only ``items`` is always freshly built and
        ``conflicts`` gets a fresh empty list when the caller passes none.
        """
        return ImportResult(
            success=success,
            imported_count=imported_count,
            skipped_count=(
                duplicate_count + len(skipped_conflict_items)
                if skipped_count is None
                else skipped_count
            ),
            errors=errors,
            status=status,
            warnings=warnings,
            failed_count=failed_count,
            duplicate_count=duplicate_count,
            items=[
                *leading_items,
                *failed_items,
                *extra_items,
                *skipped_conflict_items,
                *duplicate_items,
            ],
            total_count=total_count,
            dry_run=dry_run,
            conflicts=conflicts if conflicts is not None else [],
            updated_count=updated_count,
            reconciled_count=reconciled_count,
        )

    def _failure_result(
        self,
        *,
        entity_type: str,
        rows: list[tuple[int, dict[str, str]]],
        errors: list[ImportRowError],
        cause_code: str,
        status: str,
        warnings: list[str],
    ) -> ImportResult:
        """Build an all-or-nothing failure result with a structured item list.

        The v2 ``items`` list is derived from ``errors`` grouped per row so a
        failed import always carries at least one named cause (Finding 079) and
        exactly one entry per failed row (issue #1195); the legacy
        ``errors``/``skipped_count`` fields keep their pre-ADR values.
        """
        grouped: dict[int, list[ImportRowError]] = {}
        for error in errors:
            grouped.setdefault(error.row_number, []).append(error)
        items = self._failed_items(
            entity_type=entity_type,
            rows=rows,
            row_errors=grouped,
            cause_code=cause_code,
        )
        failed_rows = len(grouped) or (len(rows) or 1)
        return self._result(
            success=False,
            imported_count=0,
            errors=errors,
            status=status,
            warnings=warnings,
            failed_count=failed_rows,
            failed_items=items,
            # Legacy pre-ADR value: a batch rejection skips the whole file.
            skipped_count=len(rows),
            total_count=max(len(rows), failed_rows),
        )

    @classmethod
    def _entity_model(cls, entity_type: str) -> Any:
        """Return the ORM model for *entity_type* (lazy to avoid app-loading)."""
        from application.models import Adr, Issue, Risk
        from persistence.models import (
            ArchitectureElement,
            Requirement,
            StakeholderNeed,
            TestCase,
        )

        models = {
            "StakeholderNeed": StakeholderNeed,
            "Requirement": Requirement,
            "ArchitectureElement": ArchitectureElement,
            "TestCase": TestCase,
            "Adr": Adr,
            "Risk": Risk,
            "Issue": Issue,
        }
        return models[entity_type]

    @staticmethod
    def _coerce_valid_uuids(values: list[str]) -> list[str]:
        """Return valid UUID strings from *values*, skipping invalid values."""
        valid = []
        for value in set(values):
            try:
                valid.append(str(UUID(value)))
            except (ValueError, AttributeError, TypeError):
                continue
        return valid

    @staticmethod
    def _entity_column_raw(entity: Any, column: str) -> Any:
        """Return the raw value of the entity's natural-key column."""
        if column == "title":
            return getattr(entity, "title", None)
        elif column == "id":
            return getattr(entity, "id", None)
        else:
            return getattr(entity, "uid", None)

    @classmethod
    def _existing_entities_by_key(
        cls,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
    ) -> dict[tuple[str, str], Any]:
        """Map each row's natural key to an existing row in the target workspace.

        Used by the P4 version-guard/update split. Bounded to a handful of
        queries (one per key column) and scoped to the target workspace, so a
        same-named entity in another workspace never triggers a false conflict.
        """
        model = cls._entity_model(entity_type)
        scope = cls._workspace_filter(entity_type, workspace_id)
        by_key: dict[tuple[str, str], Any] = {}
        columns: dict[str, list[str]] = {"uid": [], "id": [], "title": []}
        for _num, row in rows:
            key = cls._natural_key(row)
            if key is not None:
                columns[key[0]].append(key[1])
        for column, values in columns.items():
            if not values:
                continue
            if column == "id":
                valid = cls._coerce_valid_uuids(values)
                if not valid:
                    continue
                entities = model.objects.filter(**scope, pk__in=valid)
            else:
                q_filter = Q()
                for value in set(values):
                    q_filter |= Q(**{f"{column}__iexact": value})
                entities = model.objects.filter(q_filter, **scope)
            for entity in entities:
                raw = cls._entity_column_raw(entity, column)
                if raw is None:
                    continue
                by_key.setdefault((column, str(raw).casefold()), entity)
        return by_key

    @staticmethod
    def _natural_key(row: dict[str, str]) -> tuple[str, str] | None:
        """Return the entity's natural key as ``(column, value)`` (untouched).

        Priority (ADR-014 §3, CSV natural key): the stable business id ``uid``
        (REQ-L2-RF-025 AC3) first, then the exported primary ``id`` (round-trip
        CSV), then the normalised ``title`` for hand-authored files without
        identity columns. The raw value is returned so DB lookups can match it
        exactly; comparison is case-folded by :meth:`_dedupe_rows`.
        """
        uid = (row.get("uid") or "").strip()
        if uid:
            return ("uid", uid)
        row_id = (row.get("id") or "").strip()
        if row_id:
            return ("id", row_id)
        title = (row.get("title") or "").strip()
        if title:
            return ("title", title)
        return None

    @staticmethod
    def _workspace_filter(entity_type: str, workspace_id: UUID) -> dict[str, Any]:
        """ORM filter kwargs scoping a lookup to the target workspace."""
        if entity_type in _APP_ENTITY_TYPES:
            return {"workspace_id": workspace_id}
        return {"artifact__workspace_id": workspace_id}

    @classmethod
    def _dedupe_rows(
        cls,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
    ) -> tuple[list[tuple[int, dict[str, str]]], list[dict[str, Any]]]:
        """Split *rows* into (kept, duplicate items) using the natural key.

        A row is a duplicate when its natural key was already seen earlier in
        this file **or** already exists in the target workspace. Duplicates are
        ``skipped`` with ``cause.code = DUPLICATE`` (ADR-014 §1/§3); the first
        occurrence wins and is returned for insertion.

        Issue #1178 — the natural key alone is not a duplicate verdict. An
        exported CSV carries a **unique** ``id`` (or ``uid``) per row, so for
        such a file the natural key never looked at the title column at all:
        re-importing an export of 880 rows with 32 distinct titles created 880
        rows again, because every row's own identity made it "new". The row's
        ``title`` is therefore checked as an *additional* key — against the
        titles already accepted from this file and against the titles already
        stored in the target workspace. Consequences: a row whose ``id``/``uid``
        is unique but whose title already exists in the workspace is now
        skipped, and two rows of the same file with case-fold-equal titles are
        duplicates of each other (first occurrence wins). A title that exists
        only in a *different* workspace stays a new row, exactly like the ``id``
        match below (issue #1194).
        """
        model = cls._entity_model(entity_type)
        scope = cls._workspace_filter(entity_type, workspace_id)

        # Collect candidate key values by column so the existence checks stay a
        # bounded number of queries (O(1) regardless of file size).
        uids = {
            value
            for _num, row in rows
            for col, value in [cls._natural_key(row) or ("", "")]
            if col == "uid" and value
        }
        ids = {
            value
            for _num, row in rows
            for col, value in [cls._natural_key(row) or ("", "")]
            if col == "id" and value
        }
        # Issue #1178: collect the title of *every* row, not only of the rows
        # whose natural key is the title — an ``id``-keyed row must be compared
        # by title too. An empty title is not a matchable key.
        titles = {
            value
            for _num, row in rows
            for value in [(row.get("title") or "").strip()]
            if value
        }

        existing_uids = set()
        if uids:
            existing_uids = {
                (uid or "").casefold()
                for uid in model.objects.filter(**scope, uid__in=list(uids)).values_list(
                    "uid", flat=True
                )
            }

        existing_ids = set()
        if ids:
            valid_ids: list[str] = []
            for value in ids:
                try:
                    valid_ids.append(str(UUID(value)))
                except ValueError:
                    # A malformed ``id`` is not matchable; the insert path will
                    # report it as its own error instead of failing here.
                    continue
            if valid_ids:
                # Scope the exported-``id`` match to the *target* workspace
                # (issue #1194). ``id`` is the entity's primary key and the CSV
                # round-trip column, but a primary key is unique across the
                # whole database — matching it globally would classify the
                # source record of an export->import migration into another
                # workspace as a "duplicate" and silently drop it. A hit in the
                # target workspace is still a duplicate (ADR-014 §3); a hit in
                # a *different* workspace is a new row that gets a fresh
                # identity in ``_insert_rows``.
                existing_ids = {
                    str(pk).casefold()
                    for pk in model.objects.filter(
                        **scope, id__in=valid_ids
                    ).values_list("id", flat=True)
                }

        existing_titles = set()
        if titles:
            # Issue #1178: the title lookup is case-insensitive by design.
            # ``title__IN`` compares byte-exact in PostgreSQL, so "Foo Bar" and
            # "foo bar" were two different titles there and only the
            # ``casefold()`` applied to the *result* left an illusion of a
            # case-insensitive check. The OR-ed ``title__iexact`` terms fold the
            # case inside the database — the same rule the in-file comparison
            # below applies with ``casefold()``.
            #
            # Still workspace-scoped via ``scope`` (issue #1194): a title that
            # exists in another workspace is not a duplicate here.
            title_query = Q()
            for value in titles:
                title_query |= Q(title__iexact=value)
            existing_titles = {
                (title or "").casefold()
                for title in model.objects.filter(title_query, **scope).values_list(
                    "title", flat=True
                )
            }

        existing_by_col = {
            "uid": existing_uids,
            "id": existing_ids,
            "title": existing_titles,
        }

        kept: list[tuple[int, dict[str, str]]] = []
        duplicates: list[dict[str, Any]] = []
        seen: dict[tuple[str, str], int] = {}
        # Issue #1178: title bookkeeping independent of the natural key, so a
        # row carrying a unique ``uid``/``id`` cannot smuggle in a title this
        # file already accepted. Kept rows register their title; skipped rows
        # do not, so the "Duplicate of row N" message names the first
        # occurrence that was actually written.
        seen_titles: dict[str, int] = {}
        for row_num, row in rows:
            key = cls._natural_key(row)
            if key is None:
                # No natural key available (should not happen — title is
                # required — but never drop a row on this path).
                kept.append((row_num, row))
                continue
            col, value = key
            norm_key = (col, value.casefold())
            title = (row.get("title") or "").strip()
            # An empty title is never a title match (#1178): dropping a row over
            # an unidentifiable value would lose data the importer cannot name.
            norm_title = title.casefold() if title else ""
            if norm_key in seen:
                duplicates.append(
                    cls._duplicate_item(entity_type, row_num, row, seen[norm_key])
                )
                continue
            if value.casefold() in existing_by_col.get(col, set()):
                duplicates.append(cls._duplicate_item(entity_type, row_num, row, None))
                continue
            if norm_title:
                if norm_title in seen_titles:
                    duplicates.append(
                        cls._duplicate_item(
                            entity_type, row_num, row, seen_titles[norm_title]
                        )
                    )
                    continue
                if norm_title in existing_titles:
                    duplicates.append(cls._duplicate_item(entity_type, row_num, row, None))
                    continue
            seen[norm_key] = row_num
            if norm_title:
                seen_titles[norm_title] = row_num
            kept.append((row_num, row))

        return kept, duplicates

    @classmethod
    def _duplicate_item(
        cls,
        entity_type: str,
        row_number: int,
        row: dict[str, str],
        first_row: int | None,
    ) -> dict[str, Any]:
        """Structured ``DUPLICATE`` outcome for one skipped row."""
        identifier = (
            (row.get("uid") or "").strip()
            or (row.get("id") or "").strip()
            or (row.get("title") or "").strip()
            or None
        )
        if first_row is None:
            message = "A row with this uid/id/title already exists in the workspace; skipped."
        else:
            message = (
                f"Duplicate of row {first_row} in the same file; skipped."
            )
        return {
            "row": row_number,
            "identifier": identifier,
            "kind": entity_type,
            "status": "skipped",
            "cause": {"code": CAUSE_DUPLICATE, "message": message},
        }

    # ---------- Private helpers ----------

    @staticmethod
    def _parse_csv(
        csv_text: str,
    ) -> tuple[list[tuple[int, dict[str, str]]], list[ImportRowError], list[str]]:
        """Parse CSV text into (row_number, dict) tuples.

        Skips leading comment lines (ExportService header) before the CSV
        header. Blanket-stripping every line that starts with '#' would
        destroy Markdown headings inside quoted multi-line fields and break
        RFC 4180 quoting (issue #1374).
        Returns (rows, errors, header_fields).
        """
        errors: list[ImportRowError] = []
        rows: list[tuple[int, dict[str, str]]] = []
        header_fields: list[str] = []

        # Defensive BOM strip: the REST layer decodes with ``utf-8-sig``, but a
        # direct service caller may still hand over a leading U+FEFF. Dropping
        # it here keeps the header names clean (Finding 083).
        if csv_text.startswith("\ufeff"):
            csv_text = csv_text[1:]

        # Skip only the LEADING comment block — the export header written by
        # ExportService (``# terminology_profile: …``). A '#' at the start of a
        # line anywhere else is content (a quoted Markdown heading, or a data
        # record), so it must reach the parser untouched (issue #1374).
        lines = csv_text.splitlines(keepends=True)
        start = 0
        while start < len(lines) and lines[start].lstrip("\ufeff").startswith("#"):
            start += 1
        clean_text = "".join(lines[start:])

        try:
            # ``strict=True`` turns a broken quote (RFC 4180 violation) into a
            # csv.Error instead of silently absorbing the remainder of the line
            # into a field (Finding 080). The error is reported with its cause
            # instead of the misleading "title is missing or empty" (083).
            reader = csv.DictReader(io.StringIO(clean_text), strict=True)
            header_fields = list(reader.fieldnames or [])
            for row in reader:
                line_num = reader.line_num
                # H-228: a short row leaves the uncovered cells as ``None``
                # (csv.DictReader's ``restval``). A CSV cell is text, so an
                # absent cell becomes "" here and every downstream consumer
                # (validation, attribute gate, insert) keeps its
                # ``dict[str, str]`` contract instead of tripping over None.
                rows.append(
                    (
                        line_num,
                        {
                            key: ("" if value is None else value)
                            for key, value in row.items()
                        },
                    )
                )
        except csv.Error as exc:
            errors.append(
                ImportRowError(
                    row_number=0,
                    field="csv",
                    message=f"CSV parse error (RFC 4180 quoting): {exc}",
                )
            )

        return rows, errors, header_fields

    @staticmethod
    def _unknown_columns(header_fields: list[str], entity_type: str) -> list[str]:
        """Return header columns not recognised for *entity_type*'s field spec.

        REQ-L3-IMP-001 follow-up (fix #120): ``_insert_rows`` builds each
        row's content by iterating ``ENTITY_FIELD_SPECS`` (the known columns),
        never the row's own keys — any header that doesn't exactly match a
        spec column (a typo, or an un-mapped localized label such as
        "Beschreibung" instead of "description") is therefore silently
        ignored rather than raising or being reported. This helper makes
        that gap visible so the caller can attach a warning.
        """
        known = {
            col for col, _kind in ENTITY_FIELD_SPECS.get(entity_type, [])
        } | _DERIVED_EXPORT_COLUMNS
        return sorted(
            {
                col
                for col in header_fields
                if col is not None and col not in known
            }
        )

    @staticmethod
    def _validate_row(
        row_number: int,
        row: dict[str, str],
        entity_type: str,
    ) -> list[ImportRowError]:
        """Validate a single row. Returns list of errors (empty = valid)."""
        errors: list[ImportRowError] = []
        # H-228: a short CSV row carries ``None`` cells (csv.DictReader's
        # ``restval``), and a direct caller may hand one over too. Normalise to
        # text first so ``.strip()`` / ``len()`` below never see None.
        row = {key: ("" if value is None else value) for key, value in row.items()}
        required = _REQUIRED_FIELDS.get(entity_type, [])

        for field_name in required:
            value = row.get(field_name, "").strip()
            if not value:
                errors.append(
                    ImportRowError(
                        row_number=row_number,
                        field=field_name,
                        message=f"Required field '{field_name}' is missing or empty.",
                    )
                )

        # Type/vocabulary gate (backend review S1/S2): every cell that cannot be
        # converted to its column's declared type — or is not a documented value
        # of its vocabulary — fails only this row, before anything is written.
        errors.extend(_cell_coercion_errors(row_number, row, entity_type))

        # Length constraints
        title = row.get("title", "")
        if len(title) > 500:
            errors.append(
                ImportRowError(
                    row_number=row_number,
                    field="title",
                    message=f"'title' must not exceed 500 characters (got {len(title)}).",
                )
            )

        return errors

    @staticmethod
    def _validate_attribute_definitions(
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        ctx: AuthContext,
    ) -> list[ImportRowError]:
        """Validate every row against the workspace's resolved AttributeDefinition.

        Reuses the same resolved definition and validation gate as
        ``AttributeDefinitionService.validate_artifact_fields`` -- the
        same central gate ``WorkflowTransitionsMixin._validate_attribute_definition``
        wires into the 9 REST ViewSets and
        ``mcp_server.tools.base.validate_artifact_write`` wires into the MCP
        artifact-write tools (ledger gap #1 / issue #881). Every row is a
        create (``existing=None``): CSV import only ever inserts new rows.

        A raw CSV row is a ``dict[str, str]``; ``validate_values`` only type-
        checks ``number``/``boolean``/``multi-enum`` attributes, and none of
        the bootstrapped core attributes for the supported entity types use
        those kinds today (``EXCLUDED_MODEL_FIELDS`` drops the one real
        ``BooleanField``, ``StakeholderNeed.suspect``) -- ``enum`` and
        ``number`` both accept a plain string. A future core or admin-
        customised attribute of one of those kinds would need the row cell
        coerced to its real type first; not needed while that holds.
        """
        from application.attribute_definition_service import (
            AttributeDefinitionNotFound,
            AttributeDefinitionService,
            AttributeSchemaError,
            FieldValidationError,
        )
        from application.create_form_config_service import CreateFormConfigService
        from attribute_definitions.field_validation import (
            EXTENDED_PAYLOAD_KEY,
            _is_empty,
            validate_values,
        )
        from presets.exceptions import CrossTenantWorkspaceError

        errors: list[ImportRowError] = []
        if not rows:
            return errors

        service = AttributeDefinitionService()
        try:
            # Resolve the definition and form requirements once per import,
            # rather than once per CSV row (M-1883).
            definition = service.resolve(ctx, entity_type, workspace_id)
        except (AttributeDefinitionNotFound, CrossTenantWorkspaceError):
            # No bootstrapped definition for this item type/preset, or a
            # cross-tenant workspace id -- every row would degrade
            # identically, and _insert_rows' own Workspace lookup is the
            # authoritative answer for the latter.
            return errors
        except AttributeSchemaError as exc:
            return [
                ImportRowError(
                    row_number=row_num,
                    field="attribute_definition",
                    message=msg,
                )
                for row_num, _row in rows
                for msg in exc.errors
            ]

        try:
            required = CreateFormConfigService().required_field_keys(
                ctx, entity_type, workspace_id
            )
        except Exception:  # noqa: BLE001 — a config read must not break an import
            logger.warning(
                "attribute_definition_service: required-field validation skipped "
                "for item_type=%s workspace=%s (create-form config read failed)",
                entity_type,
                workspace_id,
                exc_info=True,
            )
            required = []

        extended = {
            attribute["name"]
            for attribute in definition["attributes"]
            if isinstance(attribute, dict) and attribute.get("kind") == "extended"
        }

        for row_num, row in rows:
            changed_fields = dict(row)
            try:
                validate_values(
                    definition["attributes"],
                    changed_fields,
                    None,
                    definition["sections"],
                )
            except FieldValidationError as exc:
                for name, messages in sorted(exc.errors.items()):
                    for msg in messages:
                        # The shared gate phrases a missing required value as a
                        # bare "is required"; wrap it with the field name and
                        # reuse the CSV importer's own wording so the same
                        # condition is not reported twice with different text
                        # (issue #1195). Only the wrap changes -- the gate's
                        # semantics for its other consumers stay untouched.
                        if msg == "is required":
                            message = (
                                f"Required field '{name}' is missing or empty."
                            )
                        else:
                            message = f"Field '{name}': {msg}"
                        errors.append(
                            ImportRowError(
                                row_number=row_num, field=name, message=message
                            )
                        )
                continue
            except AttributeSchemaError as exc:
                errors.extend(
                    ImportRowError(
                        row_number=row_num, field="attribute_definition", message=msg
                    )
                    for msg in exc.errors
                )
                continue

            supplied_extended = changed_fields.get(EXTENDED_PAYLOAD_KEY) or {}
            if not isinstance(supplied_extended, dict):
                supplied_extended = {}
            for name in sorted(required):
                value = (
                    supplied_extended.get(name)
                    if name in extended
                    else changed_fields.get(name)
                )
                if _is_empty(value):
                    errors.append(
                        ImportRowError(
                            row_number=row_num,
                            field=name,
                            message=f"Required field '{name}' is missing or empty.",
                        )
                    )
        return errors

    def _insert_rows(
        self,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        ctx: AuthContext,
        artifact_type_tag: str,
    ) -> int:
        """Insert all rows as Artifact + entity pairs. Must run inside atomic().

        The full design contract (round-trip fidelity, collision-safe identity,
        ``auto_now`` bypass, workflow mirror) lives in
        :data:`_INSERT_ROWS_CONTRACT` at module scope. Work is split across
        :func:`_resolve_import_identity`, :func:`_parse_import_row`,
        :func:`_create_entity_pair` and the shared ReqIF helper
        :func:`~application.reqif_import_service._apply_imported_workflow_state`;
        this method is only the orchestration loop.
        """
        ic = self._prepare_import_context(
            rows, entity_type, workspace_id, artifact_type_tag
        )
        inserted = 0
        for _row_num, row in rows:
            parsed = _parse_import_row(row, ic=ic)
            obj = _create_entity_pair(parsed, ic=ic, ctx=ctx)
            if ic.definition is not None:
                _apply_imported_workflow_state(
                    entity_id=obj.id,
                    item_type=entity_type,
                    workspace_id=workspace_id,
                    tenant=ic.tenant,
                    definition=ic.definition,
                    mapped_state=parsed.mapped_status,
                    source="CSV",
                )
            inserted += 1
        return inserted

    def _prepare_import_context(
        self,
        rows: list[tuple[int, dict[str, str]]],
        entity_type: str,
        workspace_id: UUID,
        artifact_type_tag: str,
    ) -> _ImportContext:
        """Resolve workspace, workflow definition and collision sets once."""
        models = self._model_registry
        # Backend review S3: the tenant-scoped manager already hides another
        # tenant's workspace, so ``DoesNotExist`` covers both "unknown" and
        # "foreign". Surfacing it as ``NotFoundError`` (404) instead of letting
        # it fall through to the batch-rollback handler removes the 422/500 and
        # keeps a foreign workspace indistinguishable from an unknown one.
        try:
            workspace = models.workspace.objects.get(id=workspace_id)
        except models.workspace.DoesNotExist as exc:
            raise NotFoundError(
                f"Workspace {workspace_id} not found."
            ) from exc
        tenant = workspace.tenant
        spec = ENTITY_FIELD_SPECS[entity_type]

        # REQ-143 / #113: status is never a plain content column — resolved
        # once per import call against the workspace's WorkflowEngineDefinition
        # (if any) and seeded into WorkflowItemState, mirroring
        # reqif_import_service._apply_status. Every entity type whose field
        # spec declares "status" goes through this (StakeholderNeed,
        # Requirement, TestCase, Adr, Risk, Issue — ArchitectureElement has no
        # status column at all, only the unrelated "lifecycle_status"
        # soft-delete flag). Adr/Risk/Issue use their own free-text status
        # vocabularies; _map_status is passed *this workspace's own*
        # definition states (never a Requirement definition's), so it
        # validates against the right vocabulary rather than corrupting it.
        has_status_column = any(col == "status" for col, _kind in spec)
        # Datenmodell-Konsolidierung Task 24: lifecycle_status moved onto the
        # backing Artifact (Decision D-3), so it is popped out of content.
        has_lifecycle_status_column = any(
            col == "lifecycle_status" for col, _kind in spec
        )
        definition = (
            models.definition_model.objects.filter(
                workspace_id=str(workspace_id), item_type=entity_type
            ).first()
            if has_status_column
            else None
        )
        valid_states = (
            list((definition.workflow_json or {}).get("states", []))
            if definition is not None
            else None
        )
        entity_model = models.entity_model(entity_type)
        taken_artifact_ids, taken_entity_ids = _resolve_import_identity(
            rows,
            spec,
            artifact_model=models.artifact,
            entity_model=entity_model,
        )
        return _ImportContext(
            entity_type=entity_type,
            spec=spec,
            workspace=workspace,
            tenant=tenant,
            artifact_type_tag=artifact_type_tag,
            definition=definition,
            valid_states=valid_states,
            has_status_column=has_status_column,
            has_lifecycle_status_column=has_lifecycle_status_column,
            entity_model=entity_model,
            lifecycle_status_model=models.lifecycle_status,
            models=models,
            taken_artifact_ids=taken_artifact_ids,
            taken_entity_ids=taken_entity_ids,
        )


__all__ = [
    "CAUSE_VERSION_CONFLICT",
    "CONFLICT_ERROR",
    "CONFLICT_SKIP",
    "CONFLICT_UPDATE",
    "CONFLICT_VERSION_GUARD",
    "NOT_IN_SOURCE_FIELD",
    "NOT_IN_SOURCE_STATUS_FIELD",
    "PERSISTENCE_ERROR_MESSAGE",
    "ImportResult",
    "ImportRowError",
    "ImportService",
]
