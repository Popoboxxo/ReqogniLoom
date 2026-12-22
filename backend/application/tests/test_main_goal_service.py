import uuid
from unittest.mock import MagicMock, patch

from django.test import TestCase

from application.ai_derivation_service import MOCK_FALLBACK_MARKER
from application.base import NotFoundError, PermissionDeniedError, ValidationError
from application.goal_service import GoalService
from application.main_goal_service import MainGoalService, main_goal_title
from application.models import MainGoal
from persistence.models import Artifact, Tenant, Workspace
from persistence.tenancy import TenantContext


def _make_ctx(*, tenant_id, roles=("editor",), user_id=None):
    """Build a lightweight AuthContext-compatible ctx for MainGoalService tests.

    Mirrors backend/application/tests/test_goal_service.py's ``_make_ctx``
    helper (MagicMock with the AuthContext attributes ServiceBase reads:
    ``tenant_id``, ``user_id``, ``active_roles``, ``has_role``).
    """
    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.user_id = user_id or uuid.uuid4()
    ctx.active_roles = roles
    ctx.has_role = lambda role: role in roles
    return ctx


def _provision_main_goal_workflow(workspace):
    """Create a real WorkflowEngineDefinition for MainGoal on *workspace*.

    Mirrors test_risk_service.py's ``risk`` fixture: the ``main_goal_default``
    preset is backfilled for *pre-existing* workspaces by migration 0012, but
    workspaces created ad hoc in tests (bypassing
    ``application.workspace_provisioning.provision_workspace_defaults``, which
    does not include Goal/MainGoal) need it created explicitly, otherwise
    ``approve``'s WorkflowEngine call has no WorkflowItemState to transition.
    """
    from workflow.services import create_default_workflow

    TenantContext.set_tenant(workspace.tenant_id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="main_goal_default",
            item_type="MainGoal",
            tenant_id=workspace.tenant_id,
        )
    finally:
        TenantContext.clear_tenant()


def _provision_goal_workflow(workspace):
    """Create a real WorkflowEngineDefinition for Goal on *workspace*.

    Counterpart of ``_provision_main_goal_workflow`` for the ``goal_default``
    preset — needed by the aggregation tests, which must approve a Goal
    through the real WorkflowEngine before it counts as aggregation input.
    """
    from workflow.services import create_default_workflow

    TenantContext.set_tenant(workspace.tenant_id)
    try:
        create_default_workflow(
            workspace_id=workspace.id,
            preset="goal_default",
            item_type="Goal",
            tenant_id=workspace.tenant_id,
        )
    finally:
        TenantContext.clear_tenant()


