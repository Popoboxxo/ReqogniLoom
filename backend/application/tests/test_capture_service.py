"""``suggestion.capture`` + the create/update adapters (ADR-032, plan P2/P3).

These tests drive the real Layer-2 service against the database and pin the
contract the REST and MCP transports rely on:

* the workspace switch is the first decisive gate — off means **no model call**;
* secrets are redacted before storage and before the prompt, and the raw text
  is never persisted;
* the rule filter drops commands/short messages without spending a call;
* idempotency and the recently-rejected window suppress repeats;
* a create suggestion, once accepted by a human, produces a real artifact
  through the production ``create_X()`` path and keeps its capture provenance;
* an update suggestion, once accepted, changes the target and bumps its
  version; a stale ``base_version`` is a conflict and overwrites nothing;
* an agent key can never accept (ADR-019 Zusage 7(c)).

The model is replaced by a scripted fake provider: these tests are about the
server's contract, not about model quality.
"""
from __future__ import annotations

import pytest

from application.base import ProducerContextRequiredError, ValidationError
from application.capture_update import CaptureConflictError
from application.capture_errors import (
    CaptureDisabledError,
    CaptureTextTooLongError,
    WorkspaceForbiddenError,
)
from application.capture_service import (
    CAPTURE_CLIENTS,
    CAPTURE_MAX_TEXT_LENGTH,
    CaptureService,
)
from application.requirement_service import RequirementService
from application.suggestion_service import SuggestionService
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import (
    ROLE_ADMIN,
    ApiKey,
    PreferenceValue,
    UserRole,
)
from link_types.workspace_store import provision_workspace_link_types
from persistence.models import Requirement, Suggestion, Tenant, User, Workspace
from persistence.tenancy import TenantContext

_LONG_ENOUGH = (
    "Das System muss eine eingehende Anfrage innerhalb von zwei Sekunden "
    "beantworten und bei Zeitüberschreitung einen Fehler melden."
)


class _FakeProvider:
    """Scripted stand-in for a configured LLM provider."""

    PROVIDER_NAME = "fake-capture"

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, purpose: str = "", timeout=None) -> str:  # noqa: ARG002
        self.prompts.append(prompt)
        return self.answer


def _requirement_answer(title: str, description: str) -> str:
    """A well-formed capture answer with one Requirement proposal."""
    return (
        "```json\n"
        '[{"operation": "create", "type": "Requirement", '
        f'"fields": {{"title": "{title}", "description": "{description}"}}, '
        '"rationale": "stated requirement"}]\n'
        "```"
    )


@pytest.fixture
def env(db):
    """Tenant + workspace + admin owner + a relay key that holds ``capture``."""
    tenant = Tenant.objects.create(name="t-capture", slug="t-capture")
    TenantContext.set_tenant(tenant.id)
    try:
        owner = User.objects.create(
            tenant=tenant, username="cap-owner", email="cap@example.com"
        )
        workspace = Workspace.objects.create(tenant=tenant, name="ws")
        provision_workspace_link_types(
            workspace_id=workspace.id, tenant_id=tenant.id
        )
        UserRole.objects.create(
            tenant=tenant, user=owner, workspace=workspace, role=ROLE_ADMIN
        )
        key = ApiKey.objects.create(
            tenant=tenant,
            user=owner,
            name="relay",
            key_hash="sha256p1:capture",
            principal_type="agent",
            agent_label="Relay",
            workspace_ids=[str(workspace.id)],
            capture_enabled=True,
        )
        PreferenceValue.objects.create(
            tenant=tenant,
            scope="workspace",
            workspace=workspace,
            key="capture.enabled",
            value=True,
        )

        capture_ctx = AuthContext(
            user_id=owner.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method=AuthMethod.API_KEY,
            api_key_id=key.id,
            actor_type="agent",
            agent_label="Relay",
            scope="write",
        )
        # A human bearer session: decides suggestions, never captures.
        human_ctx = AuthContext(
            user_id=owner.id,
            tenant_id=tenant.id,
            active_roles=("admin",),
            auth_method=AuthMethod.BEARER_TOKEN,
        )

        yield {
            "tenant": tenant,
            "owner": owner,
            "workspace": workspace,
            "key": key,
            "capture_ctx": capture_ctx,
            "human_ctx": human_ctx,
        }
    finally:
        TenantContext.clear_tenant()


