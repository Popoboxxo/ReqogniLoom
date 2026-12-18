"""Interview protocol configuration — spec §3.1."""
from __future__ import annotations

import uuid

import pytest

from application.base import NotFoundError, ValidationError
from application.interview_protocol import (
    ARTIFACT_TYPE_ALIASES,
    IN_SCOPE_ARTIFACT_TYPES,
    INTERVIEW_PROTOCOL_DEFAULTS,
    OUT_OF_SCOPE_ARTIFACT_TYPES,
    ProtocolValidationError,
    artifact_type_key,
    get_protocol,
    normalize_artifact_type,
    parse_protocol_yaml,
)
from auth_tenancy.context import AuthContext, AuthMethod
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import PromptTemplate, Tenant, User, Workspace

VALID_YAML = """\
phases:
  - name: elicitation
    required_fields:
      - name: title
        type: text
      - name: rationale
        type: textarea
    prompt_fragment: "Ask for the requirement's title and rationale."
  - name: approval
    prompt_fragment: "Present the drafted requirement for approval."
  - name: formalization
    prompt_fragment: "Confirm and formalize."
"""


class TestParseProtocolYaml:
    def test_parses_phases_and_fields(self):
        protocol = parse_protocol_yaml(VALID_YAML)

        assert [p.name for p in protocol.phases] == ["elicitation", "approval", "formalization"]
        elicitation = protocol.phases[0]
        assert [f.name for f in elicitation.required_fields] == ["title", "rationale"]
        assert elicitation.required_fields[1].type == "textarea"

    def test_field_type_defaults_to_text(self):
        protocol = parse_protocol_yaml(
            "phases:\n"
            "  - name: elicitation\n"
            "    required_fields:\n"
            "      - name: title\n"
            "    prompt_fragment: 'x'\n"
        )
        assert protocol.phases[0].required_fields[0].type == "text"

    def test_rejects_malformed_yaml(self):
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml("not: [valid, yaml: structure")

    def test_rejects_missing_phases_key(self):
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml("phase_list: []\n")

    def test_rejects_empty_phases_list(self):
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml("phases: []\n")

    def test_rejects_null_phases(self):
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml("phases:\n")

    def test_rejects_enum_field_without_choices(self):
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml(
                "phases:\n"
                "  - name: elicitation\n"
                "    required_fields:\n"
                "      - name: element_type\n"
                "        type: enum\n"
                "    prompt_fragment: 'x'\n"
            )