class MainGoalModelTests(TestCase):
    """Test MainGoal model (sanity, mirrors test_goal_service.py)."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="T1")
        TenantContext.set_tenant(self.tenant.id)
        self.workspace = Workspace.objects.create(tenant=self.tenant, name="W1")

    def tearDown(self):
        TenantContext.clear_tenant()

    def test_main_goal_model_creates_dedicated_artifact(self):
        artifact = Artifact.objects.create(
            tenant=self.tenant, workspace=self.workspace, artifact_type="MainGoal"
        )
        main_goal = MainGoal.objects.create(
            artifact=artifact,
            tenant_id=self.tenant.id,
            workspace_id=self.workspace.id,
            sequence_number=1,
            content="Become the market leader in onboarding speed within 12 months.",
            source="manual",
            generated_from_goal_ids=[],
        )
        self.assertEqual(main_goal.artifact_id, artifact.id)
        self.assertEqual(main_goal.source, "manual")


class MainGoalServiceCreateManualTests(TestCase):
    """Test MainGoalService.create_manual and the goals_enabled gate."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="T1")
        TenantContext.set_tenant(self.tenant.id)

    def tearDown(self):
        TenantContext.clear_tenant()

    def test_create_manual_raises_when_goals_disabled(self):
        """An explicitly disabled workspace must still reject the write.

        #402 (cluster 5, spec D2) flipped the *default* to True, so the gate
        is now exercised with an explicit ``goals_enabled=False`` instead of
        relying on the model default.
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-disabled", goals_enabled=False
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        with self.assertRaises(PermissionDeniedError):
            MainGoalService().create_manual(
                workspace_id=workspace.id,
                content="Manually authored main goal.",
                ctx=ctx,
            )

    def test_create_manual_creates_main_goal_in_entwurf(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-enabled", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        result = MainGoalService().create_manual(
            workspace_id=workspace.id,
            content="Manually authored main goal.",
            ctx=ctx,
        )

        self.assertEqual(result["source"], "manual")
        self.assertEqual(result["status"], "Entwurf")
        self.assertEqual(result["sequence_number"], 1)

        main_goal = MainGoal.objects.get(id=result["id"])
        self.assertIsNotNone(main_goal.artifact_id)
        self.assertEqual(main_goal.content, "Manually authored main goal.")

    def test_create_manual_snapshots_the_predecessor_without_identity_keys(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-snapshot", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)
        svc = MainGoalService()
        with patch("application.main_goal_service.note_write") as note_write:
            svc.create_manual(
                workspace_id=workspace.id, content="Draft v1.", ctx=ctx
            )
            self.assertEqual(note_write.call_args.args[3], {})
            svc.create_manual(
                workspace_id=workspace.id, content="Draft v2.", ctx=ctx
            )
            before = note_write.call_args.args[3]
        self.assertEqual(before["content"], "Draft v1.")
        for key in (
            "id",
            "artifact",
            "artifact_id",
            "tenant",
            "tenant_id",
            "workspace",
            "workspace_id",
            "sequence_number",
            "created_at",
            "updated_at",
            "modified_at",
            "version",
        ):
            self.assertNotIn(key, before)

    def test_create_manual_increments_sequence_number(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-enabled-2", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)
        svc = MainGoalService()

        first = svc.create_manual(
            workspace_id=workspace.id, content="Draft v1.", ctx=ctx
        )
        second = svc.create_manual(
            workspace_id=workspace.id, content="Draft v2.", ctx=ctx
        )

        self.assertEqual(first["sequence_number"], 1)
        self.assertEqual(second["sequence_number"], 2)
        self.assertEqual(
            MainGoal.objects.filter(workspace_id=workspace.id).count(), 2
        )

    def test_create_manual_raises_when_content_empty(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-enabled-3", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        with self.assertRaises(ValidationError):
            MainGoalService().create_manual(
                workspace_id=workspace.id, content="", ctx=ctx
            )


class MainGoalServiceGenerateAiTests(TestCase):
    """Test MainGoalService.generate_ai and the goals_enabled/goals_ai_enabled gates."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="T1")
        TenantContext.set_tenant(self.tenant.id)

    def tearDown(self):
        TenantContext.clear_tenant()

    def test_generate_ai_raises_when_goals_disabled(self):
        """goals_enabled=False must block AI generation even if goals_ai_enabled=True."""
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-goals-disabled",
            goals_enabled=False,
            goals_ai_enabled=True,
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        with self.assertRaises(PermissionDeniedError):
            MainGoalService().generate_ai(workspace_id=workspace.id, ctx=ctx)

    def test_generate_ai_raises_when_ai_disabled(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-ai-disabled",
            goals_enabled=True,
            goals_ai_enabled=False,
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        with self.assertRaisesMessage(ValidationError, "AI generation is disabled"):
            MainGoalService().generate_ai(workspace_id=workspace.id, ctx=ctx)

    def test_generate_ai_raises_when_no_goals_exist(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-no-goals",
            goals_enabled=True,
            goals_ai_enabled=True,
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        with self.assertRaises(ValidationError):
            MainGoalService().generate_ai(workspace_id=workspace.id, ctx=ctx)

    def test_generate_ai_aggregates_approved_goals_into_main_goal(self):
        """Only ``Freigegeben`` Goals aggregate (design spec 3/4.2).

        The Goal is therefore approved through the real WorkflowEngine before
        generation; a bare ``create_version`` leaves it in ``Entwurf``, which
        must not reach the LLM (see the exclusion test below).
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-ai-enabled",
            goals_enabled=True,
            goals_ai_enabled=True,
        )
        _provision_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))

        goal = GoalService().create_version(
            workspace_id=workspace.id,
            title="Reduce onboarding time",
            description="Cut onboarding from 5 days to 2 days.",
            lineage_id=None,
            ctx=editor_ctx,
        )
        GoalService().transition_status(
            uuid.UUID(goal["id"]),
            "Freigegeben",
            approver_ctx,
            change_reason="Goal approved.",
        )

        result = MainGoalService().generate_ai(
            workspace_id=workspace.id, ctx=approver_ctx
        )

        self.assertEqual(result["source"], "ai")
        self.assertEqual(result["status"], "Entwurf")
        self.assertEqual(result["generated_from_goal_ids"], [goal["id"]])
        # Regression guard for #229: with LLM_PROVIDER=mock (the default),
        # MockLlmProvider.complete() had no "goal_aggregate" branch and fell
        # through to its generic ``json.dumps([])`` fallback, so ``content``
        # was the literal string "[]" — truthy, so the old bare
        # ``assertTrue(result["content"])`` above passed even with the bug.
        self.assertTrue(result["content"])
        self.assertNotEqual(result["content"], "[]")
        self.assertIn(goal["title"], result["content"])

        main_goal = MainGoal.objects.get(id=result["id"])
        self.assertEqual(main_goal.source, "ai")
        self.assertEqual(main_goal.generated_from_goal_ids, [goal["id"]])
        self.assertNotEqual(main_goal.content, "[]")

    def test_generate_ai_ignores_unapproved_goals(self):
        """An ``Entwurf`` Goal is not aggregation input — generation must fail.

        Regression guard for the review finding that ``generate_ai`` fed
        ``GoalService.list_current`` (drafts included) into the LLM.
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-draft-only",
            goals_enabled=True,
            goals_ai_enabled=True,
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)

        GoalService().create_version(
            workspace_id=workspace.id,
            title="Unapproved draft goal",
            description="",
            lineage_id=None,
            ctx=ctx,
        )

        with self.assertRaisesMessage(ValidationError, "No approved"):
            MainGoalService().generate_ai(workspace_id=workspace.id, ctx=ctx)

    def test_generate_ai_uses_approved_version_not_newer_draft(self):
        """A newer draft revision must not displace its approved predecessor."""
        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-approved-then-draft",
            goals_enabled=True,
            goals_ai_enabled=True,
        )
        _provision_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))
        svc = GoalService()

        first = svc.create_version(
            workspace_id=workspace.id,
            title="Approved v1",
            description="",
            lineage_id=None,
            ctx=editor_ctx,
        )
        svc.transition_status(
            uuid.UUID(first["id"]),
            "Freigegeben",
            approver_ctx,
            change_reason="v1 approved.",
        )
        svc.create_version(
            workspace_id=workspace.id,
            title="Draft v2",
            description="",
            lineage_id=uuid.UUID(first["lineage_id"]),
            ctx=editor_ctx,
        )

        result = MainGoalService().generate_ai(
            workspace_id=workspace.id, ctx=approver_ctx
        )

        self.assertEqual(result["generated_from_goal_ids"], [first["id"]])

    def test_generate_ai_strips_mock_fallback_marker_and_flags_result(self):
        """UI-28 (Systemaudit 2026-08-27 AP-5): when ``_complete()`` degrades
        to the mock provider (``LlmNotConfiguredError``/
        ``LlmProviderUnknownError`` from ``get_provider()``), the persisted
        MainGoal content must not carry ``MOCK_FALLBACK_MARKER`` and the
        returned dict must report ``is_mock_fallback=True`` so the REST view
        (and, downstream, ``MainGoalPanel.tsx``'s mock-fallback hint) can
        surface it — see ``MainGoalService.generate_ai``'s own comment on
        this contract.
        """
        from llm_adapter.providers import LlmNotConfiguredError

        workspace = Workspace.objects.create(
            tenant=self.tenant,
            name="W-mock-fallback",
            goals_enabled=True,
            goals_ai_enabled=True,
        )
        _provision_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))

        goal = GoalService().create_version(
            workspace_id=workspace.id,
            title="Reduce onboarding time",
            description="Cut onboarding from 5 days to 2 days.",
            lineage_id=None,
            ctx=editor_ctx,
        )
        GoalService().transition_status(
            uuid.UUID(goal["id"]),
            "Freigegeben",
            approver_ctx,
            change_reason="Goal approved.",
        )

        # `_complete()` imports `get_provider` from `llm_adapter.providers`
        # locally on every call, so patching it at its defining module (not
        # `application.ai_derivation_service`) is what actually takes effect
        # — mirrors `test_ai_derivation_service.py`'s
        # `monkeypatch.setattr("llm_adapter.providers.get_provider", ...)`.
        with patch(
            "llm_adapter.providers.get_provider",
            side_effect=LlmNotConfiguredError("no provider configured"),
        ):
            result = MainGoalService().generate_ai(
                workspace_id=workspace.id, ctx=approver_ctx
            )

        self.assertTrue(result["is_mock_fallback"])
        self.assertFalse(result["content"].startswith(MOCK_FALLBACK_MARKER))
        self.assertNotIn(MOCK_FALLBACK_MARKER, result["content"])

        main_goal = MainGoal.objects.get(id=result["id"])
        self.assertFalse(main_goal.content.startswith(MOCK_FALLBACK_MARKER))
        self.assertNotIn(MOCK_FALLBACK_MARKER, main_goal.content)