def _use_provider(monkeypatch, answer: str) -> _FakeProvider:
    """Route ``CaptureService``'s provider resolution to a scripted fake."""
    provider = _FakeProvider(answer)
    monkeypatch.setattr(
        "application.llm_provider_resolution.resolve_provider",
        lambda: (provider, provider.PROVIDER_NAME, None),
    )
    return provider


def _capture(env, *, text: str = _LONG_ENOUGH, client: str = "claude-code", **kwargs):
    return CaptureService().capture(
        env["capture_ctx"],
        workspace_id=env["workspace"].id,
        text=text,
        client=client,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Gates: switch, credential, length
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_switch_off_returns_capture_disabled_without_a_model_call(env, monkeypatch):
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))
    PreferenceValue.objects.filter(key="capture.enabled").delete()

    with pytest.raises(CaptureDisabledError):
        _capture(env)

    # The decisive property (spec S6/A7): no model call happened.
    assert provider.prompts == []


@pytest.mark.django_db
def test_missing_capture_right_is_producer_context_required(env, monkeypatch):
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))
    env["key"].capture_enabled = False
    env["key"].save(update_fields=["capture_enabled"])

    with pytest.raises(ProducerContextRequiredError):
        _capture(env)

    assert provider.prompts == []


@pytest.mark.django_db
def test_workspace_without_a_role_is_forbidden(env):
    other = Workspace.objects.create(tenant=env["tenant"], name="not-mine")

    with pytest.raises(WorkspaceForbiddenError):
        CaptureService().capture(
            env["capture_ctx"],
            workspace_id=other.id,
            text=_LONG_ENOUGH,
            client="claude-code",
        )


@pytest.mark.django_db
def test_text_over_the_limit_is_rejected(env):
    with pytest.raises(CaptureTextTooLongError) as excinfo:
        _capture(env, text="x" * (CAPTURE_MAX_TEXT_LENGTH + 1))

    assert excinfo.value.details["limit"] == CAPTURE_MAX_TEXT_LENGTH


@pytest.mark.django_db
def test_overlong_session_id_is_rejected(env):
    """A column-width violation is a request defect, never a database error."""
    from application.base import ValidationError as ServiceValidationError

    with pytest.raises(ServiceValidationError):
        _capture(env, source_session="x" * 256)


# ---------------------------------------------------------------------------
# Client labels (plan P2.1; SPEC-android-capture-app §4.2 change A1)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("client", ["android", "android_auto"])
def test_native_client_labels_are_accepted(env, monkeypatch, client):
    """The native phone/car surfaces are valid provenance labels.

    The label is provenance only: it must not change the gates, so a capture
    with it takes the same path as ``claude-code`` and creates a suggestion.
    """
    _use_provider(monkeypatch, _requirement_answer("Android", "Vom Telefon."))

    result = _capture(env, client=client)

    assert result["created"], result


@pytest.mark.django_db
def test_unknown_client_is_a_validation_error_naming_the_allowed_labels(env, monkeypatch):
    """A typo stays a request defect and costs no model call."""
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    with pytest.raises(ValidationError) as excinfo:
        _capture(env, client="ios")

    message = str(excinfo.value)
    assert "android_auto" in message
    assert "claude-code" in message
    assert provider.prompts == []


