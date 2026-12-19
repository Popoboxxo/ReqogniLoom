"""
Tests for COMP-AS-008b ReqifImportService (REQ-147).

leaf_id : COMP-AS-008b
req_id  : REQ-147

Round-trips real ORM data through ReqifExportService -> ReqIF 1.2 XML ->
ReqifImportService into a *second* workspace, asserting object/relation
counts, hierarchy, and idempotency on re-import. Also covers dry-run,
per-object/per-relation soft-error handling, and the REQ-143 status-mirror
coupling (mapping onto a WorkflowEngineDefinition's states, or normalising
to "draft" when no definition exists).

DB-marker convention mirrors test_reqif_export_service.py: module-level
``pytestmark = pytest.mark.django_db``, tenant context activated via
persistence.middleware.set_request_tenant/clear_request_tenant.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from reqif.parser import ReqIFParser

from application.base import ValidationError
from application.reqif_export_service import ReqifExportService
from application.reqif_import_service import ReqifImportService
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import (
    Artifact,
    Requirement,
    StakeholderNeed,
    Tenant,
    TraceLink,
    Workspace,
)
from workflow.models import WorkflowEngineDefinition, WorkflowItemState

pytestmark = pytest.mark.django_db


# ---------- Helpers ----------


def _make_ctx(tenant_id):
    ctx = MagicMock()
    ctx.tenant_id = tenant_id
    ctx.user_id = uuid.uuid4()
    ctx.active_roles = ("editor",)
    return ctx


def _export(workspace_id, tenant_id) -> str:
    svc = ReqifExportService()
    return svc.export_reqif(workspace_id=workspace_id, ctx=_make_ctx(tenant_id)).content


def _import(reqif_text, workspace_id, tenant_id, dry_run=False):
    svc = ReqifImportService()
    return svc.import_reqif(
        reqif_text=reqif_text,
        workspace_id=workspace_id,
        ctx=_make_ctx(tenant_id),
        dry_run=dry_run,
    )


# ---------- Fixture: source workspace with hierarchy + tracelinks ----------


@pytest.fixture
def source_workspace():
    """Same shape as test_reqif_export_service.reqif_workspace.

    Tree:  need1 -> req1 -> req2   (3 levels deep)
           need2                    (top-level)
           req3                     (top-level)
    TraceLinks: req1 --derives-from--> need1, req2 --verifies--> req1
    """
    tenant = Tenant.objects.create(
        name="Reqif-Import-Src-T", slug="reqif-import-src-t", is_active=True
    )
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="Reqif Import Src WS", preset={"name": "standard"}
        )

        need1_art = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="StakeholderNeed"
        )
        need1 = StakeholderNeed.objects.create(
            tenant=tenant,
            artifact=need1_art,
            title="Need One",
            description="First need",
            category="functional",
            moscow_priority="Must",
            uid="NEED-001",
        )
        need2_art = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="StakeholderNeed"
        )
        need2 = StakeholderNeed.objects.create(
            tenant=tenant,
            artifact=need2_art,
            title="Need Two",
            description="Second need",
            category="functional",
            uid="NEED-002",
        )

        req1_art = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
            parent=need1_art,
        )
        req1 = Requirement.objects.create(
            tenant=tenant,
            artifact=req1_art,
            title="Req One",
            description="Req one description",
            category="functional",
            verification_method="Test",
            uid="REQ-001",
        )
        req2_art = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
            parent=req1_art,
        )
        req2 = Requirement.objects.create(
            tenant=tenant,
            artifact=req2_art,
            title="Req Two",
            description="Req two description",
            category="functional",
            verification_method="Review",
            uid="REQ-002",
        )
        req3_art = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="Requirement"
        )
        req3 = Requirement.objects.create(
            tenant=tenant,
            artifact=req3_art,
            title="Req Three",
            description="Req three description",
            category="non-functional",
            uid="REQ-003",
        )

        satisfies_link = TraceLink.objects.create(
            tenant=tenant, source=req1_art, target=need1_art, link_type="derives-from"
        )
        verifies_link = TraceLink.objects.create(
            tenant=tenant, source=req2_art, target=req1_art, link_type="verifies"
        )

        yield {
            "tenant": tenant,
            "workspace": workspace,
            "need1": need1,
            "need2": need2,
            "req1": req1,
            "req2": req2,
            "req3": req3,
            "satisfies_link": satisfies_link,
            "verifies_link": verifies_link,
        }
    finally:
        clear_request_tenant()


@pytest.fixture
def target_workspace(source_workspace):
    """A second, empty workspace in the SAME tenant as source_workspace."""
    tenant = source_workspace["tenant"]
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="Reqif Import Target WS", preset={"name": "standard"}
        )
        yield workspace
    finally:
        clear_request_tenant()


# ---------- Round-trip: export -> import into a second workspace ----------


class TestReqifImportRoundTrip:
    def test_import_creates_all_entities_in_target_workspace(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        result = _import(reqif_text, target_workspace.id, tenant.id)

        assert result.success is True
        assert result.dry_run is False
        assert result.needs.created == 2
        assert result.needs.updated == 0
        assert result.needs.skipped == 0
        assert result.requirements.created == 3
        assert result.requirements.updated == 0
        assert result.requirements.skipped == 0
        assert result.relations.created == 2
        assert result.relations.skipped == 0

        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 2
        )
        assert (
            Requirement.objects.filter(artifact__workspace=target_workspace).count() == 3
        )
        assert TraceLink.objects.filter(source__workspace=target_workspace).count() == 2

    def test_foreign_identifier_is_retained_and_reexported(
        self, source_workspace, target_workspace
    ):
        """Issue #1003: an incoming non-`_<uuid>` identifier is stored and re-exported.

        A foreign tool's SPEC-OBJECT identifier must survive import (stored on
        ``Artifact.reqif_identifier``) and be emitted verbatim on the next
        export, instead of being replaced by the internal ``_<Artifact.id>``.
        """
        from persistence.models import Artifact

        tenant = source_workspace["tenant"]
        internal = f"_{source_workspace['req1'].artifact.id}"
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        foreign_text = reqif_text.replace(
            f'IDENTIFIER="{internal}"', 'IDENTIFIER="OBJ-9"'
        )
        foreign_text = foreign_text.replace(
            f'SPEC-OBJECT="{internal}"', 'SPEC-OBJECT="OBJ-9"'
        )
        foreign_text = foreign_text.replace(f'source="{internal}"', 'source="OBJ-9"')
        foreign_text = foreign_text.replace(f'target="{internal}"', 'target="OBJ-9"')

        result = _import(foreign_text, target_workspace.id, tenant.id)
        assert result.success is True

        imported = Artifact.objects.get(
            workspace=target_workspace, reqif_identifier="OBJ-9"
        )
        assert imported.reqif_uid is not None

        # Re-export the target workspace: the foreign identifier must survive.
        target_text = _export(target_workspace.id, tenant.id)
        assert 'IDENTIFIER="OBJ-9"' in target_text

    def test_import_preserves_attribute_values(self, source_workspace, target_workspace):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        _import(reqif_text, target_workspace.id, tenant.id)

        req1_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        )
        assert req1_copy.title == "Req One"
        assert req1_copy.description == "Req one description"
        assert req1_copy.category == "functional"
        assert req1_copy.verification_method == "Test"

        need1_copy = StakeholderNeed.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="NEED-001"
        )
        assert need1_copy.title == "Need One"
        assert need1_copy.moscow_priority == "Must"

    def test_import_reproduces_hierarchy(self, source_workspace, target_workspace):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        _import(reqif_text, target_workspace.id, tenant.id)

        need1_copy = StakeholderNeed.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="NEED-001"
        )
        req1_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        )
        req2_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-002"
        )
        req3_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-003"
        )

        assert req1_copy.artifact.parent_id == need1_copy.artifact_id
        assert req2_copy.artifact.parent_id == req1_copy.artifact_id
        assert req3_copy.artifact.parent_id is None

    def test_import_reproduces_tracelinks(self, source_workspace, target_workspace):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        _import(reqif_text, target_workspace.id, tenant.id)

        need1_copy = StakeholderNeed.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="NEED-001"
        )
        req1_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        )
        req2_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-002"
        )

        assert TraceLink.objects.filter(
            source=req1_copy.artifact, target=need1_copy.artifact, link_type="derives-from"
        ).exists()
        assert TraceLink.objects.filter(
            source=req2_copy.artifact, target=req1_copy.artifact, link_type="verifies"
        ).exists()

    def test_reimport_same_document_is_idempotent(self, source_workspace, target_workspace):
        """REQ-147 + ADR-014 §3: re-importing the same ReqIF file is an idempotent
        no-op for identical objects (skipped DUPLICATE) and updates in place for
        changed ones; no duplicates."""
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        _import(reqif_text, target_workspace.id, tenant.id)
        result2 = _import(reqif_text, target_workspace.id, tenant.id)

        assert result2.success is True
        assert result2.needs.created == 0
        assert result2.needs.updated == 0
        # Identical content -> idempotent skip (DUPLICATE), no second write.
        assert result2.needs.skipped == 2
        assert result2.requirements.created == 0
        assert result2.requirements.updated == 0
        assert result2.requirements.skipped == 3
        duplicate_codes = {
            item["cause"]["code"]
            for item in result2.requirements.items
            if item["status"] == "skipped"
        }
        assert duplicate_codes == {"DUPLICATE"}
        # Relations upsert via get_or_create — re-import must not duplicate.
        assert result2.relations.created == 0
        assert result2.relations.updated == 2

        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 2
        )
        assert (
            Requirement.objects.filter(artifact__workspace=target_workspace).count() == 3
        )
        assert TraceLink.objects.filter(source__workspace=target_workspace).count() == 2

        # F3 (ADR-014 §5): the legacy additive `errors` view must not change
        # meaning — a reimport produces only DUPLICATE *skips*, so `errors`
        # stays empty while the v2 `items`/`counts` carry the skips.
        assert result2.needs.errors == []
        assert result2.requirements.errors == []
        assert all(item["status"] == "skipped" for item in result2.requirements.items)
        assert result2.counts["skipped"] == 5
        assert result2.counts["failed"] == 0

    def test_reimport_into_same_workspace_updates_not_duplicates(self, source_workspace):
        """Re-exporting + re-importing into the ORIGINAL workspace must update,
        not create duplicates (identifiers match existing Artifacts)."""
        tenant = source_workspace["tenant"]
        workspace = source_workspace["workspace"]
        reqif_text = _export(workspace.id, tenant.id)

        result = _import(reqif_text, workspace.id, tenant.id)

        assert result.needs.created == 0
        assert result.needs.updated == 2
        assert result.requirements.created == 0
        assert result.requirements.updated == 3
        assert (
            StakeholderNeed.objects.filter(artifact__workspace=workspace).count() == 2
        )
        assert Requirement.objects.filter(artifact__workspace=workspace).count() == 3


# ---------- Dry-run ----------


class TestReqifImportDryRun:
    def test_dry_run_report_matches_real_run_but_db_unchanged(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        dry_result = _import(reqif_text, target_workspace.id, tenant.id, dry_run=True)

        assert dry_result.dry_run is True
        assert dry_result.needs.created == 2
        assert dry_result.requirements.created == 3
        assert dry_result.relations.created == 2

        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 0
        )
        assert (
            Requirement.objects.filter(artifact__workspace=target_workspace).count() == 0
        )
        assert TraceLink.objects.filter(source__workspace=target_workspace).count() == 0

        # A real run afterwards produces the identical report.
        real_result = _import(reqif_text, target_workspace.id, tenant.id, dry_run=False)
        assert real_result.needs.created == dry_result.needs.created
        assert real_result.requirements.created == dry_result.requirements.created
        assert real_result.relations.created == dry_result.relations.created


# ---------- Error / edge cases ----------


class TestReqifImportErrorCases:
    def test_broken_xml_raises_validation_error(self, target_workspace, source_workspace):
        tenant = source_workspace["tenant"]

        with pytest.raises(ValidationError):
            _import("<not-valid-reqif>><<<", target_workspace.id, tenant.id)

        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 0
        )

    def test_empty_document_raises_validation_error(self, target_workspace, source_workspace):
        tenant = source_workspace["tenant"]
        with pytest.raises(ValidationError):
            _import("   ", target_workspace.id, tenant.id)

    def test_unknown_spec_object_type_is_skipped_and_reported(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        # Corrupt one SPEC-OBJECT-TYPE reference to something out of REQ-147 scope.
        mutated = reqif_text.replace(
            'SPEC-OBJECT-TYPE-REF>ST-StakeholderNeed<', 'SPEC-OBJECT-TYPE-REF>ST-Unknown<', 1
        )
        assert mutated != reqif_text  # sanity: replacement actually happened

        result = _import(mutated, target_workspace.id, tenant.id)

        # One need's SPEC-OBJECT-TYPE-REF now points at an undeclared type;
        # it must be skipped, reported as a warning, not create a row.
        assert any("unknown" in w.lower() for w in result.warnings)
        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 1
        )

    def test_relation_with_missing_endpoint_is_skipped_and_reported(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        # Remove need1's SPEC-OBJECT entirely so the derives-from relation that
        # targets it becomes unresolvable.
        import re

        need1_so_id = f"_{source_workspace['need1'].artifact_id}"

        mutated = re.sub(
            rf'<SPEC-OBJECT IDENTIFIER="{re.escape(need1_so_id)}".*?</SPEC-OBJECT>',
            "",
            reqif_text,
            flags=re.DOTALL,
        )
        assert mutated != reqif_text

        result = _import(mutated, target_workspace.id, tenant.id)

        assert result.relations.skipped >= 1
        # F3: a skip is not a failure, so the legacy `errors` view stays empty;
        # the reason is visible in the v2 `items` instead.
        assert result.relations.errors == []
        assert any(
            item["status"] == "skipped"
            and (
                "not resolvable" in item["cause"]["message"]
                or "endpoint" in item["cause"]["message"]
            )
            for item in result.relations.items
        )
        # The other relation (verifies, between req1/req2) still imports fine.
        assert result.relations.created == 1


# ---------- Status mapping (REQ-143) ----------


class TestReqifImportStatusMapping:
    def test_status_mapped_onto_workflow_state_when_definition_exists(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        set_request_tenant(tenant.id)
        try:
            WorkflowEngineDefinition.objects.create(
                tenant=tenant,
                workspace_id=target_workspace.id,
                item_type="Requirement",
                preset=WorkflowEngineDefinition.PRESET_STANDARD,
                workflow_json={
                    "states": ["draft", "in_review", "approved", "deprecated"],
                    "transitions": [],
                },
            )
            # Task 12: the `status` column is dropped, so req2's "in_review"
            # source status (this test's whole premise -- the export must
            # carry a non-default value for the mapping to be meaningful)
            # can only be represented by a real WorkflowItemState now.
            source_definition = WorkflowEngineDefinition.objects.create(
                tenant=tenant,
                workspace_id=source_workspace["workspace"].id,
                item_type="Requirement",
                preset=WorkflowEngineDefinition.PRESET_STANDARD,
                workflow_json={
                    "states": ["draft", "in_review", "approved", "deprecated"],
                    "transitions": [],
                },
            )
            WorkflowItemState.objects.create(
                tenant=tenant,
                item_id=source_workspace["req2"].id,
                item_type="Requirement",
                workspace_id=source_workspace["workspace"].id,
                definition=source_definition,
                current_state="in_review",
            )
        finally:
            clear_request_tenant()

        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        _import(reqif_text, target_workspace.id, tenant.id)

        req2_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-002"
        )
        # req2 was exported with status "in_review", a known state of the
        # target definition -> kept as-is, and a WorkflowItemState mirrors it.
        # Task 12: the `status` column is dropped, so WorkflowItemState is
        # the only place left to check.
        state = WorkflowItemState.objects.get(
            item_id=req2_copy.id, item_type="Requirement"
        )
        assert state.current_state == "in_review"
        assert state.workspace_id == target_workspace.id
        # AUD-2026-09-168: the import used to flip ``current_state`` without
        # touching ``version`` (a CAS blind spot: a client holding
        # ``expected_version`` could not detect -- let alone block -- the
        # overwrite) and without a history entry. The shared CAS writer now
        # creates the row at the initial state (version 1) and CAS-moves it
        # once -> version 2.
        assert state.version == 2
        from workflow.models import WorkflowHistoryEntry

        assert WorkflowHistoryEntry.objects.filter(
            item_state=state,
            from_state="draft",
            to_state="in_review",
            transitioned_by="import",
        ).exists()

    def test_unknown_status_normalises_to_draft_without_definition(
        self, source_workspace, target_workspace
    ):
        """No WorkflowEngineDefinition for StakeholderNeed in target_workspace ->
        no WorkflowItemState row is created (the FK to a definition is
        PROTECT). Task 12: the `status` column that used to at least keep
        the normalised ("unknown" -> "draft") value is dropped, so this case
        now has no record of the imported status anywhere at all --
        documented, reviewed data-loss tradeoff, see the Task 12 report
        Finding 2.

        Mutates need1's ATTR-STATUS value to an unrecognised free-text status
        before importing, exercising the "unknown -> draft" branch of
        _map_status (which still runs -- it just has nowhere left to persist
        its result when there is no definition).
        """
        import re

        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        need1_so_id = f"_{source_workspace['need1'].artifact_id}"
        match = re.search(
            rf'<SPEC-OBJECT IDENTIFIER="{re.escape(need1_so_id)}".*?</SPEC-OBJECT>',
            reqif_text,
            flags=re.DOTALL,
        )
        assert match is not None
        block = match.group(0)
        mutated_block = block.replace(
            'THE-VALUE="draft"', 'THE-VALUE="frobnicated-status"', 1
        )
        assert mutated_block != block  # sanity: mutation actually applied
        mutated = reqif_text.replace(block, mutated_block, 1)

        _import(mutated, target_workspace.id, tenant.id)

        need1_copy = StakeholderNeed.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="NEED-001"
        )
        assert not WorkflowItemState.objects.filter(
            item_id=need1_copy.id, item_type="StakeholderNeed"
        ).exists()

    def test_status_outside_definition_states_falls_back_to_first_state(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        # req2 is exported with status "in_review"; give the target a
        # definition whose states do NOT include "in_review" at all.
        set_request_tenant(tenant.id)
        try:
            WorkflowEngineDefinition.objects.create(
                tenant=tenant,
                workspace_id=target_workspace.id,
                item_type="Requirement",
                preset=WorkflowEngineDefinition.PRESET_STANDARD,
                workflow_json={
                    "states": ["backlog", "active", "done"],
                    "transitions": [],
                },
            )
        finally:
            clear_request_tenant()

        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        _import(reqif_text, target_workspace.id, tenant.id)

        req2_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-002"
        )
        state = WorkflowItemState.objects.get(
            item_id=req2_copy.id, item_type="Requirement"
        )
        assert state.current_state == "backlog"


# ---------- Upsert identifier-collision handling ----------


class TestReqifImportUpsertCollisions:
    def test_identifier_matching_other_workspace_creates_new_with_fresh_id(
        self, source_workspace, target_workspace
    ):
        """A SPEC-OBJECT identifier that matches an Artifact in a DIFFERENT
        workspace must never be touched; import creates a new artifact with a
        fresh id instead, and reports the collision as a warning."""
        tenant = source_workspace["tenant"]
        req1 = source_workspace["req1"]
        original_parent_id = req1.artifact.parent_id

        # Hand-craft a minimal ReqIF doc whose SPEC-OBJECT identifier is
        # exactly req1's artifact id (which lives in source_workspace), but
        # import it into target_workspace.
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        result = _import(reqif_text, target_workspace.id, tenant.id)

        assert any("outside this workspace" in w for w in result.warnings)
        # req1's own row in source_workspace is untouched.
        req1.refresh_from_db()
        assert req1.artifact.parent_id == original_parent_id
        assert (
            Requirement.objects.filter(artifact__workspace=source_workspace["workspace"]).count()
            == 3
        )
        # A new copy was created in target_workspace with a different id.
        req1_copy = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        )
        assert req1_copy.artifact_id != req1.artifact_id


# ---------- Untrusted custom_fields in an imported file (#269 follow-up) ----


class TestReqifImportCustomFieldsGuard:
    """A ReqIF file is untrusted input; its custom fields go through the same
    guard as a request body.

    This import assigns ``artifact.custom_fields`` directly and calls
    ``save(update_fields=...)``, which never runs the model validators — so
    without the explicit ``validate_custom_fields`` call, an attacker-authored
    file could seed markup / ``javascript:`` payloads straight into the map,
    the exact surface that #290 made live for REST.
    """

    def test_spec_object_with_markup_in_custom_fields_is_failed(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        # Written straight onto the model: validators do not run on ``save``,
        # which is precisely how a hostile file's payload would arrive.
        artifact = source_workspace["req1"].artifact
        artifact.custom_fields = {"owner": "<img src=x onerror=alert(1)>"}
        artifact.save(update_fields=["custom_fields"])

        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        result = _import(reqif_text, target_workspace.id, tenant.id)

        # AUD-2026-09-071: a SPEC-OBJECT that cannot be imported is a failure
        # (not a skip) and makes the import unsuccessful.
        assert result.requirements.failed == 1
        assert result.requirements.skipped == 0
        assert result.success is False
        assert any(
            "custom_fields" in e["message"] for e in result.requirements.errors
        ), result.requirements.errors
        # The rest of the file still imports — a soft error, not a hard abort.
        assert result.needs.created == 2
        assert Requirement.objects.filter(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        ).count() == 0

    def test_ordinary_custom_fields_still_import(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        artifact = source_workspace["req1"].artifact
        artifact.custom_fields = {"owner": "alice", "sprint": 7}
        artifact.save(update_fields=["custom_fields"])

        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        result = _import(reqif_text, target_workspace.id, tenant.id)

        assert result.requirements.skipped == 0
        imported = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
        )
        assert imported.artifact.custom_fields == {"owner": "alice", "sprint": 7}


# ---------- AUD-2026-09-071: success semantics + savepoint (INT-01) ----------


class TestReqifImportPartialFailureContract:
    """Regression coverage for AUD-2026-09-071 (INT-01).

    ``success`` must reflect the real per-object outcome
    (``success ⇔ failed == 0``), partial success must stay transparent, and
    the per-object savepoint must actually rescue a SPEC-OBJECT whose first
    ``Artifact.objects.create`` hits a primary-key collision.
    """

    def test_one_invalid_object_makes_success_false_but_rest_imports(
        self, source_workspace, target_workspace
    ):
        """A single faulty object -> success=False + structured errors; the
        remaining objects stay imported (no total abort).

        This is the exact acceptance case of AUD-2026-09-071: the old code
        hard-coded ``success=True`` even though ``errors`` listed the object.
        """
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        # req3's title exceeds the 500-char soft limit -> per-object failure.
        long_title = "X" * 501
        mutated = reqif_text.replace(
            'THE-VALUE="Req Three"', f'THE-VALUE="{long_title}"', 1
        )
        assert mutated != reqif_text  # sanity: the mutation actually applied

        result = _import(mutated, target_workspace.id, tenant.id)

        assert result.success is False
        assert result.requirements.failed == 1
        assert result.requirements.skipped == 0
        error = result.requirements.errors[0]
        assert error["identifier"] == f"_{source_workspace['req3'].artifact_id}"
        assert "500" in error["message"]

        # v2 envelope (ADR-014 §1/§2): counts/items are first-class and the
        # partial success maps to 207.
        assert result.counts["failed"] == 1
        assert result.counts["succeeded"] >= 1
        assert result.http_status == 207
        failed_items = [i for i in result.items if i["status"] == "failed"]
        assert len(failed_items) == 1
        assert failed_items[0]["cause"]["code"] == "INVALID_VALUE"
        assert failed_items[0]["kind"] == "Requirement"

        # No total abort — the other objects (and relations) still import.
        assert result.needs.created == 2
        assert result.requirements.created == 2
        assert result.relations.created == 2
        assert (
            Requirement.objects.filter(
                artifact__workspace=target_workspace, artifact__reqif_uid="REQ-003"
            ).count()
            == 0
        )
        assert (
            Requirement.objects.filter(
                artifact__workspace=target_workspace, artifact__reqif_uid="REQ-001"
            ).count()
            == 1
        )
        assert (
            Requirement.objects.filter(
                artifact__workspace=target_workspace, artifact__reqif_uid="REQ-002"
            ).count()
            == 1
        )

    def test_clean_import_reports_success_and_succeeded_counts(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        result = _import(reqif_text, target_workspace.id, tenant.id)

        assert result.success is True
        assert result.requirements.failed == 0
        assert result.requirements.succeeded == 3

        body = result.to_dict()
        assert body["success"] is True
        assert body["contract"] == "v2"
        assert body["counts"] == {
            "succeeded": 7,
            "skipped": 0,
            "failed": 0,
            "total": 7,
        }
        assert body["idempotent_replay"] is False
        assert isinstance(body["request_id"], str) and body["request_id"]
        assert body["requirements"]["succeeded"] == 3
        assert body["requirements"]["failed"] == 0
        # Legacy additive keys stay during the deprecation window.
        assert body["needs"]["created"] == 2
        assert body["relations"]["created"] == 2
        assert result.http_status == 200

    def test_cross_tenant_pk_collision_is_recovered_and_reported(
        self, source_workspace, target_workspace
    ):
        """The defensive fresh-id fallback must actually run.

        An Artifact in another tenant whose id is invisible to the target
        tenant's scoped lookups forces a real primary-key collision on
        ``create``. The (fixed) nested savepoint rolls the failed INSERT back
        before the retry, so the object is recovered with a fresh id instead
        of being lost to an aborted transaction.
        """
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        other_tenant = Tenant.objects.create(
            name="Reqif-Import-Other-T", slug="reqif-import-other-t", is_active=True
        )
        set_request_tenant(other_tenant.id)
        try:
            other_ws = Workspace.objects.create(
                tenant=other_tenant, name="Other WS", preset={"name": "standard"}
            )
            collided_id = uuid.uuid4()
            Artifact.objects.create(
                id=collided_id,
                tenant=other_tenant,
                workspace=other_ws,
                artifact_type="Requirement",
            )
        finally:
            clear_request_tenant()

        req3_internal = f"_{source_workspace['req3'].artifact_id}"
        mutated = reqif_text.replace(req3_internal, f"_{collided_id}")
        assert mutated != reqif_text  # sanity: the mutation actually applied

        result = _import(mutated, target_workspace.id, tenant.id)

        # Recovered, not lost: no failure, the object is imported with a fresh
        # id, and the collision is surfaced as a warning.
        assert result.success is True
        assert result.requirements.failed == 0
        assert result.requirements.created == 3
        assert any("collided" in w for w in result.warnings), result.warnings
        assert not any(
            "internal error" in e["message"].lower()
            for e in result.requirements.errors
        ), result.requirements.errors

        recovered = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-003"
        )
        assert recovered.artifact_id != collided_id

        # The other tenant's artifact was never touched.
        assert Artifact.unscoped.filter(id=collided_id).count() == 1


# ---------- ADR-014 contract v2: envelope, 207/422 mapping, dedupe ----------


class TestReqifImportContractV2:
    """v2 result envelope + HTTP mapping (ADR-014 §1/§2)."""

    def test_parse_error_is_reqif_parse_error_subclass(self, target_workspace):
        tenant = target_workspace.tenant
        from application.reqif_import_service import ReqifParseError

        with pytest.raises(ReqifParseError):
            _import("<not-valid-reqif>><<<", target_workspace.id, tenant.id)
        # Backwards-compatible: existing except ValidationError callers still catch it.
        assert issubclass(ReqifParseError, ValidationError)

    def test_parse_failure_result_shape(self):
        from application.reqif_import_service import (
            ReqifEntityReport,
            ReqifImportResult,
        )

        result = ReqifImportResult.parse_failure(
            "broken", dry_run=False, request_id="req-1"
        )
        assert result.success is False
        assert result.counts == {"succeeded": 0, "skipped": 0, "failed": 1, "total": 1}
        assert result.http_status == 422
        item = result.items[0]
        assert item["status"] == "failed"
        assert item["cause"]["code"] == "PARSE_ERROR"
        assert result.to_dict()["contract"] == "v2"
        # Sanity: no synthetic entity report is mutated.
        assert ReqifEntityReport().failed == 0

    def test_skipped_only_is_success_and_200(self):
        """skipped counts neither as success nor as partial — 200, not 207/201."""
        from application.reqif_import_service import (
            ReqifEntityReport,
            ReqifImportResult,
        )

        skipped = ReqifEntityReport(skipped=3)
        result = ReqifImportResult(
            success=True,
            dry_run=False,
            needs=skipped,
            requirements=ReqifEntityReport(),
            relations=ReqifEntityReport(),
        )
        assert result.counts == {"succeeded": 0, "skipped": 3, "failed": 0, "total": 3}
        assert result.http_status == 200

    def test_total_object_failure_maps_to_422_and_items_not_empty(
        self, source_workspace, target_workspace
    ):
        """All objects fail -> success=False, items non-empty, http 422."""
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        mutated = reqif_text
        long_title = "X" * 501
        for title in ("Need One", "Need Two", "Req One", "Req Two", "Req Three"):
            mutated = mutated.replace(
                f'THE-VALUE="{title}"', f'THE-VALUE="{long_title}"'
            )
        assert mutated != reqif_text

        result = _import(mutated, target_workspace.id, tenant.id)

        assert result.success is False
        assert result.counts["failed"] == 5
        assert result.counts["succeeded"] == 0
        assert result.http_status == 422
        assert len(result.items) >= 5  # errors/items must never be empty here

    def test_divergent_reqif_identifier_content_updates_not_skips(
        self, source_workspace, target_workspace
    ):
        """ADR-014 §3: a match with changed content is an update, never a discard."""
        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        _import(reqif_text, target_workspace.id, tenant.id)

        # Re-import with one changed title -> that object is updated (succeeded).
        mutated = reqif_text.replace(
            'THE-VALUE="Req Three"', 'THE-VALUE="Req Three Updated"', 1
        )
        assert mutated != reqif_text
        result = _import(mutated, target_workspace.id, tenant.id)

        assert result.requirements.updated == 1
        assert result.requirements.skipped == 2
        assert result.success is True
        imported = Requirement.objects.get(
            artifact__workspace=target_workspace, artifact__reqif_uid="REQ-003"
        )
        assert imported.title == "Req Three Updated"


# ---------- #1242: re-import identity with an EMPTY external UID ----------


@pytest.fixture
def empty_uid_source_workspace():
    """Source workspace whose entities carry NO external ReqIF UID (issue #1242).

    The existing ``source_workspace`` fixture sets ``uid="NEED-001"`` etc., so
    the export carries a non-empty ATTR-UID and the identifier-based identity is
    never exercised — exactly the blind spot #1242 describes.

    ``bulk_create`` is deliberate, not a shortcut. Since G1.1 (#932/#1386) the
    ``pre_save`` receiver ``application.local_uid.assign_local_uid`` allocates a
    ``NEED-NNN``/``REQ-NNN`` on *every* ordinary ``save()``, so
    ``objects.create(uid=None)`` comes back carrying a uid. The exporter uses
    ``external_uid or need.uid or ""`` (``reqif_export_service``), so a
    signal-allocated local uid is written into ATTR-UID and the importer takes
    the ``reqif_uid`` match instead of the #1242 ``reqif_identifier`` fallback —
    the very path this fixture exists to reach. ``bulk_create`` sends no model
    signals, which is exactly the state of a row written before the receiver
    existed, or of a bulk-loaded one.
    """
    tenant = Tenant.objects.create(
        name="Reqif-1242-Src-T", slug="reqif-1242-src-t", is_active=True
    )
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="Reqif 1242 Src WS", preset={"name": "standard"}
        )
        need_art = Artifact.objects.create(
            tenant=tenant, workspace=workspace, artifact_type="StakeholderNeed"
        )
        StakeholderNeed.objects.bulk_create(
            [
                StakeholderNeed(
                    tenant=tenant,
                    artifact=need_art,
                    title="Needs No UID",
                    description="empty external uid",
                    category="functional",
                    uid=None,
                )
            ]
        )
        need = StakeholderNeed.unscoped.get(artifact=need_art)
        req_art = Artifact.objects.create(
            tenant=tenant,
            workspace=workspace,
            artifact_type="Requirement",
            parent=need_art,
        )
        Requirement.objects.bulk_create(
            [
                Requirement(
                    tenant=tenant,
                    workspace=workspace,
                    artifact=req_art,
                    title="Requires No UID",
                    description="empty external uid",
                    category="functional",
                    uid=None,
                )
            ]
        )
        req = Requirement.unscoped.get(artifact=req_art)
        # Guard the fixture's own premise: if bulk-loaded rows ever start
        # receiving uids too, this must fail loudly here instead of silently
        # turning the #1242 tests into reqif_uid-match tests again.
        assert need.uid is None, f"empty-uid fixture Need got uid={need.uid!r}"
        assert req.uid is None, f"empty-uid fixture Requirement got uid={req.uid!r}"
        link = TraceLink.objects.create(
            tenant=tenant, source=req_art, target=need_art, link_type="derives-from"
        )
        yield {
            "tenant": tenant,
            "workspace": workspace,
            "need": need,
            "req": req,
            "link": link,
        }
    finally:
        clear_request_tenant()


@pytest.fixture
def empty_uid_target_workspace(empty_uid_source_workspace):
    """A second, empty workspace in the SAME tenant as the empty-uid source."""
    tenant = empty_uid_source_workspace["tenant"]
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="Reqif 1242 Target WS", preset={"name": "standard"}
        )
        yield workspace
    finally:
        clear_request_tenant()


class TestReqifReimportIdentity1242:
    def test_reimport_with_empty_external_uid_is_idempotent(
        self, empty_uid_source_workspace, empty_uid_target_workspace
    ):
        """Issue #1242: cross-workspace ``_<uuid>`` + EMPTY ATTR-UID must dedupe.

        Without re-deriving ``foreign_identifier`` after the cross-workspace
        reset, the second import matched nothing and minted a second Need,
        Requirement *and* TraceLink.
        """
        tenant = empty_uid_source_workspace["tenant"]
        target = empty_uid_target_workspace
        reqif_text = _export(empty_uid_source_workspace["workspace"].id, tenant.id)

        # Blind-spot precondition: every SPEC-OBJECT carries an EMPTY ATTR-UID
        # (the fixture rows are uid-less, see ``empty_uid_source_workspace``),
        # so the importer cannot match on ``reqif_uid`` and must fall back to
        # the #1242 ``reqif_identifier`` identity.
        bundle = ReqIFParser.parse_from_string(reqif_text)
        spec_objects = bundle.core_content.req_if_content.spec_objects
        assert spec_objects
        assert all(
            not so.attribute_map["ATTR-UID"].value for so in spec_objects
        ), [so.attribute_map["ATTR-UID"].value for so in spec_objects]
        assert 'THE-VALUE="Needs No UID"' in reqif_text
        internal_identifier = f"_{empty_uid_source_workspace['need'].artifact.id}"
        assert f'IDENTIFIER="{internal_identifier}"' in reqif_text

        first = _import(reqif_text, target.id, tenant.id)
        assert first.success is True
        assert first.needs.created == 1
        assert first.requirements.created == 1
        assert first.relations.created == 1
        # The fallback really ran: the imported artifact kept the source's
        # ``_<uuid>`` as ``reqif_identifier`` and has no ``reqif_uid`` — that
        # pair is exactly what the second import matches, not a local uid.
        imported_need = StakeholderNeed.objects.get(artifact__workspace=target)
        assert imported_need.artifact.reqif_uid in (None, "")
        assert imported_need.artifact.reqif_identifier == internal_identifier

        second = _import(reqif_text, target.id, tenant.id)
        assert second.success is True
        assert second.needs.created == 0
        assert second.requirements.created == 0
        assert second.relations.created == 0
        # The relation is recognised as the same edge, not a fresh one.
        assert second.relations.updated == 1

        assert StakeholderNeed.objects.filter(artifact__workspace=target).count() == 1
        assert Requirement.objects.filter(artifact__workspace=target).count() == 1
        assert TraceLink.objects.filter(source__workspace=target).count() == 1

    def test_cross_workspace_identifier_is_persisted_as_reqif_identifier(
        self, empty_uid_source_workspace, empty_uid_target_workspace
    ):
        """#1242: the un-resolvable ``_<uuid>`` is persisted so it can be matched.

        The import into another workspace gets a fresh artifact id, but the
        source identifier has to survive on ``reqif_identifier`` — otherwise the
        next import has no identity to fall back on (empty ATTR-UID).
        """
        tenant = empty_uid_source_workspace["tenant"]
        target = empty_uid_target_workspace
        reqif_text = _export(empty_uid_source_workspace["workspace"].id, tenant.id)

        _import(reqif_text, target.id, tenant.id)

        imported_needs = list(
            StakeholderNeed.objects.filter(artifact__workspace=target)
        )
        assert len(imported_needs) == 1
        artifact = imported_needs[0].artifact
        expected = f"_{empty_uid_source_workspace['need'].artifact.id}"
        assert artifact.reqif_identifier == expected
        assert artifact.reqif_uid in (None, "")

    def test_external_relation_identity_is_persisted(
        self, empty_uid_source_workspace, empty_uid_target_workspace
    ):
        """#1242: the relation's ``_r-<uuid>`` is honoured, not discarded.

        A file whose source TraceLink no longer exists (the cross-database case)
        must create its edge *under the external relation id* the exporter
        derived from it — that is the identity a subsequent import matches on.
        """
        tenant = empty_uid_source_workspace["tenant"]
        target = empty_uid_target_workspace
        external_link_id = empty_uid_source_workspace["link"].id
        reqif_text = _export(empty_uid_source_workspace["workspace"].id, tenant.id)
        assert f'IDENTIFIER="_r-{external_link_id}"' in reqif_text

        # Simulate the file originating from another database: the source link
        # (and only it) is gone, so the external id is free to be reused.
        TraceLink.objects.filter(
            source__workspace=empty_uid_source_workspace["workspace"]
        ).delete()

        result = _import(reqif_text, target.id, tenant.id)

        assert result.relations.created == 1
        imported_link = TraceLink.objects.get(source__workspace=target)
        assert str(imported_link.id) == str(external_link_id)


class TestReqifFieldFidelityP3:
    """P3: exported Requirement attributes return to model columns, not custom_fields."""

    def test_tier_key_round_trips_into_requirement(self, source_workspace, target_workspace):
        from persistence.middleware import clear_request_tenant, set_request_tenant

        tenant = source_workspace["tenant"]
        set_request_tenant(tenant.id)
        try:
            req = source_workspace["req1"]
            req.tier_key = "V2"
            req.save(update_fields=["tier_key"])
        finally:
            clear_request_tenant()

        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        result = _import(reqif_text, target_workspace.id, tenant.id)

        assert result.success is True
        set_request_tenant(tenant.id)
        try:
            target = Requirement.objects.filter(
                artifact__workspace_id=target_workspace.id, title="Req One"
            ).first()
            assert target is not None
            assert target.tier_key == "V2"
            assert "ATTR-TIER-KEY" not in (target.artifact.custom_fields or {})
        finally:
            clear_request_tenant()


class TestReqifImportGuardAndErrorPins:
    """Gap pins for the size/count guards, broken XML and unknown link types."""

    def test_document_size_guard_boundary(
        self, source_workspace, target_workspace, monkeypatch
    ):
        from application.reqif_import_service import (
            ReqifImportService as Service,
            ReqifParseError,
            _MAX_DOCUMENT_CHARS,
        )

        tenant = source_workspace["tenant"]

        def _unexpected_parse(_reqif_text):
            raise AssertionError("_parse called despite oversized document")

        monkeypatch.setattr(Service, "_parse", staticmethod(_unexpected_parse))
        oversized = "x" * (_MAX_DOCUMENT_CHARS + 1)
        with pytest.raises(ValidationError, match="maximum size"):
            _import(oversized, target_workspace.id, tenant.id)

        def _sentinel_parse(_reqif_text):
            raise ReqifParseError("at-limit passed the size guard")

        monkeypatch.setattr(Service, "_parse", staticmethod(_sentinel_parse))
        at_limit = "x" * _MAX_DOCUMENT_CHARS
        with pytest.raises(ReqifParseError, match="at-limit passed the size guard"):
            _import(at_limit, target_workspace.id, tenant.id)

    def test_spec_object_count_guard_boundary(
        self, source_workspace, target_workspace, monkeypatch
    ):
        from application.reqif_import_service import (
            ReqifImportService as Service,
            _MAX_SPEC_OBJECTS,
        )

        tenant = source_workspace["tenant"]

        class _Content:
            def __init__(self, count):
                self.spec_objects = [
                    SimpleNamespace(
                        identifier=f"OBJ-{i}",
                        spec_object_type="ST-Unknown",
                    )
                    for i in range(count)
                ]
                self.specifications = []
                self.spec_relations = []
                self.spec_types = []

        def _fake_parse_for(count):
            bundle = SimpleNamespace(
                core_content=SimpleNamespace(req_if_content=_Content(count))
            )
            return lambda _text: bundle

        monkeypatch.setattr(
            Service,
            "_parse",
            staticmethod(_fake_parse_for(_MAX_SPEC_OBJECTS + 1)),
        )
        with pytest.raises(ValidationError, match=f"maximum of {_MAX_SPEC_OBJECTS}"):
            _import("<reqif/>", target_workspace.id, tenant.id)

        monkeypatch.setattr(
            Service,
            "_parse",
            staticmethod(_fake_parse_for(_MAX_SPEC_OBJECTS)),
        )
        result = _import("<reqif/>", target_workspace.id, tenant.id, dry_run=True)
        assert result.success is True
        assert result.needs.skipped == _MAX_SPEC_OBJECTS

    def test_broken_xml_syntax_raises_reqif_parse_error(
        self, source_workspace, target_workspace
    ):
        from application.reqif_import_service import ReqifParseError

        tenant = source_workspace["tenant"]
        broken = "<REQ-IF><CORE-CONTENT><REQ-IF-CONTENT>"
        with pytest.raises(ReqifParseError) as exc_info:
            _import(broken, target_workspace.id, tenant.id)

        message = str(exc_info.value)
        assert message == (
            "Malformed ReqIF document: the file is not a valid ReqIF 1.2 XML document."
        )
        assert broken not in message
        assert (
            StakeholderNeed.objects.filter(artifact__workspace=target_workspace).count()
            == 0
        )
        assert (
            Requirement.objects.filter(artifact__workspace=target_workspace).count()
            == 0
        )

    def test_unknown_relation_link_type_is_soft_error_skipped(
        self, source_workspace, target_workspace
    ):
        from application.reqif_import_service import CAUSE_UNKNOWN_TYPE

        tenant = source_workspace["tenant"]
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)
        mutated = reqif_text.replace(
            'LONG-NAME="derives-from"', 'LONG-NAME="no-such-link-type-xyz"', 1
        )
        assert mutated != reqif_text

        result = _import(mutated, target_workspace.id, tenant.id)

        assert result.relations.skipped >= 1
        assert result.relations.failed == 0
        assert any(
            item["status"] == "skipped"
            and item["cause"]["code"] == CAUSE_UNKNOWN_TYPE
            and "unknown link type" in item["cause"]["message"]
            for item in result.relations.items
        )
        assert result.relations.created == 1
        assert not TraceLink.objects.filter(
            source__workspace=target_workspace,
            link_type="no-such-link-type-xyz",
        ).exists()

    def test_resolve_link_type_unknown_raises_soft_error(self):
        from application.reqif_import_service import (
            CAUSE_UNKNOWN_TYPE,
            ReqifImportService as Service,
            _SoftError,
        )

        relation = SimpleNamespace(identifier="rel-1", relation_type_ref="SRT-bogus")
        with pytest.raises(_SoftError) as exc_info:
            Service._resolve_link_type(relation, {})
        assert exc_info.value.code == CAUSE_UNKNOWN_TYPE


class TestReqifRelationIdentityDoesNotHideChangesH229:
    """H-229: the external relation identity must not short-circuit a changed edge."""

    def test_changed_relation_under_the_same_identity_is_refreshed(
        self, source_workspace, target_workspace
    ):
        tenant = source_workspace["tenant"]
        link_id = source_workspace["satisfies_link"].id
        reqif_text = _export(source_workspace["workspace"].id, tenant.id)

        # Free the external identity, then import: the edge is stored under it.
        TraceLink.objects.filter(id=link_id).delete()
        _import(reqif_text, target_workspace.id, tenant.id)
        imported = TraceLink.objects.get(id=link_id)
        assert imported.link_type == "derives-from"

        # Same identity, different content: the relation was re-typed.
        imported.link_type = "verifies"
        imported.save(update_fields=["link_type"])

        _import(reqif_text, target_workspace.id, tenant.id)

        imported.refresh_from_db()
        assert imported.link_type == "derives-from"
        assert TraceLink.objects.filter(source__workspace=target_workspace).count() == 2
