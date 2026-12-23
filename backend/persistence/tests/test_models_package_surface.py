"""Surface/import contract for the ``persistence.models`` package facade.

Option B1 package split: the former monolithic ``backend/persistence/models.py``
became the package ``backend/persistence/models/`` with a re-export facade in
``__init__.py`` and the append-only ``QualityAssessment`` cluster in
``quality_assessment.py``.

These tests pin every part of the compatibility surface callers, migrations and
tests rely on:

* every legacy ``persistence.models.<Name>`` attribute still resolves (all
  122 names, including private helpers and enums);
* the four moved cluster symbols live in ``persistence.models.quality_assessment``
  but are re-exported identity-preservingly by the facade;
* local definitions keep ``__module__ == "persistence.models"`` (abstract bases,
  enums, helpers, the remaining models);
* imported re-exports keep their original origin object;
* ``__all__`` (content, order, list type) and ``from persistence.models import *``
  are unchanged;
* ``apps.get_models()`` exposes the pre-split concrete models in the same
  registration order under app label ``persistence`` — only ``QualityAssessment``
  moved to ``persistence.models.quality_assessment`` — plus the models added
  since (``POST_SPLIT_ADDED_NAMES``), currently 57 in total;
* ``mock.patch("persistence.models.<Name>")`` works and restores for moved and
  unmoved names;
* the package replaces the old ``models.py`` module (no parallel file) and the
  QualityAssessment model is registered exactly once.
"""
from __future__ import annotations

import inspect
from importlib import import_module
from pathlib import Path
from unittest import mock

import pytest
from django.apps import apps

from persistence import models as facade
from persistence.models import quality_assessment as qa_module

# Captured from the pre-split module (``dir(persistence.models)`` minus dunders).
LEGACY_FACADE_NAMES = (
    "ASILLevel",
    "Actor",
    "Adr",
    "AiLanguage",
    "Allocation",
    "AllocationIntent",
    "AllocationStatus",
    "Any",
    "AppendOnlyViolation",
    "ArchitectureElement",
    "ArchitectureRole",
    "Artifact",
    "ArtifactSummary",
    "ArtifactVersion",
    "ArtifactWorkspaceMirrorMixin",
    "AttributeCatalogEntry",
    "AttributeDefinitionSnapshot",
    "AttributeMigrationRun",
    "AttributeMigrationSnapshot",
    "AuditLogEntry",
    "AuditableModel",
    "ChangeImpactChain",
    "ChangeImpactFinding",
    "ChangeImpactRun",
    "ChangeRequest",
    "ChangeRequestAffectedItem",
    "ComplexityFibonacci",
    "CustomFieldValue",
    "DEFAULT_CHANGE_IMPACT_ANNOTATE",
    "DEFAULT_NEED_TO_SYSREQ",
    "DEFAULT_SYSREQ_DECOMPOSE_NEXT_LEVEL",
    "DEFAULT_SYSREQ_TO_ARCH_ASSIGN",
    "Document",
    "EMBEDDING_VECTOR_DIMENSIONS",
    "ElementType",
    "GlossaryTerm",
    "Goal",
    "HnswIndex",
    "InlineAnchor",
    "IntegrityError",
    "InterviewSession",
    "InterviewSessionArtifact",
    "Issue",
    "Iterator",
    "LifecycleStatus",
    "LlmProvider",
    "LlmSettings",
    "Lower",
    "MainGoal",
    "MakeOrBuy",
    "MaxValueValidator",
    "Milestone",
    "MinValueValidator",
    "MoSCoWPriority",
    "PROMPT_TEMPLATE_DEFAULTS",
    "PROMPT_VARIABLE_KINDS",
    "PROMPT_VARIABLE_KIND_CONFIG",
    "PROMPT_VARIABLE_KIND_DATA",
    "PROMPT_VARIABLE_TYPES",
    "PromptTemplate",
    "PromptVariable",
    "QualityAssessment",
    "QualityAssessmentManager",
    "QualityAssessmentQuerySet",
    "REVIEW_POLICY_MODES",
    "Requirement",
    "RequirementLevel",
    "RequirementLevelSource",
    "RequirementType",
    "ReviewPolicy",
    "Risk",
    "Role",
    "SAVED_VIEW_VISIBILITY_CHOICES",
    "SYSTEM_ARTIFACT_VECTOR_SETTINGS_ID",
    "SavedView",
    "ScenarioKind",
    "Sequence",
    "StakeholderNeed",
    "Suggestion",
    "SystemArtifactVectorSettings",
    "Tenant",
    "TenantManager",
    "TenantQuerySet",
    "TenantScopedModel",
    "TestCase",
    "TestCaseOrigin",
    "TestCaseType",
    "TestPlan",
    "TestRun",
    "TestRunResult",
    "TokenUsageRecord",
    "TraceLink",
    "UUID",
    "UidSequence",
    "UnscopedManager",
    "User",
    "UserManager",
    "UserTableViewState",
    "ValidationError",
    "VectorField",
    "VerificationMethod",
    "WorkItem",
    "WorkflowDefinition",
    "WorkflowState",
    "Workspace",
    "WorkspaceTier",
    "WorkspaceTierRule",
    "_MEMORY_CONTEXT_SECTION",
    "annotations",
    "connection",
    "decrypt_secret",
    "derive_architecture_role",
    "encrypt_secret",
    "json",
    "models",
    "salted_hmac",
    "settings",
    "timezone",
    "transaction",
    "uuid",
    "validate_custom_fields",
    "validate_role_permissions",
)