# ---------------------------------------------------------------------------
# Redaction + filter
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_secret_is_redacted_before_storage_and_before_the_prompt(env, monkeypatch):
    transcript = _requirement_answer(
        "Anfragefrist", "Der Dienst antwortet innerhalb von zwei Sekunden."
    )
    provider = _use_provider(monkeypatch, transcript)

    result = _capture(
        env,
        text=(
            "Bitte nimm auf: " + _LONG_ENOUGH + " Der Key ist "
            "reqlo_abcdef123456 und darf nie gespeichert werden."
        ),
    )

    assert result["created"], "the requirement should have been proposed"
    suggestion = Suggestion.objects.get(id=result["created"][0])
    assert "reqlo_abcdef123456" not in suggestion.source_excerpt
    assert "[REDACTED_API_KEY]" in suggestion.source_excerpt
    # The prompt must not carry the credential either.
    assert provider.prompts
    assert "reqlo_abcdef123456" not in provider.prompts[0]


@pytest.mark.django_db
def test_mostly_secret_message_is_dropped(env, monkeypatch):
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    # Two long credentials: the redacted share clearly exceeds half the message,
    # which is what "überwiegend geschwärzt" means operationally.
    result = _capture(
        env,
        text="reqlo_" + "a" * 60 + " reqlo_" + "b" * 60,
    )

    assert result["created"] == []
    assert result["skipped"]["redacted"] == 1
    assert provider.prompts == []


@pytest.mark.parametrize(
    "secret",
    [
        # The two shapes this project's own providers issue — the original
        # pattern missed both because of the internal hyphens.
        "sk-ant-api03-AbCdEfGh1234567890abcdefghij",
        "sk-proj-AbCdEfGh1234567890abcdefghij",
        "sk-AbCdEfGh1234567890",
        # Labelled assignments (Azure account key, plain password).
        "AccountKey=0123456789abcdef0123456789abcdef",
        "password=hunter2supersecret",
        # Already-covered shapes, pinned so a rewrite cannot drop them.
        "reqlo_abcdef123456",
        "ghp_abcdefghijklmnopqrstuvwxyz",
        "Bearer abcdefghijklmnopqrstu",
    ],
)
def test_redaction_recognises_provider_and_assignment_shapes(secret):
    """Every credential shape a user plausibly pastes is removed (D5 / S8)."""
    from application.capture_redaction import redact

    result = redact(f"Der Wert ist {secret} und darf nicht raus.")

    assert result.found, secret
    assert secret not in result.text


def test_ordinary_prose_with_a_short_key_value_pair_is_not_redacted():
    """Over-redaction is bounded: ``key: value`` in prose stays readable."""
    from application.capture_redaction import redact

    result = redact("Die wichtigste Kennzahl: key: value")

    assert not result.found


@pytest.mark.django_db
def test_command_and_short_messages_are_filtered_without_a_model_call(env, monkeypatch):
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    command = _capture(env, text="/status")
    short = _capture(env, text="ok danke")

    assert command["skipped"]["filtered"] == 1
    assert short["skipped"]["filtered"] == 1
    assert provider.prompts == []


@pytest.mark.django_db
def test_code_or_log_paste_is_filtered(env, monkeypatch):
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))
    paste = "\n".join(
        [
            "2026-11-27T10:00:01 INFO starting worker",
            "2026-11-27T10:00:02 ERROR connection refused",
            "    at handler.py:42",
            "    return self.run()",
            "2026-11-27T10:00:03 INFO retrying",
            "2026-11-27T10:00:04 ERROR gave up",
        ]
    )

    result = _capture(env, text=paste)

    assert result["skipped"]["filtered"] == 1
    assert provider.prompts == []


# ---------------------------------------------------------------------------
# Dedup
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_second_capture_of_the_same_message_is_a_duplicate(env, monkeypatch):
    _use_provider(monkeypatch, _requirement_answer("Antwortzeit", "Zwei Sekunden."))

    first = _capture(env)
    second = _capture(env)

    assert len(first["created"]) == 1
    assert second["created"] == []
    assert second["skipped"]["duplicate"] == 1
    assert Suggestion.objects.count() == 1