class TestInterviewProtocolDefaults:
    @pytest.mark.parametrize(
        "artifact_type",
        [
            "Requirement", "ArchitectureElement", "StakeholderNeed", "Risk",
            "TestCase", "Adr", "Issue", "Goal",
        ],
    )
    def test_every_in_scope_artifact_type_has_a_default(self, artifact_type):
        name = f"interview.protocol.{artifact_type}"
        assert name in INTERVIEW_PROTOCOL_DEFAULTS
        # Must itself be valid YAML per the parser above -- a broken factory
        # default would silently break interview.start for every workspace
        # that never overrides it.
        parse_protocol_yaml(INTERVIEW_PROTOCOL_DEFAULTS[name])

    def test_main_goal_has_no_default(self):
        assert "interview.protocol.MainGoal" not in INTERVIEW_PROTOCOL_DEFAULTS

    def test_risk_default_protocol_elicits_probability_and_impact(self):
        """RiskService.create_risk has no default for probability/impact, so
        the protocol must collect them or formalize() can never succeed for a
        Risk interview."""
        config = parse_protocol_yaml(INTERVIEW_PROTOCOL_DEFAULTS["interview.protocol.Risk"])
        elicitation = config.phases[0]
        by_name = {f.name: f for f in elicitation.required_fields}
        assert "title" in by_name
        assert by_name["probability"].type == "enum"
        assert by_name["probability"].choices == ["low", "medium", "high"]
        assert by_name["impact"].type == "enum"
        assert by_name["impact"].choices == ["low", "medium", "high"]

    def test_requirement_default_protocol_elicits_the_se_fields(self):
        """#272: the factory default used to leave every interviewed
        Requirement with an empty SE tail (no acceptance criteria, no
        verification method). The tier-2 twin lives in
        bootstrap_attribute_definitions.PER_ITEM_TYPE_AI_ELICIT_FIELDS."""
        config = parse_protocol_yaml(
            INTERVIEW_PROTOCOL_DEFAULTS["interview.protocol.Requirement"]
        )
        by_name = {f.name: f for f in config.phases[0].required_fields}
        assert list(by_name) == [
            "title",
            "rationale",
            "acceptance_criteria",
            "verification_method",
        ]
        assert by_name["acceptance_criteria"].type == "textarea"
        assert by_name["verification_method"].type == "enum"
        assert by_name["verification_method"].choices == [
            "Test", "Review", "Analysis", "Inspection", "Demonstration",
        ]

    def test_requirement_default_protocol_marks_se_preferences_optional(self):
        """H-156: the SE elicitation *preferences* are declared in the
        protocol so the interview asks for them, but they must carry
        ``required: false`` -- otherwise they gate formalize() exactly like
        a field the artifact is invalid without."""
        config = parse_protocol_yaml(
            INTERVIEW_PROTOCOL_DEFAULTS["interview.protocol.Requirement"]
        )
        by_name = {f.name: f for f in config.phases[0].required_fields}
        assert by_name["title"].required is True
        assert by_name["rationale"].required is True
        assert by_name["acceptance_criteria"].required is False
        assert by_name["verification_method"].required is False

    def test_other_defaults_keep_the_two_field_shape(self):
        """Requirement and Risk are the only types with extra fields; adding
        them everywhere would make every other interview longer for no
        reason."""
        for artifact_type in ("Issue", "Goal", "TestCase", "ArchitectureElement"):
            config = parse_protocol_yaml(
                INTERVIEW_PROTOCOL_DEFAULTS[f"interview.protocol.{artifact_type}"]
            )
            names = [f.name for f in config.phases[0].required_fields]
            assert names == ["title", "rationale"], artifact_type


@pytest.fixture
def protocol_test_ctx(db):
    """Tenant + workspace + AuthContext for get_protocol tests."""
    tenant = Tenant.objects.create(name="Protocol Test", is_active=True)
    set_request_tenant(tenant.id)
    workspace = Workspace.objects.create(
        tenant=tenant, name="Test Workspace"
    )
    user = User.objects.create(
        username="protocoluser", email="protocol@t.test", tenant=tenant
    )
    ctx = AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=("editor",),
        auth_method=AuthMethod.API_KEY,
        api_key_id=None,
    )
    try:
        yield ctx, tenant, workspace
    finally:
        clear_request_tenant()


