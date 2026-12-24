"""
COMP-AS-WS WorkspaceService — Workspace lookup + creation (REQ-L1-017).

Provides a single-entry-point (ADR-01) facade over the ``persistence.Workspace``
ORM for the REST API and MCP server. Read paths (list/get) are tenant-scoped
via ``TenantContext``; the write path (``create_workspace``) provisions a new
Workspace together with its ``WorkspacePresetConfig`` companion so the
preset/terminology profile selection is persisted from the start.

Lifecycle operations (REQ-L1-042):
  ``close_workspace``     — soft-delete (is_active=False, closed_at, closed_by).
  ``reactivate_workspace`` — undo close (is_active=True, clear closed_at/by).
  ``delete_workspace``    — hard-delete with captcha confirmation + full cascade.

Interfaces consumed:
  IF-AS-EXT-OUT-007 persistence.models.Workspace (Django ORM)
  persistence.tenancy.TenantContext         (tenant scoping)
  persistence.transactions.atomic_transaction (ACID write path)
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from django.db import InternalError
from django.db.models import F, QuerySet
from django.utils import timezone

from application.base import NotFoundError, ServiceBase, ValidationError
from application.optimistic_lock import assert_expected_version, lock_for_version_check
from application.permissions import assert_workspace_config_permission
from application.workspace_provisioning import provision_workspace_defaults
from application.workspace_snapshot_service import WorkspaceSnapshotService
from auth_tenancy.context import AuthContext
from auth_tenancy.models import ROLE_ADMIN, UserRole
from link_types.defaults import (
    default_decomposition_link_type,
    default_trace_link_type,
)
from persistence.free_text import find_free_text_violation
from persistence.models import (
    ArchitectureElement,
    Artifact,
    AuditLogEntry,
    Requirement,
    Tenant,
    TestCase,
    TraceLink,
    Workspace,
)
from persistence.transactions import atomic_transaction
from presets.exceptions import CrossTenantWorkspaceError
from presets.models import (
    PRESET_CHOICES,
    TERMINOLOGY_CHOICES,
    WorkspacePresetConfig,
)

# #1241: the workflow item state holds a PROTECT FK to the engine definition, so
# it must be removed before the workspace cascade reaches that definition.
from workflow.models import WorkflowItemState

logger = logging.getLogger(__name__)


#: Substring the ``bl_raise_immutable`` DB trigger raises with (see
#: ``baseline/migrations/0001_initial.py``: ``RAISE EXCEPTION 'Baselines are
#: immutable'``). Matched case-insensitively against the driver message of a
#: failed baseline DELETE so the safety net recognises the trigger and not
#: every other database fault. #1084.
_BASELINE_IMMUTABLE_DB_MARKER = "baselines are immutable"

#: Message a caller receives when the workspace still holds baselines. #1084.
#:
#: #1199: the wording used to end in "remove them first", which was impossible —
#: no route could remove a baseline. It now names the real, audited
#: administrative path (``DELETE /api/v1/baselines/{id}/purge/``, admin-only)
#: so the 409 is actionable instead of a dead end.
_BASELINE_IMMUTABLE_MESSAGE = (
    "Baselines are immutable: each is an append-only audit artifact and is "
    "never removed by the workspace cascade, so the workspace cannot be "
    "hard-deleted while one exists. An administrator can remove each baseline "
    "through the audited admin route DELETE /api/v1/baselines/{id}/purge/, "
    "after which this hard-delete can be retried."
)


class BaselineImmutabilityError(ValidationError):
    """A hard delete was refused because the workspace still holds baselines.

    GitHub #1084. ``delete_workspace`` used to reach
    ``BaselineSnapshot.unscoped.filter(...).delete()`` unconditionally, so a
    workspace with baselines tripped the ``bl_raise_immutable`` DB trigger and
    surfaced as an unmapped ``InternalError`` — an HTTP 500 through the REST
    layer, leaving ``/workspaces/{id}/delete/`` a dead end for exactly those
    workspaces.

    A :class:`ValidationError` subclass on purpose: the situation is a rejected
    precondition, the same shape the duplicate-tracelink path already reports
    (``application.trace_link_service``, #126), and every existing caller that
    already catches ``ValidationError`` keeps working unchanged. The subclass
    exists only so the REST layer can give this one case its own 409 +
    ``details`` code instead of the generic captcha-mismatch branch.
    """


_VALID_PRESETS = {key for key, _ in PRESET_CHOICES}
_VALID_TERMINOLOGY_PROFILES = {key for key, _ in TERMINOLOGY_CHOICES}
# #1266: mirrors persistence.models.Workspace.glossary_reference_mode choices.
_VALID_GLOSSARY_REFERENCE_MODES = {"pinned", "always_head"}
# S7 (spec §7.6): mirrors persistence.models.AiLanguage.
_VALID_AI_LANGUAGES = {"auto", "de", "en"}

# Sentinel distinguishing "field omitted" from an explicit ``None`` in PATCH.
_UNSET: object = object()

# Mirrors persistence.models.Workspace column widths — create_workspace() and
# update_metadata() write to these CharFields directly via .save(), bypassing
# WorkspaceSerializer's max_length validation entirely (#56, #80): an
# oversized string (e.g. 2000 emoji) previously reached the DB unchecked and
# triggered an uncaught StringDataRightTruncation / DataError there (HTTP
# 500). Enforcing the cap here, before the write, turns that into a clean
# ValidationError -> 400.
_NAME_MAX_LENGTH = 255
_LINK_TYPE_MAX_LENGTH = 50
_LANGUAGE_MAX_LENGTH = 8
_THEME_MAX_LENGTH = 32
# #2297: mirror of the 20000 cap the free-text ``description`` fields carry at
# the REST seam (``WorkspaceSerializer.description``). The model column is an
# unbounded ``TextField``, so without this the service would accept payloads
# the serializer rejects.
_DESCRIPTION_MAX_LENGTH = 20000


def _validate_and_cap(value: str, *, max_length: int, field_name: str) -> str:
    """Reject HTML/script-URI free text and enforce a max length (#56, #57, #80).

    Same write-path gap as above: free-text fields set directly on the model
    here are never routed through WorkspaceSerializer's ``SanitizedCharField``,
    so a ``<script>`` payload was previously stored verbatim (stored XSS for
    any non-React consumer, e.g. MCP responses / ReqIF export).

    #820: this used to call ``strip_tags`` and persist the mutilated remainder,
    which contradicted the single free-text policy documented in
    :mod:`persistence.free_text` — the REST serializer, ``Artifact.custom_fields``
    and ``AttributeCatalogService`` all *reject* markup, so the same payload was
    a 400 on one write path and a silent rewrite on another. Rejecting here too
    makes the policy uniform: markup is a ``ValidationError``, everything else
    (including SQL-shaped prose such as ``'; DROP TABLE users; --``) passes
    through byte-identically.
    """
    violation = find_free_text_violation(value)
    if violation is not None:
        raise ValidationError(f"{field_name} {violation}")
    if len(value) > max_length:
        raise ValidationError(
            f"{field_name} must not exceed {max_length} characters"
        )
    return value


def _validate_ai_language(value: object) -> str:
    """Return the validated ``ai_language`` code, or raise ``ValidationError``."""
    code = str(value or "").strip().lower()
    if code not in _VALID_AI_LANGUAGES:
        raise ValidationError("ai_language must be auto, de or en")
    return code


def _assert_workspace_name_free(
    name: str, tenant_id: UUID | str, *, exclude_id: UUID | None = None
) -> None:
    """Raise ``ValidationError`` when *name* is already taken in the tenant.

    Issue #127: ``uq_workspace_tenant_name`` enforces this invariant in the
    database (the only race-free place). This pre-check exists purely to turn
    the resulting ``IntegrityError`` into a 400-mappable ``ValidationError``
    with an actionable message.
    """
    qs = Workspace.objects.filter(tenant_id=tenant_id, name=name)
    if exclude_id is not None:
        qs = qs.exclude(id=exclude_id)
    if qs.exists():
        raise ValidationError(
            f"A workspace named '{name}' already exists in this tenant"
        )


class WorkspaceService(ServiceBase):
    """COMP-AS-WS — Workspace queries + create scoped to the active tenant."""

    # ---------- Read API ----------

    def list_workspaces(self, ctx: AuthContext) -> QuerySet[Workspace]:
        """Return exactly the workspaces *ctx* has read authority over.

        Tenant scoping is enforced by ``TenantContext`` via the default
        ``objects`` manager. Order: most recently modified first.

        REQ-088: Returns a lazy ``QuerySet`` so the paginating ViewSet
        (REQ-034) slices with LIMIT/OFFSET instead of materialising all rows.

        E1.2/E1.3: a workspace-scoped API key only sees the workspaces its
        fence names **and** in which its owner holds an active role. The filter
        lives here (not in the REST view) so the REST list and MCP
        ``workspace.list`` return the same set.

        Issue #2341: beyond the key fence, the list is narrowed to workspaces
        where the caller has read authority:

        * a tenant-admin sees every workspace of the tenant;
        * everyone else sees the workspaces of their non-suspended
          ``UserRole`` assignments (every workspace role carries READ).

        Item-level permissions and ``is_active`` do not participate: a closed
        workspace stays listed when the caller may read it (MCP filters
        ``is_active`` by default), and a workspace reached only through an
        item-level permission grant is not listed (no workspace role). The
        detail read (:meth:`get_workspace`) is deliberately unchanged: it
        stays a tenant-wide metadata read.
        """
        self._set_tenant_context(ctx)
        # #2343: ``_workspace_to_dict`` reads ``ws.preset_config`` per row
        # (reverse OneToOne, presets/models.py) — without the join that is one
        # extra query per workspace on the list page. ``select_related`` keeps
        # the QuerySet lazy (REQ-088), so the ViewSet still paginates in SQL.
        qs = (
            Workspace.objects.select_related("preset_config")
            .all()
            .order_by("-modified_at")
        )
        if getattr(ctx, "api_key_workspace_ids", ()):
            from auth_tenancy.resource_scope import fenced_visible_workspace_ids

            qs = qs.filter(id__in=fenced_visible_workspace_ids(ctx))
        else:
            from auth_tenancy.services import AuthorizationService

            is_tenant_admin = AuthorizationService().is_tenant_admin(
                user_id=ctx.user_id, tenant_id=ctx.tenant_id
            )
            if not is_tenant_admin:
                qs = qs.filter(
                    id__in=UserRole.objects.filter(
                        user_id=ctx.user_id, suspended_at__isnull=True
                    ).values("workspace_id")
                )
        return qs

    def get_workspace(self, workspace_id: UUID, ctx: AuthContext) -> Workspace:
        """Return a single workspace by id, scoped to the active tenant.

        Raises:
            NotFoundError: workspace does not exist or is in another tenant.
        """
        self._set_tenant_context(ctx)
        workspace: Workspace | None = Workspace.objects.filter(
            id=workspace_id
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        return workspace

    # ---------- Write API ----------

    @atomic_transaction
    def create_workspace(
        self,
        ctx: AuthContext,
        name: str,
        preset: str = "standard",
        terminology_profile: str = "se_mode",
        language: str = "de",
        theme: str | None = None,
        decomposition_link_type: str | None = None,
        default_link_type: str | None = None,
        goals_enabled: bool | None = None,
        goals_ai_enabled: bool | None = None,
        glossary_reference_mode: str | None = None,
        ai_language: str | None = None,
        description: str | None = None,
    ) -> Workspace:
        """Create a Workspace + its WorkspacePresetConfig companion.

        ``preset`` and ``terminology_profile`` are validated against the
        canonical choice lists in ``presets.models``. ``language`` is reserved
        for a future per-workspace setting and currently stored only on the
        Workspace.preset JSON blob alongside the tier (the Workspace model
        does not have a dedicated language column yet).

        SYSTEMAUDIT_2026-08-29 (REST finding 2): ``theme``,
        ``decomposition_link_type``, ``default_link_type``, ``goals_enabled``
        and ``goals_ai_enabled`` are settable at creation time. They were
        advertised by ``WorkspaceSerializer`` (and therefore by the published
        OpenAPI schema for ``POST /api/v1/workspaces/``) long before this, but
        the create path dropped them silently: a client that created a
        goals-enabled workspace in one call got ``goals_enabled=False`` back
        with a 201 and no indication that half its payload was discarded. The
        settings are the same ones :meth:`update_metadata` already accepts, so
        create/PATCH now agree on which fields are workspace configuration.
        ``None`` means "not supplied" and leaves the model/blob default in
        place — no existing caller changes behaviour.

        REQ-L2-AS-018 (ACID), REQ-L2-AS-019 (Audit), REQ-L2-AS-021 (Auth),
        REQ-L2-AS-022 (Tenant scoping).

        #2297: ``description`` is the workspace's optional free text. It is a
        plain model column (not part of the ``preset`` blob), so it follows the
        ``name`` conventions instead: trimmed, markup rejected, but *not*
        required — ``Workspace.description`` is ``blank=True, default=""``.
        """
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        name_clean = (name or "").strip()
        if not name_clean:
            raise ValidationError("name is required")
        name_clean = _validate_and_cap(
            name_clean, max_length=_NAME_MAX_LENGTH, field_name="name"
        )

        if preset not in _VALID_PRESETS:
            raise ValidationError(
                f"Invalid preset '{preset}'. Valid: {sorted(_VALID_PRESETS)}"
            )
        if terminology_profile not in _VALID_TERMINOLOGY_PROFILES:
            raise ValidationError(
                f"Invalid terminology_profile '{terminology_profile}'. "
                f"Valid: {sorted(_VALID_TERMINOLOGY_PROFILES)}"
            )

        tenant = Tenant.objects.filter(id=ctx.tenant_id).first()
        if tenant is None:
            raise NotFoundError(f"Tenant {ctx.tenant_id} not found")

        _assert_workspace_name_free(name_clean, ctx.tenant_id)

        preset_blob: dict[str, Any] = {
            "tier": preset,
            "terminology_profile": terminology_profile,
            "language": language,
        }
        # ``theme`` has no column: it lives on the preset blob, exactly as
        # update_metadata() stores it and _workspace_to_dict() reads it back.
        if theme is not None:
            preset_blob["theme"] = _validate_and_cap(
                str(theme), max_length=_THEME_MAX_LENGTH, field_name="theme"
            )

        extra_columns: dict[str, Any] = {}
        # #989: a new workspace takes the deployment default (env-configurable)
        # unless the caller supplies an explicit value. Always written so the
        # env default — not the hardcoded model default — is what a fresh
        # workspace gets.
        extra_columns["decomposition_link_type"] = _validate_and_cap(
            str(
                decomposition_link_type
                if decomposition_link_type is not None
                else default_decomposition_link_type()
            ),
            max_length=_LINK_TYPE_MAX_LENGTH,
            field_name="decomposition_link_type",
        )
        extra_columns["default_link_type"] = _validate_and_cap(
            str(
                default_link_type
                if default_link_type is not None
                else default_trace_link_type()
            ),
            max_length=_LINK_TYPE_MAX_LENGTH,
            field_name="default_link_type",
        )
        if goals_enabled is not None:
            extra_columns["goals_enabled"] = bool(goals_enabled)
        if goals_ai_enabled is not None:
            extra_columns["goals_ai_enabled"] = bool(goals_ai_enabled)
        if glossary_reference_mode is not None:
            mode = str(glossary_reference_mode)
            if mode not in _VALID_GLOSSARY_REFERENCE_MODES:
                raise ValidationError(
                    "glossary_reference_mode must be pinned or always_head"
                )
            extra_columns["glossary_reference_mode"] = mode
        # S7 (spec §7.6): the one language setting for every LLM prompt.
        # ``None`` means "not supplied" and keeps the model default (``auto``).
        if ai_language is not None:
            extra_columns["ai_language"] = _validate_ai_language(ai_language)
        # #2297: optional free text on the model column that already exists
        # (migration 0058_workspace_description). ``None`` means "not supplied"
        # and keeps the model default (``""``); an explicit value is trimmed and
        # validated here, because the column is written directly — the same
        # #56/#80 gap ``name`` covers above. Empty stays legal (``blank=True``).
        if description is not None:
            extra_columns["description"] = _validate_and_cap(
                str(description).strip(),
                max_length=_DESCRIPTION_MAX_LENGTH,
                field_name="description",
            )

        workspace = Workspace.objects.create(
            tenant=tenant,
            name=name_clean,
            preset=preset_blob,
            **extra_columns,
        )

        WorkspacePresetConfig.objects.create(
            tenant=tenant,
            workspace=workspace,
            active_tier=preset,
            terminology_profile=terminology_profile,
        )

        # #232: grant the creator an 'admin' UserRole in the new workspace.
        # Without this, a freshly created workspace has zero UserRole rows,
        # so any workspace-scoped role lookup (e.g. the MCP API-key dispatch
        # path in mcp_server/tool_registry.py, which resolves roles strictly
        # per workspace_id) returns an empty role tuple and every write is
        # rejected with "Role '()' does not permit write operations" — even
        # for the tenant admin who just created the workspace. The REST
        # Bearer-token path happened to mask this because it resolves roles
        # tenant-globally rather than per-workspace, so the gap only surfaced
        # via API keys. ``update_or_create`` (not ``create``) so callers that
        # already assign the creator a role explicitly (some tests, or a
        # future caller) don't hit a duplicate-key error.
        UserRole.objects.update_or_create(
            workspace=workspace,
            user_id=ctx.user_id,
            role=ROLE_ADMIN,
            defaults={
                "tenant": tenant,
                "assigned_by_id": ctx.user_id,
                "suspended_at": None,
            },
        )

        # Seed the workspace's default workflow definitions (Requirement with
        # the tier-dependent preset + the fixed-preset per-entity workflows) and
        # the REQ-181/182 permission default. Shared with the REQ-188 first-start
        # self-init so bootstrap and API-created workspaces are provisioned
        # identically. Tenant context is already active (set above), so the
        # non-scoped variant is used. Idempotent via get_or_create.
        provision_workspace_defaults(
            workspace_id=workspace.id,
            tenant_id=ctx.tenant_id,
            requirement_preset=preset,
        )

        self._audit(
            ctx=ctx,
            operation="create",
            entity_type="Workspace",
            entity_id=workspace.id,
            details={
                "name": name_clean,
                "preset": preset,
                "terminology_profile": terminology_profile,
                "language": language,
            },
        )

        return workspace

    @atomic_transaction
    def clone_workspace(
        self,
        ctx: AuthContext,
        source_id: UUID,
        target_name: str,
    ) -> Workspace:
        """Create a sandbox clone of a workspace (SN-33)."""
        self._set_tenant_context(ctx)
        self._assert_write_permission(ctx)

        source = Workspace.objects.filter(id=source_id, tenant_id=ctx.tenant_id).first()
        if not source:
            raise NotFoundError(f"Workspace {source_id} not found")

        target_name_clean = (target_name or "").strip()
        if not target_name_clean:
            raise ValidationError("target_name is required")
        # Same name contract as create_workspace(): the clone name is written
        # straight to the ORM, so markup must be rejected and the DB column
        # cap enforced here (#56/#57/#80) instead of crashing in the database.
        target_name_clean = _validate_and_cap(
            target_name_clean, max_length=_NAME_MAX_LENGTH, field_name="target_name"
        )

        _assert_workspace_name_free(target_name_clean, ctx.tenant_id)

        source_config = WorkspacePresetConfig.objects.filter(workspace=source).first()
        active_tier = source_config.active_tier if source_config else "standard"
        terminology = source_config.terminology_profile if source_config else "se_mode"

        target = self._create_clone_shell(
            ctx, source, target_name_clean, active_tier, terminology
        )
        self._grant_creator_admin_role(ctx, target)

        # Provision the cloned workspace's default workflows (Requirement with
        # the source tier + fixed-preset per-entity workflows) and the permission
        # default — same shared path as create_workspace, so the clone starts
        # workflow-complete and "on-default". Tenant context is active.
        provision_workspace_defaults(
            workspace_id=target.id,
            tenant_id=ctx.tenant_id,
            requirement_preset=active_tier,
        )

        # P6: the actual data copy is owned by the snapshot import. Exporting
        # the source and importing it into the just-provisioned shell covers
        # all 24 contract entities and every relation carrier (trace links,
        # parent hierarchy, allocation, group membership, comments, test runs)
        # with one generic, id-mapped path — no per-type copy branches here.
        # The shell/target id is passed explicitly so the source workspace is
        # never modified and the import keeps the version-guard semantics.
        snapshot_service = WorkspaceSnapshotService()
        snapshot = snapshot_service.export_snapshot(ctx=ctx, workspace_id=source.id)
        snapshot_service.import_snapshot(
            ctx=ctx,
            snapshot=snapshot,
            target_workspace_id=target.id,
            conflict_mode="version-guard",
            stamp_source_id=True,
        )

        self._audit(
            ctx=ctx,
            operation="clone",
            entity_type="Workspace",
            entity_id=target.id,
            details={"source_id": str(source.id)},
        )

        return target

    @staticmethod
    def _create_clone_shell(
        ctx: AuthContext,
        source: Workspace,
        target_name_clean: str,
        active_tier: str,
        terminology: str,
    ) -> Workspace:
        """Create the target Workspace + its WorkspacePresetConfig companion.

        The tier/terminology fallbacks are resolved by the caller (source
        preset config when present, otherwise the same defaults the reference
        path uses); this stage only writes the two shell rows.
        """
        target = Workspace.objects.create(
            tenant_id=ctx.tenant_id,
            name=target_name_clean,
            preset=source.preset,
            parent_workspace=source,
        )
        WorkspacePresetConfig.objects.create(
            tenant_id=ctx.tenant_id,
            workspace=target,
            active_tier=active_tier,
            terminology_profile=terminology,
        )
        return target

    @staticmethod
    def _grant_creator_admin_role(ctx: AuthContext, workspace: Workspace) -> None:
        """Grant the cloning user the 'admin' UserRole on the new workspace.

        #232: same as create_workspace() — grant the creator 'admin' in
        the cloned workspace so it isn't role-less from the start.
        """
        UserRole.objects.update_or_create(
            workspace=workspace,
            user_id=ctx.user_id,
            role=ROLE_ADMIN,
            defaults={
                "tenant_id": ctx.tenant_id,
                "assigned_by_id": ctx.user_id,
                "suspended_at": None,
            },
        )

    # ---------- Lifecycle API (REQ-L1-042) ----------

    @atomic_transaction
    def close_workspace(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        expected_version: int | None = None,
    ) -> Workspace:
        """Soft-delete a workspace (REQ-L1-042).

        Sets ``is_active=False``, ``closed_at=now``, ``closed_by=ctx.user_id``.
        Data is preserved; the workspace can be reactivated later.

        Requires ``admin`` role (COMP-AT-002).

        Args:
            workspace_id: Workspace to close.
            ctx: Resolved AuthContext.
            expected_version: Client's last-seen ``version`` (``If-Match`` or
                the ``expected_version`` body field). ``None`` keeps the
                unchanged last-writer-wins behaviour; a value is compared inside
                this transaction's row lock (GH-1396 review finding B1), so a
                conditional lifecycle toggle cannot land on a stale revision.

        Raises:
            NotFoundError: workspace does not exist.
            PermissionDeniedError: user lacks admin role.
            OptimisticLockError: ``expected_version`` no longer matches.
        """
        self._set_tenant_context(ctx)
        self._assert_permission(ctx, "admin")

        workspace = lock_for_version_check(
            Workspace.objects.filter(id=workspace_id), expected_version
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        assert_expected_version(workspace, expected_version, entity_type="Workspace")

        workspace.is_active = False
        workspace.closed_at = timezone.now()
        workspace.closed_by_id = ctx.user_id
        # GH-1396 review finding B2: the representation changes, so the ``ETag``
        # (derived from ``version``) must change too — otherwise a client could
        # repeat the same conditional ``is_active`` write with the same tag
        # forever. Same pattern as ``update_metadata``.
        workspace.version = F("version") + 1
        workspace.save(
            update_fields=["is_active", "closed_at", "closed_by", "version"]
        )
        workspace.refresh_from_db(fields=["version"])

        self._audit(
            ctx=ctx,
            operation="workspace.close",
            entity_type="Workspace",
            entity_id=workspace.id,
            details={"name": workspace.name},
        )

        return workspace

    @atomic_transaction
    def reactivate_workspace(
        self,
        workspace_id: UUID,
        ctx: AuthContext,
        *,
        expected_version: int | None = None,
    ) -> Workspace:
        """Undo a workspace close (REQ-L1-042).

        Sets ``is_active=True``, ``closed_at=None``, ``closed_by=None``.

        Requires ``admin`` role (COMP-AT-002).

        Args:
            workspace_id: Workspace to reactivate.
            ctx: Resolved AuthContext.
            expected_version: Client's last-seen ``version`` — see
                :meth:`close_workspace` (GH-1396 review finding B1).

        Raises:
            NotFoundError: workspace does not exist.
            PermissionDeniedError: user lacks admin role.
            OptimisticLockError: ``expected_version`` no longer matches.
        """
        self._set_tenant_context(ctx)
        self._assert_permission(ctx, "admin")

        workspace = lock_for_version_check(
            Workspace.objects.filter(id=workspace_id), expected_version
        ).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        assert_expected_version(workspace, expected_version, entity_type="Workspace")

        workspace.is_active = True
        workspace.closed_at = None
        workspace.closed_by = None
        # GH-1396 review finding B2: bump the tag alongside the representation.
        workspace.version = F("version") + 1
        workspace.save(
            update_fields=["is_active", "closed_at", "closed_by", "version"]
        )
        workspace.refresh_from_db(fields=["version"])

        self._audit(
            ctx=ctx,
            operation="workspace.reactivate",
            entity_type="Workspace",
            entity_id=workspace.id,
            details={"name": workspace.name},
        )

        return workspace

    @atomic_transaction
    def delete_workspace(
        self,
        workspace_id: UUID,
        confirmation_text: str,
        ctx: AuthContext,
    ) -> None:
        """Hard-delete a workspace with captcha confirmation (REQ-L1-042).

        Validates that ``confirmation_text`` matches the workspace name
        (case-sensitive). If valid, performs a full cascade delete in this order:
          0. Baseline rows — refused up front if any exist (#1084)
          1. AuditLogEntry rows for this workspace
          1b. WorkflowItemState rows (PROTECT FK to the engine definition, #1241)
          2. TraceLink rows
          3. TestCase rows
          4. ArchitectureElement rows
          5. Requirement rows
          6. Artifact rows
          7. Workspace itself

        All operations are wrapped in ``transaction.atomic()`` for all-or-nothing
        semantics (REQ-L2-AS-018).

        GitHub #1084: step 2 is now guarded. Baselines are append-only (the
        ``bl_raise_immutable`` DB trigger, REQ-L2-BL-002), so the cascade could
        never remove them — it only ever tripped the trigger and rolled the
        whole delete back as a 500. The workspace is refused up front with
        :class:`BaselineImmutabilityError`, and the delete below additionally
        translates a trigger ``InternalError`` into the same error so a baseline
        inserted concurrently between the check and the delete cannot reopen
        the 500. The trigger itself is untouched and still blocks any direct
        row DELETE.

        Requires ``admin`` role (COMP-AT-002).

        Raises:
            NotFoundError: workspace does not exist.
            PermissionDeniedError: user lacks admin role.
            ValidationError: confirmation text does not match workspace name.
            BaselineImmutabilityError: the workspace still holds baselines
                (a ``ValidationError`` subclass).
        """
        self._set_tenant_context(ctx)
        self._assert_permission(ctx, "admin")

        workspace = Workspace.objects.filter(id=workspace_id).first()
        if workspace is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")

        # Captcha validation: case-sensitive match
        if confirmation_text != workspace.name:
            raise ValidationError(
                f"Confirmation mismatch: expected '{workspace.name}', "
                f"got '{confirmation_text}'"
            )

        # Cascade delete in specified order
        # Use unscoped manager to bypass tenant filtering for delete operations
        workspace_pk = workspace.pk

        # 2. Baselines block the hard delete entirely (#1084). Checked BEFORE
        # any row is touched so the refusal is a clean precondition failure
        # rather than a trigger abort that rolls half the cascade back.
        if self._workspace_has_baselines(workspace_pk):
            raise BaselineImmutabilityError(_BASELINE_IMMUTABLE_MESSAGE)

        try:
            artifact_count = self._cascade_delete_workspace_rows(workspace_pk)
        except InternalError as exc:
            # Safety net for the pre-flight's TOCTOU window: a baseline created
            # between the check and step 7 makes the Artifact collector fire
            # ``bl_raise_immutable`` through the CASCADE on
            # BaselineSnapshot.artifact. The check above cannot close that
            # window on its own, so the same trigger failure is reported as the
            # same domain error instead of escaping as a 500. ``@atomic_transaction``
            # rolls the partial cascade back, so nothing is half-deleted.
            if _BASELINE_IMMUTABLE_DB_MARKER in str(exc).lower():
                logger.info(
                    "Workspace %s: baseline immutability trigger fired after the "
                    "pre-flight check (concurrent baseline insert)",
                    workspace_pk,
                )
                raise BaselineImmutabilityError(_BASELINE_IMMUTABLE_MESSAGE) from exc
            raise

        self._audit(
            ctx=ctx,
            operation="workspace.delete",
            entity_type="Workspace",
            entity_id=workspace_pk,
            details={"name": workspace.name, "artifact_count": artifact_count},
        )

    @staticmethod
    def _workspace_has_baselines(workspace_pk: UUID) -> bool:
        """Whether *workspace_pk* still holds at least one baseline (#1084).

        Read through the unscoped manager for the same reason the cascade below
        does: the delete must see every row, tenant scoping is already enforced
        by the caller-resolved workspace row.
        """
        from baseline.models import BaselineSnapshot

        return BaselineSnapshot.unscoped.filter(workspace_id=workspace_pk).exists()

    def _cascade_delete_workspace_rows(self, workspace_pk: UUID) -> int:
        """Delete every dependent row of *workspace_pk* in the specified order.

        Split out of :meth:`delete_workspace` only so the caller's
        ``except InternalError`` wraps the whole cascade: the immutability
        trigger can fire on step 7 through the ORM collector, not only on an
        explicit baseline DELETE.

        Returns:
            The number of artifacts the cascade removed (for the audit entry).
        """
        # 1. AuditLogEntry rows for this workspace
        AuditLogEntry.unscoped.filter(
            object_type="Workspace", object_id=workspace_pk
        ).delete()

        # 1b. Workflow item states (and, by CASCADE, their history). #1241: the
        # workspace cascade below reaches ``we_engine_definition`` through the
        # ``Workspace`` FK (on_delete=CASCADE), but ``WorkflowItemState.definition``
        # is ``on_delete=PROTECT`` — so as long as any item state still points at
        # a definition, deleting the workspace raised ProtectedError *before*
        # Django could cascade the state itself. Django's PROTECT fires whenever
        # a referencing row exists, even if that row is part of the same delete
        # collection, so the referencing states have to go first. An empty
        # workspace has no item state and was already deleting cleanly, which is
        # why this only ever reproduced with content.
        WorkflowItemState.unscoped.filter(workspace_id=workspace_pk).delete()

        # 2-7. Delete through artifacts (TraceLink, TestCase,
        # ArchitectureElement, Requirement, Artifact)
        artifact_ids = list(
            Artifact.unscoped.filter(workspace_id=workspace_pk).values_list("id", flat=True)
        )

        if artifact_ids:
            # 2. TraceLink rows (source or target)
            TraceLink.unscoped.filter(
                source_id__in=artifact_ids
            ).delete()
            TraceLink.unscoped.filter(
                target_id__in=artifact_ids
            ).delete()
            # 3. TestCase rows
            TestCase.unscoped.filter(artifact_id__in=artifact_ids).delete()
            # 4. ArchitectureElement rows
            ArchitectureElement.unscoped.filter(artifact_id__in=artifact_ids).delete()
            # 5. Requirement rows
            Requirement.unscoped.filter(artifact_id__in=artifact_ids).delete()
            # 6. Artifact rows
            Artifact.unscoped.filter(workspace_id=workspace_pk).delete()

        # C5/#1403: the new workspace FKs cascade as well, but deleting the
        # ICDs/Diagrams explicitly keeps the cascade deterministic and avoids a
        # window where such a row has already lost its backing Artifact
        # (SET_NULL). The outbox has no SET_NULL shadow: its workspace FK
        # cascades directly, so it needs no explicit delete here.
        from auth_tenancy.models import UserWorkspacePreference
        from diagram.models import Diagram
        from icd.models import Icd

        Icd.unscoped.filter(workspace_id=workspace_pk).delete()
        Diagram.unscoped.filter(workspace_id=workspace_pk).delete()

        # Per-user workspace preferences (REQ-L1-027) hold an FK to the
        # workspace. Removed explicitly for the same reason as the ICD/Diagram
        # rows above: the cascade stays deterministic and the hard delete never
        # depends on the ORM collector (or on the row being visible through
        # RLS) to clear the reference before step 7.
        UserWorkspacePreference.unscoped.filter(workspace_id=workspace_pk).delete()

        # Also delete WorkspacePresetConfig companion
        WorkspacePresetConfig.unscoped.filter(workspace_id=workspace_pk).delete()

        # 7. Workspace itself
        Workspace.unscoped.filter(pk=workspace_pk).delete()

        return len(artifact_ids)

    # ---------- Metadata + preset orchestration (REQ-066, REQ-L2-RF-012) ----------

    @atomic_transaction
    def update_metadata(
        self,
        ctx: AuthContext,
        workspace_id: UUID,
        *,
        name: object = _UNSET,
        language: object = _UNSET,
        theme: object = _UNSET,
        decomposition_link_type: object = _UNSET,
        default_link_type: object = _UNSET,
        terminology_profile: object = _UNSET,
        goals_enabled: object = _UNSET,
        goals_ai_enabled: object = _UNSET,
        glossary_reference_mode: object = _UNSET,
        ai_language: object = _UNSET,
        description: object = _UNSET,
        expected_version: int | None = None,
    ) -> Workspace:
        """Update workspace metadata + optional terminology-profile switch (REQ-066).

        Only fields passed explicitly (i.e. not ``_UNSET``) are touched, mirroring
        the PATCH semantics of the former view. ``language`` and
        ``terminology_profile`` are stored on the ``preset`` JSON blob; switching
        the terminology profile also runs the ``presets`` orchestration.

        #1244: ``expected_version`` carries the client's last-seen ``version``
        (from ``If-Match`` or the ``expected_version`` body field). When it is
        stale the update is refused with :class:`OptimisticLockError`; the row
        is locked for the compare so the check is authoritative for the rest of
        the transaction.

        Raises:
            NotFoundError: workspace does not exist in the active tenant.
            ValidationError: empty name or invalid terminology_profile.
            PermissionDeniedError: the caller lacks ``workspace_config``
                (workspace admin) authority, or the ``admin`` role.
            OptimisticLockError: ``expected_version`` no longer matches.
        """
        self._set_tenant_context(ctx)
        # #2601: workspace metadata IS workspace configuration. Without this
        # gate any caller holding a plain WRITE role (editor/approver) could
        # change it, and on this route the roles are resolved tenant-wide, so
        # even a caller with no role in the target workspace passed. The same
        # central helper the workspace-level preference/tree/create-form
        # defaults use keeps the governance surfaces from drifting apart.
        assert_workspace_config_permission(
            ctx, what="workspace configuration change"
        )
        ws = lock_for_version_check(
            Workspace.objects.filter(id=workspace_id), expected_version
        ).first()
        if ws is None:
            raise NotFoundError(f"Workspace {workspace_id} not found")
        assert_expected_version(ws, expected_version, entity_type="Workspace")

        update_fields: list[str] = []
        preset_blob = dict(ws.preset or {})

        if name is not _UNSET:
            new_name = str(name or "").strip()
            if not new_name:
                raise ValidationError("name must not be empty")
            new_name = _validate_and_cap(
                new_name, max_length=_NAME_MAX_LENGTH, field_name="name"
            )
            if new_name != ws.name:
                _assert_workspace_name_free(
                    new_name, ctx.tenant_id, exclude_id=ws.id
                )
            ws.name = new_name
            update_fields.append("name")

        if language is not _UNSET:
            clean_language = _validate_and_cap(
                str(language), max_length=_LANGUAGE_MAX_LENGTH, field_name="language"
            )
            preset_blob["language"] = clean_language
            ws.preset = preset_blob
            if "preset" not in update_fields:
                update_fields.append("preset")

        if theme is not _UNSET:
            clean_theme = _validate_and_cap(
                str(theme), max_length=_THEME_MAX_LENGTH, field_name="theme"
            )
            preset_blob["theme"] = clean_theme
            ws.preset = preset_blob
            if "preset" not in update_fields:
                update_fields.append("preset")

        if decomposition_link_type is not _UNSET:
            ws.decomposition_link_type = _validate_and_cap(
                str(decomposition_link_type),
                max_length=_LINK_TYPE_MAX_LENGTH,
                field_name="decomposition_link_type",
            )
            if "decomposition_link_type" not in update_fields:
                update_fields.append("decomposition_link_type")

        if default_link_type is not _UNSET:
            ws.default_link_type = _validate_and_cap(
                str(default_link_type),
                max_length=_LINK_TYPE_MAX_LENGTH,
                field_name="default_link_type",
            )
            if "default_link_type" not in update_fields:
                update_fields.append("default_link_type")

        if terminology_profile is not _UNSET:
            target_profile = str(terminology_profile)
            if target_profile not in ("dev_mode", "se_mode"):
                raise ValidationError(
                    "terminology_profile must be dev_mode or se_mode"
                )
            from presets.services import switch_terminology_profile
            switch_terminology_profile(
                workspace_id=str(workspace_id), target_profile=target_profile
            )
            preset_blob["terminology_profile"] = target_profile
            ws.preset = preset_blob
            if "preset" not in update_fields:
                update_fields.append("preset")

        if goals_enabled is not _UNSET:
            ws.goals_enabled = bool(goals_enabled)
            update_fields.append("goals_enabled")

        if goals_ai_enabled is not _UNSET:
            ws.goals_ai_enabled = bool(goals_ai_enabled)
            update_fields.append("goals_ai_enabled")

        if glossary_reference_mode is not _UNSET:
            mode = str(glossary_reference_mode)
            if mode not in _VALID_GLOSSARY_REFERENCE_MODES:
                raise ValidationError(
                    "glossary_reference_mode must be pinned or always_head"
                )
            ws.glossary_reference_mode = mode
            update_fields.append("glossary_reference_mode")

        if ai_language is not _UNSET:
            # S7 (spec §7.6): one language setting for every LLM prompt.
            ws.ai_language = _validate_ai_language(ai_language)
            update_fields.append("ai_language")

        if description is not _UNSET:
            # #2297: plain model column, so the ``name`` conventions apply —
            # trimmed and markup-rejected, but blank is legal (the column is
            # ``blank=True, default=""``, so an empty string is a real clear).
            ws.description = _validate_and_cap(
                str(description or "").strip(),
                max_length=_DESCRIPTION_MAX_LENGTH,
                field_name="description",
            )
            update_fields.append("description")

        if update_fields:
            # #1244: bump the optimistic-concurrency counter on a real write so
            # the ``ETag``/``version`` a client just read actually changes —
            # otherwise a second PATCH carrying the same (now stale) ``If-Match``
            # would still be accepted, which is no guarantee at all.
            ws.version = F("version") + 1
            update_fields.append("version")
            ws.save(update_fields=update_fields)
            ws.refresh_from_db(fields=["version"])
        return ws

    @atomic_transaction
    def switch_preset_tier(
        self, ctx: AuthContext, workspace_id: UUID, target_tier: str
    ) -> Workspace:
        """Switch the active preset tier and mirror it onto the preset blob (REQ-066).

        Requires the ``admin`` role: the tier decides approval rigor, baseline
        scopes and workflow configurability for the whole workspace.

        Raises:
            ValidationError: target_tier is not minimal/standard/extended.
            PermissionDeniedError: caller lacks the admin role.
            NotFoundError: workspace does not exist in the active tenant.
            CrossTenantWorkspaceError: the workspace exists in another tenant.
        """
        if not target_tier or target_tier not in ("minimal", "standard", "extended"):
            raise ValidationError("preset must be minimal, standard or extended")

        # Scoping + authorization BEFORE the first write: the preset gate
        # resolves workspaces through unscoped managers, so calling it first
        # used to mutate a workspace the caller neither owns nor may configure.
        self._set_tenant_context(ctx)
        self._assert_permission(ctx, "admin")

        ws = Workspace.objects.filter(id=workspace_id).first()
        if ws is None:
            # A row that exists only in another tenant stays a
            # PERMISSION_DENIED (403), the answer the gate produced before and
            # that REST/MCP map explicitly; a truly unknown id stays a 404.
            if Workspace.unscoped.filter(id=workspace_id).exists():
                raise CrossTenantWorkspaceError(
                    "Workspace does not belong to the active tenant."
                )
            raise NotFoundError(f"Workspace {workspace_id} not found")

        from presets.services import switch_preset
        switch_preset(workspace_id=str(workspace_id), target_preset=str(target_tier))

        preset_blob = dict(ws.preset or {})
        preset_blob["tier"] = target_tier
        preset_blob["name"] = target_tier
        ws.preset = preset_blob
        ws.save(update_fields=["preset"])
        return ws


__all__ = ["WorkspaceService"]