class MainGoalServiceApproveTests(TestCase):
    """Test MainGoalService.approve — must go through the WorkflowEngine."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="T1")
        TenantContext.set_tenant(self.tenant.id)

    def tearDown(self):
        TenantContext.clear_tenant()

    def test_approve_transitions_to_freigegeben_and_becomes_current(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-approve", goals_enabled=True
        )
        _provision_main_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))
        svc = MainGoalService()

        created = svc.create_manual(
            workspace_id=workspace.id, content="Draft main goal.", ctx=editor_ctx
        )
        approved = svc.approve(
            uuid.UUID(created["id"]),
            approver_ctx,
            change_reason="Reviewed and approved.",
        )

        self.assertEqual(approved["status"], "Freigegeben")

        current = svc.get_current(workspace.id, approver_ctx)
        self.assertIsNotNone(current)
        self.assertEqual(str(current.id), created["id"])

    def test_approve_rejects_role_without_approver_permission(self):
        """The main_goal_default preset gates Entwurf->Freigegeben to approver/admin.

        The WorkflowEngine's TransitionValidator rejects the role with
        ``EC_ROLE_NOT_ALLOWED``; ``WorkflowFacade._remap_workflow_exc`` maps
        that (alongside every other transition rejection) to
        ``application.base.ValidationError`` — verified against real test
        output rather than assumed from the brief.
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-approve-denied", goals_enabled=True
        )
        _provision_main_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        svc = MainGoalService()

        created = svc.create_manual(
            workspace_id=workspace.id, content="Draft main goal.", ctx=editor_ctx
        )

        with self.assertRaises(PermissionDeniedError):
            svc.approve(
                uuid.UUID(created["id"]),
                editor_ctx,
                change_reason="Trying without approver role.",
            )

    def test_approve_raises_not_found_for_unknown_id(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-approve-404", goals_enabled=True
        )
        _provision_main_goal_workflow(workspace)
        ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))

        with self.assertRaises(NotFoundError):
            MainGoalService().approve(uuid.uuid4(), ctx, change_reason="n/a")

    def test_approve_uses_real_workflow_engine_not_raw_field_write(self):
        """Approving without a provisioned WorkflowEngineDefinition must fail hard.

        A raw ``main_goal.status = "Freigegeben"; main_goal.save(...)`` would
        succeed unconditionally regardless of workflow configuration; going
        through the real WorkflowEngine (WorkflowStateError when no
        WorkflowItemState/definition exists) must instead raise.
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-no-workflow", goals_enabled=True
        )
        # Intentionally NOT calling _provision_main_goal_workflow(workspace).
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))
        svc = MainGoalService()

        created = svc.create_manual(
            workspace_id=workspace.id, content="Draft main goal.", ctx=editor_ctx
        )

        with self.assertRaises(Exception):
            svc.approve(
                uuid.UUID(created["id"]),
                approver_ctx,
                change_reason="No workflow provisioned.",
            )

        main_goal = MainGoal.objects.get(id=created["id"])
        # Task 12: the `status` column is dropped -- no WorkflowItemState was
        # ever created (no definition provisioned), so this resolves through
        # the initial-state fallback.
        from workflow import state_reader

        resolved = state_reader.current_state(
            "MainGoal", main_goal.id
        ) or state_reader.initial_state("MainGoal")
        self.assertEqual(resolved, "Entwurf")


class MainGoalServiceReadTests(TestCase):
    """Test MainGoalService.get_current and list_versions."""

    def setUp(self):
        self.tenant = Tenant.objects.create(name="T1")
        TenantContext.set_tenant(self.tenant.id)

    def tearDown(self):
        TenantContext.clear_tenant()

    def test_get_current_returns_none_when_never_approved(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-never-approved", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)
        svc = MainGoalService()

        svc.create_manual(workspace_id=workspace.id, content="Draft only.", ctx=ctx)

        self.assertIsNone(svc.get_current(workspace.id, ctx))

    def test_get_current_returns_newest_freigegeben_row(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-versions", goals_enabled=True
        )
        _provision_main_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))
        svc = MainGoalService()

        first = svc.create_manual(
            workspace_id=workspace.id, content="Draft v1.", ctx=editor_ctx
        )
        svc.approve(uuid.UUID(first["id"]), approver_ctx, change_reason="v1 approved.")

        second = svc.create_manual(
            workspace_id=workspace.id, content="Draft v2.", ctx=editor_ctx
        )
        svc.approve(uuid.UUID(second["id"]), approver_ctx, change_reason="v2 approved.")

        current = svc.get_current(workspace.id, approver_ctx)
        self.assertEqual(str(current.id), second["id"])

    def test_get_current_ignores_newer_unapproved_draft(self):
        """A newer ``Entwurf`` row must NOT displace the approved version.

        Defining behavior of the immutable-row-per-version model (design spec
        4.5): until the new draft is itself approved, the previously approved
        version stays the valid one. ``test_get_current_returns_newest_
        freigegeben_row`` approves both versions and therefore never covers
        this path.
        """
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-draft-not-current", goals_enabled=True
        )
        _provision_main_goal_workflow(workspace)
        editor_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("editor",))
        approver_ctx = _make_ctx(tenant_id=self.tenant.id, roles=("approver",))
        svc = MainGoalService()

        approved = svc.create_manual(
            workspace_id=workspace.id, content="Approved v1.", ctx=editor_ctx
        )
        svc.approve(
            uuid.UUID(approved["id"]), approver_ctx, change_reason="v1 approved."
        )

        draft = svc.create_manual(
            workspace_id=workspace.id, content="Unapproved v2.", ctx=editor_ctx
        )
        self.assertEqual(draft["status"], "Entwurf")

        current = svc.get_current(workspace.id, approver_ctx)
        self.assertIsNotNone(current)
        self.assertEqual(str(current.id), approved["id"])
        self.assertEqual(current.content, "Approved v1.")

        # ... and only becomes current once it is itself approved.
        svc.approve(uuid.UUID(draft["id"]), approver_ctx, change_reason="v2 approved.")
        self.assertEqual(
            str(svc.get_current(workspace.id, approver_ctx).id), draft["id"]
        )

    def test_list_versions_returns_all_versions_ordered(self):
        workspace = Workspace.objects.create(
            tenant=self.tenant, name="W-list-versions", goals_enabled=True
        )
        ctx = _make_ctx(tenant_id=self.tenant.id)
        svc = MainGoalService()

        svc.create_manual(workspace_id=workspace.id, content="Draft v1.", ctx=ctx)
        svc.create_manual(workspace_id=workspace.id, content="Draft v2.", ctx=ctx)

        versions = svc.list_versions(workspace.id, ctx)

        self.assertEqual([v["sequence_number"] for v in versions], [1, 2])
        self.assertEqual(versions[0]["label"], "v1")
        self.assertEqual(versions[1]["label"], "v2")


class MainGoalTitleTests(TestCase):
    """#2492: the derived title is the first non-empty line, capped."""

    def test_first_non_empty_line(self):
        assert main_goal_title("\n  Zeitmaschine ohne Plutonium  \nzweite Zeile") == (
            "Zeitmaschine ohne Plutonium"
        )

    def test_empty_content_has_no_title(self):
        assert main_goal_title("") == ""
        assert main_goal_title(None) == ""

    def test_long_content_is_capped(self):
        assert len(main_goal_title("x" * 500)) == 200