@pytest.mark.django_db
def test_idempotency_constraint_race_is_reported_as_a_duplicate(env, monkeypatch):
    """The read-then-write window: the DB constraint must answer ``duplicate``.

    Two concurrent captures of the same message both pass the pre-check; the
    partial unique constraint then fires on the loser. That is the duplicate the
    contract promises — a 500 here would make a retried capture unrecoverable.
    """
    from django.db import IntegrityError

    from application.suggestion_service import SuggestionService

    _use_provider(monkeypatch, _requirement_answer("Wettlauf", "Zwei Prozesse."))

    def _raise_constraint(*args, **kwargs):
        raise IntegrityError(
            "duplicate key value violates unique constraint "
            '"uq_suggestion_workspace_idempotency_key"'
        )

    monkeypatch.setattr(SuggestionService, "create", _raise_constraint)

    result = _capture(env)

    assert result["created"] == []
    assert result["skipped"]["duplicate"] == 1


# ---------------------------------------------------------------------------
# Create suggestion -> artifact with provenance
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_accepted_create_suggestion_creates_the_artifact_with_provenance(
    env, monkeypatch
):
    _use_provider(
        monkeypatch,
        _requirement_answer(
            "Antwortzeit der API",
            "Das System antwortet innerhalb von zwei Sekunden.",
        ),
    )

    result = _capture(env, source_session="sess-42", message_id="m-7")
    assert len(result["created"]) == 1
    suggestion_id = result["created"][0]

    accepted = SuggestionService().accept(suggestion_id, env["human_ctx"])

    assert accepted["status"] == "accepted"
    requirement = Requirement.objects.get(
        workspace_id=env["workspace"].id, title="Antwortzeit der API"
    )
    # Provenance: the receipt names the created artifact and the client session.
    stored = Suggestion.objects.get(id=suggestion_id)
    assert stored.client == "claude-code"
    assert stored.source_session == "sess-42"
    assert stored.source_hash  # a hash, not the text
    # ``target_item_id`` is the ENTITY id (one meaning for the column); the
    # backing Artifact id is recorded explicitly in the payload.
    assert str(stored.target_item_id) == str(requirement.id)
    assert stored.payload["accepted_artifact_id"] == str(requirement.artifact_id)


@pytest.mark.django_db
def test_agent_may_not_accept_a_capture_suggestion(env, monkeypatch):
    from application.trace_link_service import AgentSelfConfirmError

    _use_provider(monkeypatch, _requirement_answer("Bot title", "Bot description"))
    result = _capture(env)

    with pytest.raises(AgentSelfConfirmError):
        SuggestionService().accept(result["created"][0], env["capture_ctx"])

    assert Suggestion.objects.get(id=result["created"][0]).status == "open"


@pytest.mark.django_db
def test_user_api_key_may_accept_a_capture_suggestion(env, monkeypatch):
    """ADR-032 decision (a): the *user* key is the one that accepts.

    The agent ban is on the principal, not on every ``reqlo_*`` key. Blocking
    any ``api_key_id`` would make the chat-side review flow (``suggestion.list``
    + ``suggestion.accept`` over MCP with the user key) impossible.
    """
    _use_provider(monkeypatch, _requirement_answer("Human key title", "Human key body"))
    result = _capture(env)

    user_key = ApiKey.objects.create(
        tenant=env["tenant"],
        user=env["owner"],
        name="review",
        key_hash="sha256p1:review-user",
        principal_type="user",
        workspace_ids=[str(env["workspace"].id)],
    )
    user_key_ctx = AuthContext(
        user_id=env["owner"].id,
        tenant_id=env["tenant"].id,
        active_roles=("admin",),
        auth_method=AuthMethod.API_KEY,
        api_key_id=user_key.id,
        actor_type="user",
        scope="write",
    )

    accepted = SuggestionService().accept(result["created"][0], user_key_ctx)

    assert accepted["status"] == "accepted"
    assert Requirement.objects.filter(
        workspace_id=env["workspace"].id, title="Human key title"
    ).exists()


# ---------------------------------------------------------------------------
# Update suggestion -> target changed, stale version conflicts
# ---------------------------------------------------------------------------


def _existing_requirement(env) -> Requirement:
    return RequirementService().create_requirement(
        workspace_id=env["workspace"].id,
        title="Bestehende Anforderung",
        ctx=env["human_ctx"],
        description="Erste Fassung.",
    )