MOVED_CLUSTER_NAMES = (
    "AppendOnlyViolation",
    "QualityAssessment",
    "QualityAssessmentManager",
    "QualityAssessmentQuerySet",
)

# Names the facade gained *after* the split, each a genuinely new model rather
# than a change to the compatibility surface. Kept separate from
# ``LEGACY_FACADE_NAMES`` so that tuple stays an honest capture of the pre-split
# module, while the surface assertion stays exhaustive: anything appearing on
# the facade that is in neither tuple still fails the gate.
POST_SPLIT_ADDED_NAMES = (
    # Admin-managed git prompt libraries (ADR-034, issue #2265 follow-up).
    "PromptGitSource",
    # Reaction rules (SPEC-reaction-rules 6.2).
    "ReactionRule",
    # Reaction jobs (SPEC-reaction-rules 4.4/6.5).
    "ReactionJob",
)

# Names re-exported by the facade from another module, with their canonical origin.
IMPORTED_SYMBOL_SOURCES: dict[str, tuple[str, str | None]] = {
    "annotations": ("__future__", "annotations"),
    "json": ("json", None),
    "uuid": ("uuid", None),
    "Iterator": ("collections.abc", "Iterator"),
    "Sequence": ("collections.abc", "Sequence"),
    "Any": ("typing", "Any"),
    "UUID": ("uuid", "UUID"),
    "settings": ("django.conf", "settings"),
    "ValidationError": ("django.core.exceptions", "ValidationError"),
    "MaxValueValidator": ("django.core.validators", "MaxValueValidator"),
    "MinValueValidator": ("django.core.validators", "MinValueValidator"),
    "IntegrityError": ("django.db", "IntegrityError"),
    "connection": ("django.db", "connection"),
    "models": ("django.db", "models"),
    "transaction": ("django.db", "transaction"),
    "Lower": ("django.db.models.functions", "Lower"),
    "timezone": ("django.utils", "timezone"),
    "salted_hmac": ("django.utils.crypto", "salted_hmac"),
    "HnswIndex": ("pgvector.django", "HnswIndex"),
    "VectorField": ("pgvector.django", "VectorField"),
    "validate_custom_fields": ("persistence.custom_fields", "validate_custom_fields"),
    "EMBEDDING_VECTOR_DIMENSIONS": ("persistence.embedding_dimensions", "EMBEDDING_VECTOR_DIMENSIONS"),
    "decrypt_secret": ("persistence.encryption", "decrypt_secret"),
    "encrypt_secret": ("persistence.encryption", "encrypt_secret"),
    "validate_role_permissions": ("persistence.role_permissions", "validate_role_permissions"),
    "TenantManager": ("persistence.tenancy", "TenantManager"),
    "TenantQuerySet": ("persistence.tenancy", "TenantQuerySet"),
    "UnscopedManager": ("persistence.tenancy", "UnscopedManager"),
}