class TestGetProtocol:
    """Tests for the 3-level resolution chain in get_protocol."""

    def test_falls_back_to_factory_default_when_no_row_exists(self, protocol_test_ctx):
        """No PromptTemplate row → falls back to INTERVIEW_PROTOCOL_DEFAULTS."""
        ctx, tenant, workspace = protocol_test_ctx

        protocol = get_protocol(ctx, "Requirement", workspace.id)

        # Should resolve to factory default
        assert len(protocol.phases) == 3
        assert protocol.phases[0].name == "elicitation"
        # #272: Requirement's factory default elicits its SE fields too.
        assert [f.name for f in protocol.phases[0].required_fields] == [
            "title",
            "rationale",
            "acceptance_criteria",
            "verification_method",
        ]

    def test_tenant_global_row_overrides_factory_default(self, protocol_test_ctx):
        """Tenant-global PromptTemplate row (workspace_id=None) wins over factory default."""
        ctx, tenant, workspace = protocol_test_ctx

        # Create a tenant-global override
        tenant_global_content = (
            "phases:\n"
            "  - name: custom_phase\n"
            "    prompt_fragment: 'Custom tenant-global protocol'\n"
        )
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content=tenant_global_content,
            version=1,
            is_active=True,
            workspace_id=None,  # Tenant-global scope
        )

        protocol = get_protocol(ctx, "Requirement", workspace.id)

        # Should use the tenant-global row, not factory default
        assert len(protocol.phases) == 1
        assert protocol.phases[0].name == "custom_phase"

    def test_workspace_scoped_row_wins_over_all(self, protocol_test_ctx):
        """Workspace-scoped row wins over both tenant-global and factory default."""
        ctx, tenant, workspace = protocol_test_ctx

        # Create tenant-global override
        tenant_global_content = (
            "phases:\n"
            "  - name: tenant_phase\n"
            "    prompt_fragment: 'Tenant-global protocol'\n"
        )
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content=tenant_global_content,
            version=1,
            is_active=True,
            workspace_id=None,
        )

        # Create workspace-scoped override
        workspace_content = (
            "phases:\n"
            "  - name: workspace_phase\n"
            "    prompt_fragment: 'Workspace-specific protocol'\n"
        )
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content=workspace_content,
            version=2,
            is_active=True,
            workspace_id=workspace.id,  # Workspace-specific scope
        )

        protocol = get_protocol(ctx, "Requirement", workspace.id)

        # Should use the workspace-scoped row
        assert len(protocol.phases) == 1
        assert protocol.phases[0].name == "workspace_phase"

    def test_unknown_artifact_type_with_no_factory_default_raises_error(self, protocol_test_ctx):
        """Unknown artifact_type with no row and no factory default raises ProtocolValidationError."""
        ctx, tenant, workspace = protocol_test_ctx

        with pytest.raises(ProtocolValidationError) as exc_info:
            get_protocol(ctx, "UnknownArtifactType", workspace.id)

        assert "UnknownArtifactType" in str(exc_info.value)

    def test_invalid_yaml_in_db_row_raises_validation_error(self, protocol_test_ctx):
        """Even if a row exists, invalid YAML content raises ProtocolValidationError."""
        ctx, tenant, workspace = protocol_test_ctx

        # Create a row with invalid YAML
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content="phases: [1, 2, 3]",  # Invalid: list items must be dicts
            version=1,
            is_active=True,
            workspace_id=workspace.id,
        )

        # Even though the row exists, parsing should fail
        with pytest.raises(ProtocolValidationError):
            get_protocol(ctx, "Requirement", workspace.id)

    def test_tenant_global_used_when_workspace_id_is_none(self, protocol_test_ctx):
        """When workspace_id=None is passed, only tenant-global + factory default are checked."""
        ctx, tenant, workspace = protocol_test_ctx

        # Create tenant-global override
        tenant_global_content = (
            "phases:\n"
            "  - name: tenant_only_phase\n"
            "    prompt_fragment: 'Only accessible when workspace_id=None'\n"
        )
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content=tenant_global_content,
            version=1,
            is_active=True,
            workspace_id=None,
        )

        # Create workspace-scoped row (should be ignored when workspace_id=None)
        workspace_content = (
            "phases:\n"
            "  - name: workspace_phase\n"
            "    prompt_fragment: 'Should not be used'\n"
        )
        PromptTemplate.objects.create(
            tenant=tenant,
            name="interview.protocol.Requirement",
            content=workspace_content,
            version=2,
            is_active=True,
            workspace_id=workspace.id,
        )

        # Query with workspace_id=None
        protocol = get_protocol(ctx, "Requirement", None)

        # Should use tenant-global, not workspace-scoped
        assert protocol.phases[0].name == "tenant_only_phase"

    def test_malformed_workspace_id_raises_not_found_not_500(self, protocol_test_ctx):
        """I-2: get_active_template()'s UUIDField filter used to see a
        malformed id raw and crash with an unhandled Django ValidationError
        (500) instead of the 404 issue #271 established for every other
        "bad workspace id" case -- proven here against the real tier-1 path,
        before tier 2 (_workspace_preset) ever gets a chance to run.
        """
        ctx, tenant, workspace = protocol_test_ctx

        with pytest.raises(NotFoundError):
            get_protocol(ctx, "Requirement", "not-a-uuid")

    def test_nonexistent_workspace_id_raises_not_found(self, protocol_test_ctx):
        """I-1: _workspace_preset raises AttributeDefinitionNotFound for a
        nonexistent workspace too (not just 'not yet bootstrapped'); a
        nonexistent workspace should 404 like every other artifact lookup
        instead of silently degrading to the factory-default protocol.
        """
        ctx, tenant, workspace = protocol_test_ctx

        with pytest.raises(NotFoundError):
            get_protocol(ctx, "Requirement", uuid.uuid4())