def _update_suggestion(env, requirement: Requirement, *, base_version: int | None):
    return SuggestionService().create(
        kind=Suggestion.Kind.ARTIFACT_UPDATE,
        ctx=env["capture_ctx"],
        workspace_id=env["workspace"].id,
        payload={
            "artifact_type": "Requirement",
            "fields": {"description": "Erweiterte Fassung mit Kriterium."},
            "target_artifact_id": str(requirement.id),
            "base_version": base_version,
            "rationale": "Die Nachricht erweitert die Anforderung.",
        },
        producer="suggestion.capture",
        capture=True,
        capture_client="claude-code",
        operation=Suggestion.Operation.UPDATE,
        target_artifact_id=requirement.id,
        base_version=base_version,
    )


@pytest.mark.django_db
def test_accepted_update_suggestion_changes_the_target_and_bumps_the_version(env):
    requirement = _existing_requirement(env)
    before = requirement.version
    suggestion = _update_suggestion(env, requirement, base_version=before)

    accepted = SuggestionService().accept(suggestion.id, env["human_ctx"])

    assert accepted["status"] == "accepted"
    requirement.refresh_from_db()
    assert requirement.description == "Erweiterte Fassung mit Kriterium."
    assert requirement.version == before + 1


@pytest.mark.django_db
def test_stale_base_version_is_a_conflict_and_overwrites_nothing(env):
    requirement = _existing_requirement(env)
    suggestion = _update_suggestion(
        env, requirement, base_version=max(0, requirement.version - 1)
    )

    with pytest.raises(CaptureConflictError):
        SuggestionService().accept(suggestion.id, env["human_ctx"])

    requirement.refresh_from_db()
    assert requirement.description == "Erste Fassung."
    # The receipt stays open: the human can inspect the current artifact.
    assert Suggestion.objects.get(id=suggestion.id).status == "open"


@pytest.mark.django_db
def test_repeated_existing_artifact_becomes_an_update_proposal(env, monkeypatch):
    requirement = _existing_requirement(env)
    _use_provider(
        monkeypatch,
        _requirement_answer(
            "Bestehende Anforderung", "Zusätzlicher Absatz zur Klarstellung."
        ),
    )

    result = _capture(env)

    assert len(result["created"]) == 1
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.kind == Suggestion.Kind.ARTIFACT_UPDATE
    assert stored.operation == Suggestion.Operation.UPDATE
    assert str(stored.target_artifact_id) == str(requirement.id)
    assert stored.base_version == requirement.version


@pytest.mark.django_db
def test_bare_title_repeat_is_counted_as_a_duplicate(env, monkeypatch):
    """A dropped repeat must be visible in ``skipped``, not silently vanish."""
    _existing_requirement(env)
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Requirement", '
        '"fields": {"title": "Bestehende Anforderung"}}]',
    )

    result = _capture(env)

    assert result["created"] == []
    assert result["skipped"]["duplicate"] == 1
    assert result["skipped"]["invalid"] == 0


# ---------------------------------------------------------------------------
# #2441 - Requirement.type is normalised to the wire enum
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_semantic_requirement_type_is_mapped_to_the_wire_enum(env, monkeypatch):
    """An LLM label like ``functional`` must become a valid enum value."""
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Requirement", '
        '"fields": {"title": "Buslast", "description": "Unter 60 Prozent.", '
        '"type": "functional"}}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.payload["fields"]["type"] == "SyReq"


@pytest.mark.django_db
def test_unknown_requirement_type_is_dropped_not_persisted(env, monkeypatch):
    """An unmappable label loses only the classification, not the proposal."""
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Requirement", '
        '"fields": {"title": "Buslast", "description": "Unter 60 Prozent.", '
        '"type": "made-up-class"}}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert "type" not in stored.payload["fields"]