# ``__all__`` of ``persistence.models`` before the split — content and order.
EXPECTED_ALL = [
    "AuditableModel",
    "TenantScopedModel",
    "Tenant",
    "User",
    "Role",
    "Workspace",
    "Actor",
    "AttributeMigrationRun",
    "AttributeMigrationSnapshot",
    "AttributeDefinitionSnapshot",
    "Artifact",
    "Requirement",
    "RequirementType",
    "RequirementLevel",
    "RequirementLevelSource",
    "MoSCoWPriority",
    "ComplexityFibonacci",
    "VerificationMethod",
    "ElementType",
    "ArchitectureElement",
    "ASILLevel",
    "MakeOrBuy",
    "TraceLink",
    "TestCase",
    "TestCaseType",
    "WorkflowDefinition",
    "WorkflowState",
    "AuditLogEntry",
    "TestRun",
    "TestRunResult",
    "TestPlan",
    "GlossaryTerm",
    "LlmProvider",
    "LlmSettings",
    "TokenUsageRecord",
    "InterviewSession",
    "InterviewSessionArtifact",
    "PromptTemplate",
    # Added after the split (ADR-034) — see POST_SPLIT_ADDED_NAMES.
    "PromptGitSource",
    "PROMPT_TEMPLATE_DEFAULTS",
    "DEFAULT_NEED_TO_SYSREQ",
    "DEFAULT_SYSREQ_TO_ARCH_ASSIGN",
    "DEFAULT_SYSREQ_DECOMPOSE_NEXT_LEVEL",
    "DEFAULT_CHANGE_IMPACT_ANNOTATE",
    "ReviewPolicy",
    "REVIEW_POLICY_MODES",
    "Adr",
    "Risk",
    "Goal",
    "MainGoal",
    "Issue",
    "ChangeRequest",
    "ChangeRequestAffectedItem",
    "UidSequence",
    "Suggestion",
    "AppendOnlyViolation",
    "QualityAssessment",
    "Document",
    "WorkItem",
    "InlineAnchor",
    "Milestone",
    "WorkspaceTier",
    "Allocation",
    "AllocationStatus",
    "UserTableViewState",
    "SavedView",
    "SAVED_VIEW_VISIBILITY_CHOICES",
    "SYSTEM_ARTIFACT_VECTOR_SETTINGS_ID",
    "SystemArtifactVectorSettings",
    "ReactionRule",
    "ReactionJob",
]

# Pre-split concrete model registration order under app label ``persistence``.
EXPECTED_APP_MODEL_ORDER = (
    "Tenant",
    "User",
    "Role",
    "Workspace",
    "Actor",
    "AttributeCatalogEntry",
    "AttributeMigrationRun",
    "AttributeMigrationSnapshot",
    "AttributeDefinitionSnapshot",
    "Artifact",
    "ArtifactVersion",
    "StakeholderNeed",
    "Requirement",
    "ArchitectureElement",
    "TraceLink",
    "TestCase",
    "WorkflowDefinition",
    "WorkflowState",
    "AuditLogEntry",
    "TestRun",
    "TestRunResult",
    "CustomFieldValue",
    "GlossaryTerm",
    "LlmSettings",
    "PromptTemplate",
    # Added after the split (ADR-034) — see POST_SPLIT_ADDED_NAMES.
    "PromptGitSource",
    "PromptVariable",
    "ReviewPolicy",
    "TokenUsageRecord",
    "InterviewSession",
    "InterviewSessionArtifact",
    "Adr",
    "Risk",
    "Goal",
    "MainGoal",
    "Issue",
    "ChangeRequest",
    "ChangeRequestAffectedItem",
    "ChangeImpactRun",
    "ChangeImpactFinding",
    "ChangeImpactChain",
    "UidSequence",
    "Suggestion",
    "QualityAssessment",
    "ArtifactSummary",
    "Document",
    "TestPlan",
    "WorkItem",
    "InlineAnchor",
    "Milestone",
    "WorkspaceTier",
    "Allocation",
    "UserTableViewState",
    "SavedView",
    "SystemArtifactVectorSettings",
    "ReactionRule",
    "ReactionJob",
)

_QUALITY_ASSESSMENT_MODULE = "persistence.models.quality_assessment"


def _visible_dir_names(module: object) -> set[str]:
    """Names in ``dir(module)`` excluding dunder attributes."""
    return {
        name
        for name in dir(module)
        if not (name.startswith("__") and name.endswith("__"))
    }


def test_models_is_a_package_without_parallel_module() -> None:
    """The package replaces ``persistence/models.py``; no dual-source state."""
    assert hasattr(facade, "__path__")
    package_dir = Path(facade.__file__).resolve().parent
    assert package_dir.name == "models"
    assert (package_dir / "__init__.py").is_file()
    assert (package_dir / "quality_assessment.py").is_file()
    assert not (package_dir.parent / "models.py").exists()


