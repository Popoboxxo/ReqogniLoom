"""Declarative tool-policy tables for the MCP tool registry.

This module is the single source of truth for the tool-group policy
metadata (``_GroupSpec`` / ``GROUP_SPECS``), the collections derived from
it, the tool-to-feature map used for preset visibility and the catalogue
filtering presets. It is intentionally dependency-free (stdlib/typing
only) so ``mcp_server.tool_registry`` can import it without cycles.
"""
from __future__ import annotations

from typing import NamedTuple


#: Named phase presets -> the tool-group prefixes they include. A prefix is the
#: part before the first "." in a tool name (ADR-L3-MC002-03).
_TOOLSETS: dict[str, tuple[str, ...]] = {
    "core": (
        "requirement", "needs", "architecture", "test",
        "traceability", "artifact", "context", "comment",
    ),
    "authoring": (
        "requirement", "needs", "architecture", "adr", "risk", "issue",
        "glossary", "change_request", "icd", "diagram", "comment", "goal",
        "main_goal",
    ),
    "verification": (
        "requirement", "test", "traceability", "artifact", "context",
        "baseline", "review",
    ),
    "auditing": (
        "audit", "events", "baseline", "traceability", "context", "workspace",
        "admin", "permissions", "user", "attribute_definition",
        "attribute_catalog", "attribute_migration", "link_type",
    ),
    "admin": (
        "workspace", "admin", "permissions", "user", "audit", "events",
        "attribute_definition", "attribute_catalog", "attribute_migration",
        "link_type",
    ),
    "ai": (
        "ai_derivation", "memory", "prompt_template", "prompt_variable",
        "interview", "requirement", "needs", "architecture",
        "requirement_bundle", "goal", "main_goal",
    ),
}

TOOLSET_NAMES: tuple[str, ...] = tuple(_TOOLSETS)


# ---------------------------------------------------------------------------
# Tool policy metadata — single source of truth (R2C-009 / ANPASSEN).
#
# A tool group's security classification used to be declared in eight separate
# module-level collections spread over ~700 lines, while its schemas lived in
# the group class and its construction in a 227-line ``_ensure_groups``. Adding
# one group therefore required >=5 coordinated edits and a reviewer could not
# read a tool's effective tier from a single place.
#
# Each group is now declared exactly once as a :class:`_GroupSpec`: its prefix,
# the factory key that builds it, and all policy metadata for its tools. The
# eight historical collections below are *derived* from those specs at import
# time and kept as module-level aliases so the ~17 tests and the manifest
# drift gate that import them keep working unchanged. Values are algebraically
# identical to the pre-consolidation literals (pinned by
# ``mcp_server/tests/test_tool_registry_policy_consolidation.py``).
#
# Security invariants preserved verbatim:
#   * FAIL-CLOSED default — ``_is_write_tool()`` treats every unknown tool name
#     as WRITE (RBAC-gated). It consults the derived ``_READ_ONLY_TOOL_NAMES``
#     and ``_READ_ONLY_TOOL_SUFFIXES`` only as explicit read exemptions;
#     ``_WRITE_TOOL_PREFIXES`` stays a documented catalogue / test oracle.
#   * ``_GOVERNANCE_*`` narrow the AUTHOR->ADMIN capability tier,
#     ``_INSTANCE_LEVEL_TOOLS`` skip workspace-scoped role narrowing,
#     ``_ALWAYS_VISIBLE_TOOLS`` survive the ApiKey.tool_groups filter, and
#     ``_TENANT_ADMIN_ELEVATED_USER_TOOLS`` bypass the coarse write-RBAC gate
#     only for handlers that re-check tenant-admin themselves.
# ---------------------------------------------------------------------------