@pytest.mark.django_db
def test_a_risk_statement_is_captured_as_a_risk_proposal(env, monkeypatch):
    """#2440: a create proposal is not limited to Requirements.

    The extraction prompt advertises every type with a production create
    adapter, and the reconciliation accepts what it advertises.
    """
    provider = _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Risk", '
        '"fields": {"title": "Buslast", "probability": "medium", '
        '"impact": "high"}, "rationale": "risk stated"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "Risk"
    assert stored.payload["fields"]["probability"] == "medium"
    # The prompt is the contract the model reads: Risk must be advertised.
    assert "Risk" in provider.prompts[0]


# ---------------------------------------------------------------------------
# #2457 - StakeholderNeed carries its Artifact-level `stakeholder`
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stakeholder_need_proposal_keeps_its_stakeholder(env, monkeypatch):
    """The classification is advertised with its options and survives accept."""
    from django.core.management import call_command

    from persistence.models import StakeholderNeed
    from presets.models import WorkspacePresetConfig

    # ``stakeholder`` is visible from the standard tier on (stage 2); the env
    # workspace uses the minimal default.
    WorkspacePresetConfig.unscoped.update_or_create(
        workspace=env["workspace"],
        defaults={
            "tenant": env["tenant"],
            "active_tier": "extended",
            "terminology_profile": "dev_mode",
            "downgrade_policy": "allow",
        },
    )
    call_command("bootstrap_attribute_definitions", tenant=str(env["tenant"].id))
    provider = _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "StakeholderNeed", '
        '"fields": {"title": "Barrierefreies Wohnen", '
        '"description": "Erdgeschoss ohne Stufen.", '
        '"stakeholder": ["customer"]}, "rationale": "stated need"}]',
    )

    result = _capture(env)
    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.payload["fields"]["stakeholder"] == ["customer"]
    # The prompt lists the field with its catalogue options (#2457).
    assert "stakeholder [customer|end_user|" in provider.prompts[0]

    accepted = SuggestionService().accept(result["created"][0], env["human_ctx"])
    assert accepted["status"] == "accepted"
    need = StakeholderNeed.objects.get(
        workspace_id=env["workspace"].id, title="Barrierefreies Wohnen"
    )
    assert list(need.artifact.stakeholder) == ["customer"]


@pytest.mark.django_db
def test_prompt_guards_multi_object_messages_and_conversation_notes(env, monkeypatch):
    """#2458/#2459: the extraction rules are part of the rendered prompt.

    The loss happened inside the model (a sentence with several objects became
    one artifact; chat notes became Documents), so the fix is the prompt
    contract -- pinned here so a template edit cannot silently drop it.
    """
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    _capture(env)

    prompt = provider.prompts[0]
    assert "One proposal per distinct object" in prompt
    assert "Never create a Document for a conversation note" in prompt


# ---------------------------------------------------------------------------
# #2474 - a change statement becomes a ChangeRequest
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_change_statement_is_captured_as_a_change_request(env, monkeypatch):
    """A reversal/withdrawal is a CCB record, not a silently rewritten artifact."""
    from persistence.models import ChangeRequest

    provider = _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "ChangeRequest", '
        '"fields": {"title": "Fenster", '
        '"change_reason": "Bauherr hat umentschieden"}, '
        '"rationale": "change stated"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "ChangeRequest"
    # The prompt advertises the type, so the model can actually choose it.
    assert "ChangeRequest" in provider.prompts[0]

    accepted = SuggestionService().accept(result["created"][0], env["human_ctx"])

    assert accepted["status"] == "accepted"
    assert ChangeRequest.unscoped.filter(
        workspace_id=env["workspace"].id, title="Fenster"
    ).exists()


# ---------------------------------------------------------------------------
# #2483 - CI/acceptance statements are a test strategy
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_ci_statement_is_captured_as_a_test_plan(env, monkeypatch):
    """A gate/environment statement is a TestPlan, not one TestCase."""
    provider = _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "TestPlan", '
        '"fields": {"title": "E2E-Gate", "test_levels": ["system"]}, '
        '"rationale": "ci gate"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "TestPlan"
    prompt = provider.prompts[0]
    assert "TestPlan" in prompt
    # The type-choice contract the agent reads.
    assert "MOST SPECIFIC type" in prompt
    # #2488: structure types must not displace base types.
    assert "Issue AND a Risk" in prompt