def test_legacy_facade_names_all_resolve() -> None:
    """Every pre-split attribute is still present on the facade.

    Beyond the pre-split names the facade carries the submodule itself
    (``persistence.models.quality_assessment``), which Python binds on the
    parent package when the submodule is imported, plus the models added after
    the split (:data:`POST_SPLIT_ADDED_NAMES`).
    """
    visible = _visible_dir_names(facade)
    assert set(LEGACY_FACADE_NAMES) <= visible
    assert visible == (
        set(LEGACY_FACADE_NAMES) | {"quality_assessment"} | set(POST_SPLIT_ADDED_NAMES)
    )
    for name in LEGACY_FACADE_NAMES:
        assert hasattr(facade, name), name


@pytest.mark.parametrize("name", MOVED_CLUSTER_NAMES)
def test_moved_cluster_identity_and_module(name: str) -> None:
    """Moved definitions live in the submodule and are identical on the facade."""
    assert getattr(facade, name) is getattr(qa_module, name)
    assert getattr(facade, name).__module__ == _QUALITY_ASSESSMENT_MODULE


def test_local_symbols_keep_persistence_models_module() -> None:
    """Everything defined locally keeps ``__module__ == 'persistence.models'``."""
    local_names = (
        set(LEGACY_FACADE_NAMES)
        - set(IMPORTED_SYMBOL_SOURCES)
        - set(MOVED_CLUSTER_NAMES)
    )
    assert len(local_names) == 90
    for name in sorted(local_names):
        obj = getattr(facade, name)
        if inspect.isclass(obj) or inspect.isfunction(obj):
            assert obj.__module__ == "persistence.models", name


def test_imported_symbols_keep_their_origin() -> None:
    """Re-exported imports are the exact same objects as before the split."""
    for name, (module_name, attr_name) in IMPORTED_SYMBOL_SOURCES.items():
        source = import_module(module_name)
        expected = source if attr_name is None else getattr(source, attr_name)
        assert getattr(facade, name) is expected, name


def test_all_is_unchanged_and_star_import_matches() -> None:
    """``__all__`` content/order/type and star-import output are unchanged."""
    assert type(facade.__all__) is list
    assert facade.__all__ == EXPECTED_ALL
    assert len(facade.__all__) == len(set(facade.__all__)) == 71

    namespace: dict[str, object] = {}
    exec("from persistence.models import *", namespace)
    exported_names = [key for key in namespace if key != "__builtins__"]
    assert exported_names == EXPECTED_ALL
    for name in EXPECTED_ALL:
        assert namespace[name] is getattr(facade, name), name


def test_apps_registry_inventory() -> None:
    """All 57 models stay registered under ``persistence`` in original order."""
    registered = [
        model
        for model in apps.get_models()
        if model._meta.app_label == "persistence"
    ]
    assert len(registered) == len(EXPECTED_APP_MODEL_ORDER) == 57
    assert tuple(model.__name__ for model in registered) == EXPECTED_APP_MODEL_ORDER

    for model in registered:
        expected_module = (
            _QUALITY_ASSESSMENT_MODULE
            if model.__name__ == "QualityAssessment"
            else "persistence.models"
        )
        assert model.__module__ == expected_module, model.__name__
        assert getattr(facade, model.__name__) is model, model.__name__


def test_quality_assessment_registered_exactly_once() -> None:
    """No duplicate registration; moved model points at its old table."""
    qa_cls = facade.QualityAssessment
    assert qa_cls is qa_module.QualityAssessment
    assert qa_cls is apps.get_model("persistence", "QualityAssessment")
    assert qa_cls._meta.app_label == "persistence"
    assert qa_cls._meta.db_table == "pl_quality_assessment"

    by_name = [
        model
        for model in apps.get_models()
        if model.__name__ == "QualityAssessment"
    ]
    assert by_name == [qa_cls]
    by_table = [
        model
        for model in apps.get_models()
        if model._meta.db_table == "pl_quality_assessment"
    ]
    assert by_table == [qa_cls]


@pytest.mark.parametrize(
    "name",
    [
        "AppendOnlyViolation",
        "QualityAssessment",
        "QualityAssessmentManager",
        "QualityAssessmentQuerySet",
        "Requirement",
        "Workspace",
        "TenantScopedModel",
        "ElementType",
    ],
)
def test_mock_patch_facade_name_restores(name: str) -> None:
    """``mock.patch('persistence.models.<Name>')`` works and restores."""
    original = getattr(facade, name)
    with mock.patch(f"persistence.models.{name}") as patched:
        assert getattr(facade, name) is patched
        assert patched is not original
    assert getattr(facade, name) is original