class TestParseProtocolYamlEdgeCases:
    """Additional edge case tests for parse_protocol_yaml."""

    def test_rejects_list_items_that_are_not_dicts(self):
        """Non-dict list items (e.g., integers) should raise ProtocolValidationError."""
        malformed_yaml = "phases: [1, 2, 3]\n"
        with pytest.raises(ProtocolValidationError):
            parse_protocol_yaml(malformed_yaml)


class TestNormalizeArtifactType:
    """#1611 — client-supplied ``artifact_type`` is resolved to the canonical name.

    The REST body field used to be a bare ``CharField`` compared against the
    exact PascalCase tuple, so ``requirement``/``need`` were refused as if they
    were unknown artifact types. The normaliser is the single resolution point
    shared by the REST facade and the MCP ``interview.start`` tool.
    """

    def test_every_canonical_type_round_trips(self):
        for artifact_type in IN_SCOPE_ARTIFACT_TYPES:
            assert normalize_artifact_type(artifact_type) == artifact_type

    @pytest.mark.parametrize(
        ("sent", "canonical"),
        [
            ("requirement", "Requirement"),
            ("REQUIREMENT", "Requirement"),
            ("req", "Requirement"),
            ("need", "StakeholderNeed"),
            ("needs", "StakeholderNeed"),
            ("stakeholder_need", "StakeholderNeed"),
            ("stakeholderneed", "StakeholderNeed"),
            ("architecture_element", "ArchitectureElement"),
            ("architecture-element", "ArchitectureElement"),
            ("arch", "ArchitectureElement"),
            ("risk", "Risk"),
            ("test", "TestCase"),
            ("testcase", "TestCase"),
            ("test_case", "TestCase"),
            ("adr", "Adr"),
            ("issue", "Issue"),
            ("goal", "Goal"),
            ("main_goal", "MainGoal"),
        ],
    )
    def test_aliases_and_case_variants_resolve(self, sent, canonical):
        assert normalize_artifact_type(sent) == canonical

    def test_missing_value_stays_missing(self):
        assert normalize_artifact_type(None) is None
        # An empty string keeps the pre-#1611 "not supplied" semantics so the
        # shape gate can still answer "artifact_type is required".
        assert normalize_artifact_type("") == ""

    def test_unknown_value_raises_with_allowed_values(self):
        with pytest.raises(ValidationError) as exc_info:
            normalize_artifact_type("unknown")

        exc = exc_info.value
        assert "allowed values" in str(exc).lower()
        assert exc.details == [
            {"field": "artifact_type", "allowed_values": list(IN_SCOPE_ARTIFACT_TYPES)}
        ]

    def test_non_string_value_is_refused_not_coerced(self):
        with pytest.raises(ValidationError):
            normalize_artifact_type({"type": "Requirement"})  # type: ignore[arg-type]

    def test_alias_table_covers_every_canonical_type(self):
        """Drift guard: a new canonical type must get an alias entry."""
        for artifact_type in (*IN_SCOPE_ARTIFACT_TYPES, *OUT_OF_SCOPE_ARTIFACT_TYPES):
            assert artifact_type_key(artifact_type) in ARTIFACT_TYPE_ALIASES
            assert ARTIFACT_TYPE_ALIASES[artifact_type_key(artifact_type)] == artifact_type


def test_default_protocol_extras_are_required_in_the_field_contract():
    """The single-mode factory extras must be a subset of the contract.

    ``_EXTRA_REQUIRED_FIELDS`` predates ``artifact_field_contract``; keeping it
    as a second *independent* required list is exactly the drift the contract
    exists to prevent. This guard proves every name it asks for is REQUIRED by
    the create signature, so the static fallback cannot invent a requirement.
    """
    import re

    from application.attribute_contract_service import artifact_field_contract
    from application.interview_protocol import _EXTRA_REQUIRED_FIELDS

    for artifact_type, yaml_text in _EXTRA_REQUIRED_FIELDS.items():
        names = set(re.findall(r"-\s*name:\s*([A-Za-z_][A-Za-z0-9_]*)", yaml_text))
        required = {
            field["name"]
            for field in artifact_field_contract(
                None, None, artifact_type, include_definition=False
            )
            if field["required"]
        }
        assert names <= required, (
            f"{artifact_type}: {sorted(names - required)} are not required by the "
            "create signature"
        )