# ---------------------------------------------------------------------------
# D1 - a defined term is a materialisable GlossaryTerm proposal
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_defined_term_is_captured_as_a_glossary_term(env, monkeypatch):
    """#2484/D1: the glossary is a definition catalogue, not a junk drawer."""
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "GlossaryTerm", '
        '"fields": {"term": "CastMate", "definition": "Plugin for greeting and overlay."}, '
        '"rationale": "explicitly defined"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "GlossaryTerm"


# ---------------------------------------------------------------------------
# D2/D3 - MainGoal and Document are materialisable capture types
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_main_goal_statement_is_captured_as_a_main_goal(env, monkeypatch):
    """D2: the one overarching ambition is a MainGoal, not a plain Goal."""
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "MainGoal", '
        '"fields": {"content": "Zeitmaschine, die ohne Plutonium reist"}, '
        '"rationale": "overarching goal"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "MainGoal"


@pytest.mark.django_db
def test_a_versioned_document_is_captured_with_its_kind(env, monkeypatch):
    """D3: kind is required by create_document, so the proposal carries it."""
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Document", '
        '"fields": {"title": "Betriebshandbuch", "kind": "Guide", '
        '"body": "Start: make up"}, "rationale": "real document"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "Document"
    assert stored.payload["fields"]["kind"] == "Guide"


# ---------------------------------------------------------------------------
# D4/D5 - the types whose targets are resolved by their adapter
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_interface_statement_is_captured_as_an_icd(env, monkeypatch):
    """D4: the two endpoint titles are resolved to ids before storing."""
    import uuid as _uuid

    source, target = _uuid.uuid4(), _uuid.uuid4()
    monkeypatch.setattr(
        "application.interview_artifact_adapters.ArchitectureService.list_architecture_elements",
        lambda self, workspace_id, ctx, search=None: [
            type("El", (), {"id": source, "title": "Kern"})(),
            type("El", (), {"id": target, "title": "Anzeige"})(),
        ],
    )
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Icd", '
        '"fields": {"source_element_title": "Kern", '
        '"target_element_title": "Anzeige", "semantic_description": "JSON events"}, '
        '"rationale": "interface"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "Icd"
    assert stored.payload["fields"]["source_element_id"] == str(source)
    assert stored.payload["fields"]["target_element_id"] == str(target)
    assert "source_element_title" not in stored.payload["fields"]


@pytest.mark.django_db
def test_an_unresolvable_icd_is_dropped_before_the_inbox(env, monkeypatch):
    """D4: never park a proposal the accept path could not materialise."""
    monkeypatch.setattr(
        "application.interview_artifact_adapters.ArchitectureService.list_architecture_elements",
        lambda self, workspace_id, ctx, search=None: [],
    )
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "Icd", '
        '"fields": {"source_element_title": "Fehlt", '
        '"target_element_title": "Auch weg"}, "rationale": "interface"}]',
    )

    result = _capture(env)

    assert result["created"] == [], result
    assert result["skipped"]["invalid"] == 1


@pytest.mark.django_db
def test_a_document_step_is_captured_as_a_work_item(env, monkeypatch):
    """D5: the owning document is resolved, the kind is explicit."""
    import uuid as _uuid

    document_id = _uuid.uuid4()
    monkeypatch.setattr(
        "application.document_service.DocumentService.list_documents",
        lambda self, workspace_id, ctx, **kwargs: [
            type("Doc", (), {"id": document_id, "title": "Betriebshandbuch"})()
        ],
    )
    _use_provider(
        monkeypatch,
        '[{"operation": "create", "type": "WorkItem", '
        '"fields": {"title": "Backup prüfen", "kind": "Step", '
        '"document_title": "Betriebshandbuch", "body": "restore --check"}, '
        '"rationale": "step in a document"}]',
    )

    result = _capture(env)

    assert len(result["created"]) == 1, result
    stored = Suggestion.objects.get(id=result["created"][0])
    assert stored.target_item_type == "WorkItem"
    assert stored.payload["fields"]["document_id"] == str(document_id)


