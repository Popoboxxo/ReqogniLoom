"""S4.6 — advisory LLM annotation of change-impact findings.

Contract under test (spec §4.3 step 7 + §5.1):

* the annotation is **off by default** (policy ``change_impact.llm_annotation``)
  and only a policy-enabled run may call a provider — a call parameter can
  never widen the ceiling;
* exactly **one** provider call per run, over a **minimized** payload (no
  titles, descriptions, rationale or change-request text);
* the only write is ``ChangeImpactFinding.rationale`` for the ids the model
  actually echoed back — severity, disposition, weight, path hashes, the chain
  set and the finding set stay untouched;
* every failure (invalid JSON, hallucinated ids, non-object entries, provider
  degradation) leaves the run ``completed`` with ``llm_used=False`` and
  unannotated findings.
"""
from __future__ import annotations

import json
import uuid

import pytest

from application.change_impact_policy import LLM_ANNOTATION_KEY
from application.models import ChangeImpactChain, ChangeImpactFinding, ChangeImpactRun
from application.trace_link_service import TraceLinkService
from auth_tenancy.models import PREFERENCE_SCOPE_WORKSPACE, PreferenceValue
from persistence.tests.factories import make_requirement

from ._change_impact_engine_helpers import EngineEnv, add_affected_item, engine_env

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