class _GroupSpec(NamedTuple):
    """One tool group's construction recipe plus its security policy.

    Attributes:
        prefix: Published tool-name namespace (part before the first ``.``).
        group_key: Key into the factory map in :meth:`ToolRegistry._ensure_groups`;
            groups sharing a key share one instance (REQ-129).
        write_tools: Fully-qualified write-tool names. Concatenated, in spec
            order, into the historical ``_WRITE_TOOL_PREFIXES`` catalogue.
        read_only: Explicit read-exempt tool names (the fail-closed gate's
            allowlist; suffixes handle the rest).
        governance_namespace: Whether this whole namespace is ADMIN-tier.
        governance_tools: Individual ADMIN-tier tools in a mixed namespace.
        editor_role_tools: Tools whose API-key scope is the ADMIN tier (because
            their namespace is governance) but whose ROLE gate is the ordinary
            WRITE operation, i.e. Editor or above. The two gates answer
            different questions; only list a tool here when its published
            contract says the role gate is Editor+.
        instance_level: Tools whose authority is instance/tenant-wide, not
            workspace-scoped.
        always_visible: Tools surviving the ApiKey.tool_groups filter.
        tenant_admin_elevated: user.* tools with a tenant-admin-aware handler.
    """

    prefix: str
    group_key: str
    write_tools: tuple[str, ...] = ()
    read_only: frozenset[str] = frozenset()
    governance_namespace: bool = False
    governance_tools: frozenset[str] = frozenset()
    editor_role_tools: frozenset[str] = frozenset()
    instance_level: frozenset[str] = frozenset()
    always_visible: frozenset[str] = frozenset()
    tenant_admin_elevated: frozenset[str] = frozenset()