# ---------------------------------------------------------------------------
# #2502-#2505 - required-field marker, classification and field rules
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_prompt_marks_required_fields_with_a_star(env, monkeypatch):
    """#2502: the contract marks required fields with a trailing ``*``."""
    from application.capture_service import _field_hints, _render_field_names
    from application.interview_artifact_adapters import allowed_fields_for

    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    _capture(env)

    prompt = provider.prompts[0]
    # The legend sentence is always part of the rendered template.
    assert "trailing `*`" in prompt
    _hints, required = _field_hints(
        env["capture_ctx"], env["workspace"].id, "Requirement"
    )
    writable_required = required & set(allowed_fields_for("Requirement"))
    if writable_required:
        name = sorted(writable_required)[0]
        assert f"{name}*" in prompt
    else:
        # This fixture workspace requires nothing writable, so no star can
        # occur: pin the marker rendering itself with a stub definition.
        assert _render_field_names(["title"], {}, {"title"}) == "title*"


@pytest.mark.django_db
def test_prompt_pins_classification_and_field_rules(env, monkeypatch):
    """#2502/#2503/#2504/#2505: base types and the writable contract stay honest."""
    provider = _use_provider(monkeypatch, _requirement_answer("A", "B"))

    _capture(env)

    prompt = provider.prompts[0]
    # A first-person wish stays a StakeholderNeed; the Requirement is added.
    assert "a Requirement never replaces the need" in prompt
    # A reversal is a ChangeRequest *and* the artifact carrying the new state.
    assert "ChangeRequest is additional, never a replacement" in prompt
    # Read-only fields never go into "fields" -- the contract is the list.
    assert "Never put ids, status, level, parent_id, version" in prompt
    assert "the writable contract above is the complete list" in prompt

    # #2503: "update" is same-intent refinement only. The old wording
    # ("extends or corrects") let a reversal be filed as an update and lose
    # its ChangeRequest; the discriminator must not be tidied away again.
    assert "extends or corrects" not in prompt
    assert "is NEVER an update" in prompt
    assert 'operation "update" against the listed artifact' in prompt
    # #2504: a wish becomes a Requirement only on a verifiable obligation --
    # the four German markers are the contract, not an example list.
    assert "a verifiable obligation" in prompt
    assert '"muss", "darf nicht", "höchstens", "innerhalb von"' in prompt
    assert "a bare wish is not a Requirement" in prompt


# ---------------------------------------------------------------------------
# #2502 (suggestion 3) - missing required fields are a warning, not a refusal
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_missing_required_fields_are_reported_as_a_non_blocking_warning(
    env, monkeypatch
):
    """An incomplete proposal is flagged at capture time, not refused at accept.

    The suggestion is still created (``created`` is non-empty) and no error code
    is introduced: ``warnings`` only names what the accept path would reject
    anyway ("invalid fields for 'Risk': 'probability'"), so the client can fix
    it before spending a decide call.
    """
    answer = (
        "```json\n"
        '[{"operation": "create", "type": "Risk", '
        '"fields": {"title": "Nur der Titel ist da"}, '
        '"rationale": "risk stated without its rating"}]\n'
        "```"
    )
    _use_provider(monkeypatch, answer)

    result = _capture(env)

    assert result["created"], "the incomplete proposal must still be captured"
    warnings = result["warnings"]
    assert len(warnings) == 1, warnings
    entry = warnings[0]
    assert entry["artifact_type"] == "Risk"
    assert entry["reason"] == "missing_required_fields"
    # ``probability``/``impact`` are create parameters without a default, so the
    # contract marks them required even for a workspace with no tuned
    # attribute definition -- a deterministic expectation.
    assert set(entry["fields"]) == {"probability", "impact"}


def test_the_result_keeps_its_shape_when_there_is_nothing_to_warn_about():
    """The key is additive only when used: existing clients see no change."""
    payload = CaptureService._result([], {"duplicate": 0}, "request-1")

    assert set(payload) == {"created", "skipped", "request_id"}