class _RecordingProvider:
    """Provider double that records every prompt and answers a fixed body."""

    PROVIDER_NAME = "fake-llm"
    MODEL_NAME = "fake-model-v1"

    def __init__(self, *responses: str) -> None:
        self.model_name = self.MODEL_NAME
        self._responses = list(responses) or ["[]"]
        self.prompts: list[str] = []

    def complete(self, prompt, *, purpose=None, context=None, timeout=None):
        self.prompts.append(prompt)
        index = min(len(self.prompts) - 1, len(self._responses) - 1)
        return self._responses[index]

    def validate_artifact(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("unexpected capability call")

    def decompose_requirement(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("unexpected capability call")

    def check_consistency(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("unexpected capability call")

    def derive_requirements(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("unexpected capability call")


@pytest.fixture
def provider(monkeypatch):
    """Install a recording provider and hand it to the test."""

    def _install(*responses: str) -> _RecordingProvider:
        fake = _RecordingProvider(*responses)
        monkeypatch.setattr(
            "llm_adapter.providers.get_provider", lambda config=None: fake
        )
        return fake

    return _install


def _enable_annotation(env: EngineEnv) -> None:
    """Seed the workspace-level policy opt-in for the annotation."""
    PreferenceValue.objects.create(
        tenant_id=env.tenant.id,
        scope=PREFERENCE_SCOPE_WORKSPACE,
        key=LLM_ANNOTATION_KEY,
        value=True,
        workspace=env.workspace,
    )


def _two_findings(env: EngineEnv) -> tuple:
    """Create two independent change roots with one derived child each."""
    roots = []
    children = []
    for index in (1, 2):
        root = make_requirement(
            env.workspace,
            title=f"Impact root {index}",
            uid=f"REQ-L1-10{index}",
        )
        child = make_requirement(
            env.workspace,
            title=f"Derived requirement {index}",
            description=f"Derived description {index}",
            uid=f"REQ-L1-20{index}",
        )
        TraceLinkService().create_trace_link(
            source_id=child.artifact_id,
            target_id=root.artifact_id,
            link_type="derives-from",
            ctx=env.ctx,
        )
        add_affected_item(env, root.artifact)
        roots.append(root)
        children.append(child)
    return roots, children


def _finding_snapshot(run: ChangeImpactRun) -> dict:
    """Snapshot every deterministic finding/chain field an LLM must not touch."""
    findings = ChangeImpactFinding.objects.filter(run=run)
    return {
        finding.artifact_id: (
            finding.entity_type,
            finding.severity,
            str(finding.weight),
            finding.hop_distance,
            finding.disposition,
            tuple(finding.via_link_types),
            finding.chain_count,
        )
        for finding in findings
    }


def _chain_snapshot(run: ChangeImpactRun) -> set[tuple[str, str]]:
    return {
        (str(chain.finding.artifact_id), chain.path_hash)
        for chain in ChangeImpactChain.objects.filter(finding__run=run).select_related(
            "finding"
        )
    }


# ---------------------------------------------------------------------------
# Policy ceiling
# ---------------------------------------------------------------------------


def test_policy_off_never_calls_the_provider(provider) -> None:
    fake = provider("[]")

    with engine_env() as env:
        _two_findings(env)

        run = env.engine.analyze(env.cr.id, env.ctx)

        assert run.status == "completed"
        assert run.llm_used is False
        assert run.llm_provider == ""
        assert run.llm_model == ""
        assert run.prompt_version == ""
        assert fake.prompts == []


def test_call_parameter_cannot_widen_the_policy_ceiling(provider) -> None:
    fake = provider("[]")

    with engine_env() as env:
        _two_findings(env)

        run = env.engine.analyze(env.cr.id, env.ctx, include_llm=True)

        assert run.status == "completed"
        assert run.llm_used is False
        assert fake.prompts == []


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_enabled_annotates_matched_findings_and_touches_nothing_else(provider) -> None:
    with engine_env() as env:
        _two_findings(env)

        baseline = env.engine.analyze(env.cr.id, env.ctx)
        baseline_findings = _finding_snapshot(baseline)
        baseline_chains = _chain_snapshot(baseline)
        annotated_id = next(iter(baseline_findings))

        fake = provider(
            json.dumps([{"artifact_id": annotated_id, "rationale": "Likely affected."}])
        )
        _enable_annotation(env)

        run = env.engine.analyze(env.cr.id, env.ctx, force=True)

        assert run.status == "completed"
        assert run.llm_used is True
        assert run.prompt_version == "v1"
        assert run.llm_provider == "fake-llm"
        assert run.llm_model == "fake-model-v1"
        assert len(fake.prompts) == 1

        findings = {
            finding.artifact_id: finding
            for finding in ChangeImpactFinding.objects.filter(run=run)
        }
        assert findings[annotated_id].rationale == "Likely affected."
        for artifact_id, finding in findings.items():
            if artifact_id != annotated_id:
                assert finding.rationale == ""

        # Deterministic columns and the chain set are byte-identical.
        assert _finding_snapshot(run) == baseline_findings
        assert _chain_snapshot(run) == baseline_chains
        assert run.node_count == baseline.node_count
        assert run.edge_count == baseline.edge_count
        assert run.path_count == baseline.path_count


def test_unknown_and_malformed_entries_are_dropped(provider) -> None:
    with engine_env() as env:
        _two_findings(env)
        ghost = str(uuid.uuid4())
        fake = provider("[]")  # placeholder, replaced below

        baseline = env.engine.analyze(env.cr.id, env.ctx)
        real_id = next(iter(_finding_snapshot(baseline)))
        _enable_annotation(env)

        fake._responses = [
            json.dumps(
                [
                    "not an object",
                    {"rationale": "missing id"},
                    {"artifact_id": real_id, "rationale": 17},
                    {"artifact_id": ghost, "rationale": "hallucinated"},
                    {"artifact_id": str(uuid.uuid4()), "rationale": "foreign"},
                    {"artifact_id": real_id, "rationale": "Real annotation."},
                ]
            )
        ]

        run = env.engine.analyze(env.cr.id, env.ctx, force=True)

        assert len(fake.prompts) == 1
        assert run.llm_used is True
        findings = {
            finding.artifact_id: finding
            for finding in ChangeImpactFinding.objects.filter(run=run)
        }
        assert findings[real_id].rationale == "Real annotation."
        assert ghost not in findings
        assert sum(1 for f in findings.values() if f.rationale) == 1


def test_rationale_is_capped_at_500_characters(provider) -> None:
    with engine_env() as env:
        _two_findings(env)

        baseline = env.engine.analyze(env.cr.id, env.ctx)
        real_id = next(iter(_finding_snapshot(baseline)))
        _enable_annotation(env)

        fake = provider(
            json.dumps([{"artifact_id": real_id, "rationale": "x" * 800}])
        )
        run = env.engine.analyze(env.cr.id, env.ctx, force=True)

        finding = ChangeImpactFinding.objects.get(run=run, artifact_id=real_id)
        assert len(finding.rationale) == 500
        assert finding.rationale == "x" * 500
        assert len(fake.prompts) == 1


def test_prompt_carries_no_titles_or_descriptions(provider) -> None:
    title = "Zeta-Unique-Title-98765"
    description = "Secret-Description-abc123"

    with engine_env() as env:
        root = make_requirement(env.workspace, title="Root requirement", uid="REQ-L1-777")
        child = make_requirement(
            env.workspace, title=title, description=description, uid="REQ-L1-888"
        )
        TraceLinkService().create_trace_link(
            source_id=child.artifact_id,
            target_id=root.artifact_id,
            link_type="derives-from",
            ctx=env.ctx,
        )
        add_affected_item(env, root.artifact)

        fake = provider(
            json.dumps(
                [{"artifact_id": str(child.artifact_id), "rationale": "Impact."}]
            )
        )
        _enable_annotation(env)

        run = env.engine.analyze(env.cr.id, env.ctx)

        assert run.llm_used is True
        assert len(fake.prompts) == 1
        prompt = fake.prompts[0]
        assert title not in prompt
        assert description not in prompt
        # Minimized input is there: id, entity type, local uid, link types.
        assert str(child.artifact_id) in prompt
        assert "Requirement" in prompt
        assert "REQ-L1-888" in prompt
        assert "derives-from" in prompt


# ---------------------------------------------------------------------------
# Failure tolerance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        "this is not JSON at all",
        json.dumps([1, 2, 3]),
        json.dumps([]),
        json.dumps([{"artifact_id": "not-a-uuid", "rationale": "x"}]),
    ],
)
def test_unusable_response_keeps_run_completed_and_unannotated(
    provider, response: str
) -> None:
    with engine_env() as env:
        _two_findings(env)

        baseline = env.engine.analyze(env.cr.id, env.ctx)
        baseline_findings = _finding_snapshot(baseline)
        _enable_annotation(env)

        fake = provider(response)
        run = env.engine.analyze(env.cr.id, env.ctx, force=True)

        assert len(fake.prompts) == 1
        assert run.status == "completed"
        assert run.llm_used is False
        assert run.prompt_version == ""
        assert _finding_snapshot(run) == baseline_findings
        assert not ChangeImpactFinding.objects.filter(
            run=run
        ).exclude(rationale="").exists()


def test_provider_error_keeps_run_completed(monkeypatch) -> None:
    with engine_env() as env:
        _two_findings(env)
        _enable_annotation(env)

        class _ExplodingProvider(_RecordingProvider):
            def complete(self, prompt, *, purpose=None, context=None, timeout=None):
                self.prompts.append(prompt)
                raise RuntimeError("provider down")

        fake = _ExplodingProvider()
        monkeypatch.setattr(
            "llm_adapter.providers.get_provider", lambda config=None: fake
        )

        run = env.engine.analyze(env.cr.id, env.ctx)

        assert len(fake.prompts) == 1
        assert run.status == "completed"
        assert run.llm_used is False
        assert run.prompt_version == ""