#: Declarative registry of every default tool group and its policy (R2C-009).
#: Order follows the historical ``_ensure_groups`` registration; a shared
#: ``group_key`` (cross_cutting, audit) is what makes several prefixes reuse a
#: single group instance. TOOL MAP: policy fields are the single source for the
#: derived aliases below.
GROUP_SPECS: tuple[_GroupSpec, ...] = (
    _GroupSpec(
        prefix="requirement", group_key="requirement",
        write_tools=(
            "requirement.create",
            "requirement.decompose",
            # #2334: the REST DELETE twin of requirement.outdate.
            "requirement.delete",
            "requirement.derive",
            "requirement.outdate",
            "requirement.reactivate",
            # #2233: the ADR-028 release cascade (single-requirement case).
            "requirement.release",
            "requirement.update",
            "requirement.validate",
            # #2214 wave 3: the accept half of the decomposition preview.
            "requirement.accept_decomposition",
        ),
        read_only=frozenset({
            "requirement.acceptance_criteria.get",
            "requirement.check_consistency",
            "requirement.get",
            "requirement.query",
        }),
    ),
    _GroupSpec(
        prefix="needs", group_key="needs",
        write_tools=(
            "needs.create",
            "needs.delete",
            "needs.outdate",
            "needs.reactivate",
            "needs.update",
            # #2214 wave 3: the accept half of the derivation preview.
            "needs.accept_derived_requirements",
        ),
        read_only=frozenset({
            "needs.get_traces",
            "needs.query",
            "needs.read",
        }),
    ),
    _GroupSpec(
        prefix="architecture", group_key="architecture",
        write_tools=(
            "architecture.create",
            "architecture.decompose_commit",
            # #2334: the REST DELETE twin of architecture.outdate.
            "architecture.delete",
            "architecture.link",
            "architecture.outdate",
            "architecture.reactivate",
            # #2233: the ADR-028 release cascade over an element subtree.
            "architecture.release",
            "architecture.update",
        ),
        read_only=frozenset({
            "architecture.get",
            "architecture.query",
        }),
    ),
    _GroupSpec(
        prefix="test", group_key="test",
        write_tools=(
            "test.create",
            "test.derive_from_requirement",
            # #2334: the REST DELETE twin of test.outdate.
            "test.delete",
            "test.link",
            "test.mark_reviewed",
            "test.outdate",
            "test.reactivate",
            "test.run_complete",
            "test.run_create",
            "test.run_report_results",
            # #2233: PATCH /api/v1/test-runs/{id}/ (metadata only).
            "test.run_update",
            "test.update",
        ),
        read_only=frozenset({
            "test.get",
            "test.query",
            "test.run_get",
            "test.run_list",
        }),
    ),
    _GroupSpec(
        prefix="traceability", group_key="cross_cutting",
        write_tools=(
            # #2233: the bulk allocation and the single link delete.
            "traceability.bulk_create_link",
            "traceability.create_link",
            "traceability.delete_link",
        ),
        read_only=frozenset({
            "traceability.coverage",
            "traceability.query",
            "traceability.query_links",
            "traceability.suggest_links_status",
            "traceability.vcrm",
        }),
    ),
    _GroupSpec(
        prefix="artifact", group_key="cross_cutting",
        write_tools=(
            "artifact.bulk_transition",
            "artifact.bulk_update",
            # #2233: the generic single-artifact CRUD the REST /artifacts/
            # collection exposes (create/update/delete).
            "artifact.create",
            "artifact.delete",
            "artifact.move",
            # Issue #2233: the generic single-artifact workflow transition.
            "artifact.transition",
            "artifact.update",
        ),
        read_only=frozenset({
            "artifact.get_tree",
            "artifact.search",
            "artifact.find_similar",
            "artifact.summary",
            # Issue #2233: generic lifecycle reads — one tool per REST surface
            # the per-entity routes already expose.
            "artifact.transitions",
            "artifact.history",
            "artifact.versions",
            "artifact.diff",
        }),
    ),
    _GroupSpec(
        prefix="context", group_key="cross_cutting",
        read_only=frozenset({
            "context.change_impact",
            "context.related",
            "context.test_coverage",
        }),
    ),
    # Issue #1980: group.* and allocation.* live in CrossCuttingToolGroup and
    # the manifest, but ToolGroupRouter.route matches ``f"{prefix}."`` — without
    # their own prefix entries they dispatch as UNKNOWN_TOOL even though the
    # handler map has them. Both prefixes share the cross_cutting group instance
    # (and its security policy) via group_key; no new tool is introduced.
    _GroupSpec(
        prefix="group", group_key="cross_cutting",
        write_tools=(
            "group.add_member",
            "group.create",
            "group.move_member",
            "group.remove_member",
        ),
        read_only=frozenset({
            "group.list",
            "group.members",
        }),
    ),
    _GroupSpec(
        prefix="allocation", group_key="cross_cutting",
        read_only=frozenset({
            "allocation.query",
        }),
    ),
    _GroupSpec(
        prefix="workspace", group_key="workspace",
        write_tools=(
            # Issue #2233 follow-up: the create/clone twins of the workspace
            # lifecycle. Both are Editor+ at the service layer (the same
            # ``_assert_write_permission`` REST uses) and ADMIN-tier at the
            # dispatcher because ``workspace`` is a governance namespace.
            "workspace.clone",
            "workspace.close",
            "workspace.create",
            "workspace.delete",
            "workspace.reactivate",
            # #2214 wave 3: the six configuration writes REST published with
            # no agent-reachable twin (metadata, preset, tier ladder, review
            # policy, context-graph settings and its rebuild trigger).
            "workspace.update",
            "workspace.set_preset",
            "workspace.set_tiers",
            "workspace.set_review_policy",
            "workspace.context_graph_settings",
            "workspace.rebuild_context_graph",
        ),
        read_only=frozenset({
            "workspace.get_context",
            "workspace.get_preferences",
            "workspace.list",
            "workspace.llm_system_prompt",
            "workspace.resolve_references",
        }),
        # The two lifecycle twins of ``POST /api/v1/workspaces/`` and
        # ``POST /api/v1/workspaces/{pk}/clone/``: the API key needs the ADMIN
        # tier (governance namespace), but the ROLE gate is the service's own
        # ``_assert_write_permission``, i.e. Editor or above -- exactly what
        # the tool descriptions publish ("editor-or-above ... and an
        # ADMIN-tier API key"). The remaining workspace writes are admin-only
        # by role as well.
        editor_role_tools=frozenset({
            "workspace.clone",
            "workspace.create",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="permissions", group_key="permissions",
        write_tools=(
            "permissions.revoke",
            "permissions.set_rule",
        ),
        read_only=frozenset({
            "permissions.check",
            "permissions.list",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="admin", group_key="admin",
        write_tools=(
            "admin.backup_create",
            "admin.restore",
        ),
        read_only=frozenset({
            "admin.backup_list",
        }),
        instance_level=frozenset({
            "admin.backup_create",
            "admin.backup_list",
            "admin.restore",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="audit", group_key="audit",
        write_tools=(
            # #2233 follow-up: the Adopt path (REST POST .../audit/remediate/).
            # Editor+ at the service layer, deliberately NOT governance-tier —
            # REST documents Editor+ for that endpoint.
            "audit.remediate",
            "audit.waive_finding",
        ),
        read_only=frozenset({
            "audit.ai_review",
            "audit.query",
            # #2214: the fail-closed default classified this as WRITE, so a
            # read-tier API key could not call it and the write-RBAC gate ran
            # on a pure read. docs/api/MCP-SURFACE.md section 7 has always
            # documented it as a read-only SE-Auditor run any workspace member
            # may call; AuditService.run_audit persists nothing (it enumerates
            # findings, loads suppressions for decision-time matching and
            # returns a report), so the list was simply incomplete.
            "audit.se_audit",
            "audit.waivers",
        }),
        governance_tools=frozenset({
            "audit.waive_finding",
        }),
    ),
    _GroupSpec(
        prefix="events", group_key="audit",
        write_tools=("events.dlq_replay",),
        read_only=frozenset({
            "events.dlq_list",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="user", group_key="user",
        write_tools=(
            "user.activate",
            "user.assign_role",
            "user.assign_tenant_admin",
            "user.create",
            "user.deactivate",
            "user.reactivate_role",
            "user.revoke_tenant_admin",
            "user.suspend_role",
        ),
        read_only=frozenset({
            "user.list",
        }),
        tenant_admin_elevated=frozenset({
            "user.activate",
            "user.assign_role",
            "user.assign_tenant_admin",
            "user.create",
            "user.deactivate",
            "user.reactivate_role",
            "user.revoke_tenant_admin",
            "user.suspend_role",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="adr", group_key="adr",
        write_tools=(
            "adr.create",
            "adr.outdate",
            "adr.reactivate",
            # #2233: REQ-L3-ADR-005 — supersede with a successor link. The
            # generic transition route cannot carry ``superseded_by_id``.
            "adr.supersede",
            "adr.update",
        ),
    ),
    _GroupSpec(
        # Issue #2329: the test strategy artifact (ISTQB CTAL-TM). CRUD only --
        # workflow transitions go through the generic artifact.transition tool.
        prefix="test_plan", group_key="test_plan",
        write_tools=(
            "test_plan.create",
            "test_plan.outdate",
            "test_plan.reactivate",
            "test_plan.update",
        ),
    ),
    _GroupSpec(
        prefix="risk", group_key="risk",
        write_tools=(
            "risk.create",
            "risk.outdate",
            "risk.reactivate",
            "risk.reset_override",
            "risk.update",
        ),
    ),
    _GroupSpec(
        prefix="issue", group_key="issue",
        write_tools=(
            "issue.create",
            "issue.outdate",
            "issue.reactivate",
            "issue.update",
        ),
    ),
    _GroupSpec(
        prefix="glossary", group_key="glossary",
        write_tools=(
            "glossary.create",
            "glossary.outdate",
            "glossary.reactivate",
            "glossary.reference_insert",
            "glossary.update",
        ),
        # #2214: the two reference-maintenance reads. ``resolve`` and
        # ``upgrade_to_head`` only SELECT (see
        # ``mcp_server/tools/glossary_reference.py`` for the evidence), so a
        # READ_ONLY key may call them; ``reference_insert`` writes a TraceLink
        # and stays in ``write_tools`` above.
        read_only=frozenset({
            "glossary.reference_resolve",
            "glossary.reference_upgrade_to_head",
        }),
    ),
    _GroupSpec(
        prefix="change_request", group_key="change_request",
        write_tools=(
            "change_request.adopt_finding",
            "change_request.analyze_impact",
            "change_request.create",
            "change_request.outdate",
            "change_request.reactivate",
            "change_request.submit_for_review",
            "change_request.update",
        ),
        # Spec 2026-11-28 §4.6 / plan S2.5: the three P1-3 impact reads.
        # They must be declared here, otherwise the fail-closed
        # ``_is_write_tool`` default would class them as writes (a viewer could
        # not read them) and ``tools/list`` would advertise them as such.
        # ``analyze_impact`` is deliberately NOT here: it is a write (plan
        # S4.9) and stays in the fail-closed default with the other writes.
        read_only=frozenset({
            "change_request.impact_context",
            "change_request.impact_findings",
            "change_request.impact_run",
        }),
    ),
    _GroupSpec(
        prefix="prompt_template", group_key="prompt_template",
        write_tools=(
            "prompt_template.create",
            "prompt_template.delete",
            # #2233: factory reset and the scoped slot clear (DELETE
            # /prompt-templates/slots/{name}/). ``delete`` is the canonical
            # name; ``slot_delete`` publishes the route-accurate spelling.
            "prompt_template.reset",
            "prompt_template.slot_delete",
            "prompt_template.update",
        ),
        read_only=frozenset({
            "prompt_template.get",
            "prompt_template.list",
            # Issue #2264: the three validation stages are read-only; the review
            # stage's only side effect is the provider's own (advisory) call.
            "prompt_template.render_preview",
            "prompt_template.review",
            "prompt_template.validate",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="prompt_variable", group_key="prompt_variable",
        write_tools=(
            "prompt_variable.clear",
            "prompt_variable.set",
        ),
        read_only=frozenset({
            "prompt_variable.get",
            "prompt_variable.list",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="ai_derivation", group_key="ai_derivation",
        write_tools=(
            "ai_derivation.decompose_requirement_next_level",
            "ai_derivation.derive_adr_from_decision",
            "ai_derivation.derive_glossary_from_workspace",
            "ai_derivation.derive_requirements_from_need",
            "ai_derivation.derive_risks_from_architecture",
            "ai_derivation.suggest_architecture_for_requirement",
        ),
    ),
    _GroupSpec(
        prefix="diagram", group_key="diagram",
        write_tools=(
            # #2233: the canvas auto-save sub-resource (POST + PUT).
            "diagram.canvas_strokes",
            "diagram.create",
            # #2334: the REST DELETE twin of diagram.outdate.
            "diagram.delete",
            "diagram.outdate",
            "diagram.reactivate",
            "diagram.update",
        ),
        read_only=frozenset({
            "diagram.get",
            "diagram.query",
        }),
    ),
    _GroupSpec(
        prefix="document", group_key="document",
        write_tools=(
            "document.adopt",
            # #2233 security fix: the projection confirm was reachable through
            # the READ-classified document.projection_status because that
            # handler called the service when a ``confirm`` argument was
            # present. It now has its own write tool.
            "document.confirm_projection",
            "document.create",
            # #2334: the REST DELETE twin of document.outdate.
            "document.delete",
            "document.outdate",
            "document.reactivate",
            "document.transition",
            "document.update",
        ),
        read_only=frozenset({
            "document.diff",
            "document.project",
            "document.projection_status",
            "document.versions",
        }),
    ),
    _GroupSpec(
        prefix="work_item", group_key="work_item",
        write_tools=(
            "work_item.checkpoint",
            "work_item.create",
            # #2334: the REST DELETE twin of work_item.outdate.
            "work_item.delete",
            "work_item.outdate",
            "work_item.reactivate",
            "work_item.set_progress",
            "work_item.transition",
            "work_item.update",
        ),
        read_only=frozenset({
            "work_item.resume",
        }),
    ),
    _GroupSpec(
        prefix="milestone", group_key="milestone",
        write_tools=(
            "milestone.bind_baseline",
            "milestone.create",
            # #2233: the REST DELETE is a real hard delete of a plain planning
            # row (no Artifact, no append-only children).
            "milestone.delete",
            "milestone.record_audit",
            "milestone.update",
        ),
        read_only=frozenset({
            "milestone.get",
            "milestone.list",
        }),
    ),
    _GroupSpec(
        prefix="review", group_key="review",
        write_tools=(
            "review.approve",
            "review.reject",
            "review.request_changes",
        ),
        read_only=frozenset({
            "review.list_pending",
        }),
    ),
    _GroupSpec(
        prefix="suggestion", group_key="suggestion",
        write_tools=(
            "suggestion.accept",
            "suggestion.capture",
            "suggestion.reject",
        ),
        read_only=frozenset({
            "suggestion.list",
        }),
    ),
    _GroupSpec(
        prefix="baseline", group_key="baseline",
        write_tools=(
            "baseline.create",
            "baseline.rollback_apply",
            "baseline.rollback_request",
            "baseline.set_tags",
        ),
        read_only=frozenset({
            "baseline.compare",
            "baseline.get",
            "baseline.list",
            "baseline.rollback_preview",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="goal", group_key="goal",
        read_only=frozenset({
            "goal.list_versions",
        }),
    ),
    _GroupSpec(
        prefix="main_goal", group_key="main_goal",
        read_only=frozenset({
            "main_goal.list_versions",
            "main_goal.query",
        }),
    ),
    _GroupSpec(
        prefix="requirement_bundle", group_key="requirement_bundle",
        read_only=frozenset({
            "requirement_bundle.attribute_schema",
            "requirement_bundle.compression_status",
            "requirement_bundle.export",
        }),
    ),
    _GroupSpec(
        prefix="interview", group_key="interview",
        write_tools=(
            "interview.abandon",
            "interview.answer",
            "interview.chat",
            "interview.formalize",
            "interview.grounding_context",
            "interview.set_target",
            "interview.start",
            # Issue #2592: the generic single-transition tool. Misspelt/"new"
            # names default to WRITE anyway (fail-closed), but listing it keeps
            # the policy registry the single readable source of the group's
            # read/write split.
            "interview.transition",
        ),
        read_only=frozenset({
            "interview.get",
            "interview.get_state",
            "interview.list",
            "interview.propose",
            # Issue #2592: the generic transitions read — a READ operation, so
            # it must not require the write role (same classification as
            # artifact.transitions).
            "interview.transitions",
        }),
    ),
    _GroupSpec(
        prefix="memory", group_key="memory",
        write_tools=(
            "memory.ask",
            "memory.evidence_ask",
            "memory.delete_workspace",
            # #2233: PATCH /api/v1/memory/entries/{entry_id}/ — history-
            # preserving content replacement (MemoryPolicy gates it, not the
            # workspace role matrix).
            "memory.entry_update",
            "memory.export",
            "memory.forget",
            "memory.overview",
            "memory.projection",
            "memory.promote",
            "memory.reconcile_artifact_index",
            "memory.remember_interaction",
            "memory.retry_derivation",
            "memory.settings",
            "memory.write",
        ),
        read_only=frozenset({
            "memory.derivation_health",
            "memory.digest",
            "memory.get",
            "memory.list",
            "memory.query",
            "memory.session_summaries",
        }),
        governance_tools=frozenset({
            "memory.delete_workspace",
            "memory.export",
            "memory.overview",
            "memory.projection",
            "memory.reconcile_artifact_index",
            "memory.retry_derivation",
            "memory.settings",
        }),
    ),
    _GroupSpec(
        prefix="link_type", group_key="link_type",
        write_tools=(
            # #2334: DELETE /api/v1/link-type-defaults/{key}/ parity.
            "link_type.delete",
        ),
        read_only=frozenset({
            "link_type.get",
            "link_type.list",
        }),
        governance_namespace=True,
    ),
    # P1.8 / M-11: the tenant-wide global workflow defaults on the same
    # Layer-2 facade the REST /workflow-defaults/ surface uses. Admin-only in
    # every handler; the whole namespace is governance, so an AUTHOR-tier key
    # never *calls* the definition editor (its write tools are also hidden from
    # tools/list; its reads are advertised but the handler refuses a non-admin).
    _GroupSpec(
        prefix="workflow_default", group_key="workflow_default",
        write_tools=(
            "workflow_default.add_state",
            "workflow_default.add_transition",
            "workflow_default.delete_state",
            "workflow_default.delete_transition",
            "workflow_default.initialize",
            "workflow_default.update_state",
            "workflow_default.update_transition",
        ),
        read_only=frozenset({
            "workflow_default.get",
            "workflow_default.list",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="attribute_definition", group_key="attribute_definition",
        read_only=frozenset({
            "attribute_definition.get",
            "attribute_definition.list",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="attribute_catalog", group_key="attribute_catalog",
        write_tools=(
            "attribute_catalog.add_to_definition",
            "attribute_catalog.create",
            "attribute_catalog.deprecate",
            "attribute_catalog.import",
            "attribute_catalog.reorder",
            "attribute_catalog.update",
        ),
        read_only=frozenset({
            "attribute_catalog.export",
            "attribute_catalog.list",
            "attribute_catalog.search",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="attribute_migration", group_key="attribute_migration",
        write_tools=(
            "attribute_migration.apply",
            "attribute_migration.dry_run",
            "attribute_migration.rollback",
        ),
        read_only=frozenset({
            "attribute_migration.get_run",
            "attribute_migration.list_runs",
            "attribute_migration.plan",
        }),
        governance_namespace=True,
    ),
    _GroupSpec(
        prefix="icd", group_key="icd",
        write_tools=(
            "icd.create",
            # #2334: the REST DELETE twin of icd.outdate.
            "icd.delete",
            # #2233: soft-delete/restore (#1381) and the structured parameters.
            "icd.outdate",
            "icd.parameter_create",
            "icd.parameter_delete",
            "icd.parameter_update",
            "icd.reactivate",
            "icd.update",
        ),
    ),
    _GroupSpec(
        prefix="comment", group_key="comment",
        write_tools=(
            "comment.create",
            # #2233: author-or-admin hard delete (Menschen-im-System §4).
            "comment.delete",
            "comment.resolve",
        ),
        read_only=frozenset({
            "comment.list",
        }),
    ),
    _GroupSpec(
        prefix="metrics", group_key="metrics",
        read_only=frozenset({
            "metrics.catalog",
            "metrics.get",
        }),
    ),
    _GroupSpec(
        prefix="reaction_rule", group_key="reaction_rule",
        read_only=frozenset({
            "reaction_rule.get",
            "reaction_rule.list",
        }),
    ),
    _GroupSpec(
        prefix="tree_display_config", group_key="tree_display_config",
        read_only=frozenset({
            "tree_display_config.get",
        }),
    ),
    _GroupSpec(
        prefix="create_form_definition", group_key="create_form_definition",
        read_only=frozenset({
            "create_form_definition.export",
            "create_form_definition.get",
        }),
    ),
    _GroupSpec(
        prefix="preference", group_key="preference",
        read_only=frozenset({
            "preference.get",
            "preference.registry",
        }),
        governance_tools=frozenset({
            "preference.set_default",
        }),
    ),
    _GroupSpec(
        prefix="quality", group_key="quality",
    ),
    _GroupSpec(
        prefix="summary", group_key="summary",
        write_tools=("summary.refresh",),
        read_only=frozenset({
            "summary.get",
        }),
    ),
    _GroupSpec(
        prefix="resource", group_key="resource",
        read_only=frozenset({
            "resource.list",
            "resource.read",
            "resource.templates_list",
        }),
    ),
    _GroupSpec(
        prefix="prompt", group_key="prompt",
        read_only=frozenset({
            "prompt.get",
            "prompt.list",
        }),
    ),
    _GroupSpec(
        prefix="tool", group_key="tool",
        read_only=frozenset({
            "tool.list_groups",
        }),
        always_visible=frozenset({
            "tool.list_groups",
        }),
    ),
    _GroupSpec(
        prefix="saved_view", group_key="saved_view",
        # #2214: the three write tools. They name their target view AND the
        # workspace it must belong to, so the dispatcher narrows the caller's
        # roles to the named workspace (workspace_id is required in each
        # schema) and the handler/service fences the view to it.
        write_tools=(
            "saved_view.create",
            "saved_view.delete",
            "saved_view.update",
        ),
        read_only=frozenset({
            "saved_view.apply",
            "saved_view.list",
        }),
    ),
)


# Derived aliases — the historical module-level collections, now computed once
# from :data:`GROUP_SPECS`. Set-valued aliases are order-independent; the
# ``_WRITE_TOOL_PREFIXES`` tuple is used only for membership/prefix tests, so
# its element order carries no semantics.
_WRITE_TOOL_PREFIXES: tuple[str, ...] = tuple(
    name for spec in GROUP_SPECS for name in spec.write_tools
)
_READ_ONLY_TOOL_NAMES: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.read_only
)
_READ_ONLY_TOOL_SUFFIXES: tuple[str, ...] = (".read", ".query")
_GOVERNANCE_TOOL_NAMESPACES: frozenset[str] = frozenset(
    spec.prefix for spec in GROUP_SPECS if spec.governance_namespace
)
_GOVERNANCE_TOOL_NAMES: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.governance_tools
)
#: Tools whose API-key scope gate is the ADMIN tier but whose ROLE gate is
#: Editor+. The two decisions are separate (H-254): the scope says which
#: capability the credential was issued for, the role matrix says who may act.
_EDITOR_ROLE_GOVERNANCE_TOOLS: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.editor_role_tools
)
_INSTANCE_LEVEL_TOOLS: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.instance_level
)
_ALWAYS_VISIBLE_TOOLS: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.always_visible
)
_TENANT_ADMIN_ELEVATED_USER_TOOLS: frozenset[str] = frozenset(
    name for spec in GROUP_SPECS for name in spec.tenant_admin_elevated
)


# ---------------------------------------------------------------------------
# Tool → feature-key mapping for preset filtering (REQ-L2-MC-008)
# ---------------------------------------------------------------------------

_TOOL_FEATURE_MAP: dict[str, str] = {
    "requirement.decompose": "llm_decompose",
    "requirement.validate": "llm_validate",
    "architecture.link": "architecture_links",
    "test.link": "test_links",
    "traceability.query": "traceability",
    # #1098: its collection sibling is gated by the same feature key as
    # traceability.query — a preset that disables traceability for a workspace
    # must not leave the link graph enumerable through the new tool.
    "traceability.query_links": "traceability",
    "artifact.get_tree": "artifact_tree",
}


# AUD-043: prefixes whose legacy ``{prefix}.delete`` tool is now published as
# ``{prefix}.outdate`` only. ``hidden_tool_aliases()`` keeps the old spelling
# as deprecated metadata for one release; both tools used to be advertised for
# the same soft-delete, so an agent had to choose between two names for one
# operation (and the ``delete`` spelling cannot carry the canonical
# ``change_reason`` audit key).
_HIDDEN_DELETE_ALIASES = frozenset(
    {"adr", "change_request", "glossary", "goal", "issue", "risk"}
)
