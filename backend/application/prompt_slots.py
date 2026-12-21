"""Canonical prompt-slot registry (spec §3.2).

Before this module the factory defaults lived in three places that each knew
about a different subset: ``persistence.models.PROMPT_TEMPLATE_DEFAULTS`` (3
entries), ``application.ai_derivation_service.PROMPT_TEMPLATE_DEFAULTS`` (the
11-slot merge) and ``application.interview_protocol.INTERVIEW_PROTOCOL_DEFAULTS``
(one per in-scope artifact type). This module merges them into ONE lookup and
adds the piece the spec asks for: which ``data`` variables each slot's render
call supplies (``PromptSlotSpec.data_variables``).

``config`` variables are deliberately NOT declared per slot — they are
resolved wholesale for the active tenant/workspace on every render call (see
``application.prompt_resolver.resolve_and_render``), so an admin can
reference a newly created ``config`` variable in any prompt body without a
developer "enabling" it first.

The two source registries are imported lazily inside :func:`get_prompt_slots`
because ``ai_derivation_service`` imports back into ``application/*`` — the
same lazy-import idiom ``SettingsService._all_prompt_defaults`` already uses
for this exact cycle.

req_id: REQ-L2-PT-001
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PromptSlotSpec:
    """One prompt slot: its factory body plus the data variables it is fed."""

    name: str
    default_content: str
    data_variables: tuple[str, ...]


#: Slots that must never receive retrieved memory (Plan A T-A1-1, ADR-024
#: AC-1). ``bundle_compression`` re-compresses its input, so an injected block
#: would be re-compressed into the bundle; ``interview.transcript_summary``
#: digests an already-complete transcript; ``memory.extract`` would feed memory
#: back into the writer that produces it (a feedback loop).
MEMORY_HARD_OFF_SLOTS: frozenset[str] = frozenset(
    {
        "interview.transcript_summary",
        "bundle_compression",
        "memory.extract",
        # Issue #18: summarising search hits must not feed memory back into
        # the writer that produces it (ADR-024 AC-1).
        "search_summary",
        # Issue #1792: same reasoning for the artifact summary -- it is built
        # from artifact content that the memory extractor already reads, so an
        # injected memory block would be a second feedback path.
        "artifact_summary",
        # Issue #1793 (S5): the periodic per-type summary reads the same
        # artifact content, so an injected memory block would be the same
        # second feedback path.
        "artifact_type_summary",
    }
)

#: Slot families that are memory-free as a family (Plan B/B5 quality slots),
#: so a new ``quality_*`` slot cannot opt in by forgetting an allow-list entry.
MEMORY_HARD_OFF_PREFIXES: tuple[str, ...] = ("quality_",)

#: Every data variable that carries a retrieved-memory block. On a HARD_OFF
#: slot these names render as ``""`` (and are inert for the unknown-placeholder
#: report) instead of being filled from the memory backend.
MEMORY_DATA_VARIABLES: tuple[str, ...] = (
    "memory_context",
    "memory_artifact_context",
    "memory_workspace_context",
    "memory_user_context",
    "memory_facts_json",
)


def is_memory_hard_off(slot_name: str) -> bool:
    """Return whether *slot_name* is excluded from memory injection."""
    return slot_name in MEMORY_HARD_OFF_SLOTS or slot_name.startswith(
        MEMORY_HARD_OFF_PREFIXES
    )


#: Every ``interview.protocol.<Type>`` slot is rendered with the same set.
#:
#: ``memory_context`` (RFC #1002 PR C) is part of this shared set because the
#: multi-artifact protocol (``interview.protocol.multi``) is rendered through
#: ``prompt_resolver.resolve_and_render`` and must receive memory like every
#: other AI slot. The per-type YAML protocol slots are only *parsed* as YAML
#: (``interview_protocol.get_protocol`` via ``try_resolve_template_content``),
#: never rendered, so declaring the variable there is inert for them.
INTERVIEW_PROTOCOL_DATA_VARIABLES: tuple[str, ...] = (
    "artifact_type",
    "phase_name",
    "collected_fields_json",
    "missing_fields_json",
    "grounding_snapshot_json",
    # Only the rendered multi-artifact protocol addresses this block; it is
    # declared here because every ``interview.protocol.*`` slot shares this
    # data-variable set and the unknown-placeholder report reads it per slot.
    "field_contracts",
    # #2577: ``interview.protocol.multi`` is rendered (not just parsed) and
    # addresses these three blocks. The per-type YAML protocols never render,
    # so declaring them there is inert — same reasoning as ``field_contracts``.
    "transcript",
    "available_link_types",
    "user_message",
    *MEMORY_DATA_VARIABLES,
)

#: Data variables per named slot. Code-bound by definition: the values come
#: from the service that builds the render call, so this map only changes
#: together with that code (spec §3.2 — no junction table).
#:
#: Plan B/B5-T2 (#378): the ``quality_*`` slots review ONE artifact and are
#: memory-free as a family (:data:`MEMORY_HARD_OFF_PREFIXES`), so none of them
#: declares a :data:`MEMORY_DATA_VARIABLES` entry — not even
#: ``memory_context``. :func:`is_memory_hard_off` is the enforcement; the
#: missing declaration is what keeps the memory query and the render call from
#: being built in the first place.
#:
#: RFC #1002 PR C: every other content-generating AI slot declares
#: ``memory_context`` so ``prompt_resolver.resolve_and_render`` auto-computes
#: (and injects) the retrieved workspace/artifact/user memory block for it.
#: Plan A T-A1-6 (PR-A14) widens that declaration to the whole
#: :data:`MEMORY_DATA_VARIABLES` set, so a template can also address one scope
#: on its own (``{memory_artifact_context}``, ``{memory_workspace_context}``,
#: ``{memory_user_context}``) or the machine-readable ``{memory_facts_json}``
#: -- and so the unknown-placeholder report and the promptfoo exporter know
#: those names. The exceptions are the :data:`MEMORY_HARD_OFF_SLOTS` -- they
#: declare none of them on purpose (see that constant for why), and the
#: resolver blanks the whole set for them.
#:
#: The three non-requirement quality slots share one tuple: they are reviewed
#: through their serialized field map rather than through per-field
#: placeholders, so ADR / test case / risk all render identically.
_QUALITY_ARTIFACT_FIELDS_DATA_VARIABLES: tuple[str, ...] = (
    "artifact_title",
    "artifact_description",
    "artifact_fields_json",
)

_DATA_VARIABLES_BY_SLOT: dict[str, tuple[str, ...]] = {
    # Plan B/B5-T2 (#378): the requirement slot gets the IEEE-29148 review
    # fields individually, because "missing acceptance criteria" is itself a
    # finding the model should be able to name.
    "quality_requirement": (
        "artifact_title",
        "artifact_description",
        "acceptance_criteria",
        "rationale",
        "verification_method",
    ),
    "quality_adr": _QUALITY_ARTIFACT_FIELDS_DATA_VARIABLES,
    "quality_testcase": _QUALITY_ARTIFACT_FIELDS_DATA_VARIABLES,
    "quality_risk": _QUALITY_ARTIFACT_FIELDS_DATA_VARIABLES,
    "need_to_sysreq": ("need_title", "need_description", *MEMORY_DATA_VARIABLES),
    "sysreq_to_arch_assign": (
        "req_title",
        "req_description",
        "arch_elements_json",
        *MEMORY_DATA_VARIABLES,
    ),
    "sysreq_decompose_next_level": (
        "req_title",
        "req_description",
        "arch_elements_json",
        *MEMORY_DATA_VARIABLES,
    ),
    "goal_aggregate": ("goals", *MEMORY_DATA_VARIABLES),
    # S4.6 (REQ-216): advisory change-impact annotation. ``findings_json`` is
    # the minimized finding block; the memory block stays (like every other
    # content-generating slot) so the annotation can use earlier context.
    "change_impact_annotate": ("findings_json", *MEMORY_DATA_VARIABLES),
    "testcase_derive": ("req_title", "req_description", *MEMORY_DATA_VARIABLES),
    "architecture_to_risk": ("ae_title", "ae_description", *MEMORY_DATA_VARIABLES),
    "workspace_to_glossary": ("workspace_text", *MEMORY_DATA_VARIABLES),
    "decision_to_adr": ("decision_description", *MEMORY_DATA_VARIABLES),
    "bundle_compression": ("bundle_markdown",),
    "search_summary": ("query", "hits_json"),
    # Issue #1792 (S1): one artifact plus its permission-filtered trace
    # neighbours. ``language`` is the ISO code of the AI language; the
    # template does not reference it -- the directive is appended by the
    # central resolver (``application.ai_language``, S7/spec §7.6).
    "artifact_summary": (
        "artifact_json",
        "neighbours_json",
        "artifact_type",
        "language",
    ),
    # Issue #1793 (S5): every artifact of one type in the workspace.
    "artifact_type_summary": (
        "artifact_type",
        "items_json",
        "item_count",
        "language",
    ),
    "interview.grounding_rank": (
        "answers_text",
        "candidates_json",
        *MEMORY_DATA_VARIABLES,
    ),
    "interview.chat_turn": (
        "artifact_type",
        "transcript_json",
        # L2.4: the compressed digest of turns that fell out of the sliding
        # window. A workspace-custom chat_turn template that omits this
        # placeholder still renders (render_template substitutes placeholders
        # individually and ignores unused values) -- it just loses the older
        # context, which is the pre-L2.4 behaviour, not a crash.
        "transcript_summary",
        "current_phase_fragment",
        "missing_fields_json",
        "grounding_snapshot_json",
        "user_message",
        # memory plan Task 6: single-mode generate_chat_turn() only -- see
        # InterviewService.generate_chat_turn's build_memory_context() call.
        *MEMORY_DATA_VARIABLES,
    ),
    "interview.transcript_summary": ("previous_summary", "overflow_json"),
    "architecture_decompose_tree": ("element_title", *MEMORY_DATA_VARIABLES),
    # RFC #1002 PR C: the extractor itself gets the artifact context (so it can
    # scope facts to an artifact) and the workspace language (so facts are
    # emitted in one language and tagged with it). Deliberately NOT
    # memory_context -- feeding retrieved memory back into the extractor that
    # writes memory is a feedback loop, not context.
    "memory.extract": ("interaction_text", "artifact_context", "language"),
    # #2577: the extractor's five render arguments were never declared, so the
    # shipped factory default validated as `invalid` (5× PROMPT_UNKNOWN_VAR).
    "capture.extract": (
        "create_types",
        "update_types",
        "field_contract",
        "existing_artifacts",
        "message_text",
    ),
}


def get_prompt_slots() -> dict[str, PromptSlotSpec]:
    """Return the merged factory registry, keyed by slot name.

    Rebuilt per call (cheap dict comprehension over ~20 entries) so a test
    that monkeypatches one of the source registries sees the change — caching
    it would pin whatever the first caller observed.
    """
    from application.ai_derivation_service import PROMPT_TEMPLATE_DEFAULTS
    from application.architecture_decompose_service import (
        ARCH_DECOMPOSE_PROMPT_TEMPLATE,
    )
    from application.interview_protocol import INTERVIEW_PROTOCOL_DEFAULTS
    from memory.prompts import MEMORY_PROMPT_DEFAULTS

    merged: dict[str, str] = {
        **PROMPT_TEMPLATE_DEFAULTS,
        **INTERVIEW_PROTOCOL_DEFAULTS,
        **MEMORY_PROMPT_DEFAULTS,
        # Spec §4: N1 no longer bypasses the catalog — its prompt is a regular
        # slot, editable through AiPromptsSection like every other one.
        "architecture_decompose_tree": ARCH_DECOMPOSE_PROMPT_TEMPLATE,
    }
    slots: dict[str, PromptSlotSpec] = {}
    for name, content in merged.items():
        if name.startswith("interview.protocol."):
            data_variables = INTERVIEW_PROTOCOL_DATA_VARIABLES
        else:
            data_variables = _DATA_VARIABLES_BY_SLOT.get(name, ())
        slots[name] = PromptSlotSpec(
            name=name, default_content=content, data_variables=data_variables
        )
    return slots


def get_slot_default(name: str) -> str | None:
    """Return the factory body for *name*, or ``None`` for an unknown slot."""
    spec = get_prompt_slots().get(name)
    return spec.default_content if spec is not None else None


def get_slot_data_variables(name: str) -> tuple[str, ...]:
    """Return the declared data variables of *name* (empty for unknown slots)."""
    spec = get_prompt_slots().get(name)
    return spec.data_variables if spec is not None else ()


__all__ = [
    "INTERVIEW_PROTOCOL_DATA_VARIABLES",
    "MEMORY_DATA_VARIABLES",
    "MEMORY_HARD_OFF_PREFIXES",
    "MEMORY_HARD_OFF_SLOTS",
    "PromptSlotSpec",
    "get_prompt_slots",
    "get_slot_data_variables",
    "get_slot_default",
    "is_memory_hard_off",
]
