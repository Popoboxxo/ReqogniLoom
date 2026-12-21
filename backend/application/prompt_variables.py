"""Factory registry of prompt variables (spec §3.1/§3.2).

This module is the code-side counterpart to ``PromptVariable`` DB rows,
mirroring exactly how ``PROMPT_TEMPLATE_DEFAULTS`` relates to
``PromptTemplate``: the registry below carries the factory default for every
variable the product ships with, and DB rows exist only to *override* those
per tenant or per workspace — plus to hold ``config`` variables an admin
invents at runtime, which have no factory entry at all.

Why a code registry instead of a per-tenant DB seed (spec §3.1 wording):
seeding would have to run for every existing tenant in a data migration *and*
for every tenant created afterwards, duplicating the factory values into N
copies that then drift. Deriving them from code keeps exactly one source of
truth and makes "reset to factory" a deletion rather than a rewrite — the
same reasoning that already governs prompt templates.

``kind="data"`` entries are documentation only: their values are computed by
the code that builds the render call, never read from here.

req_id: REQ-L2-PT-001
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from persistence.models import (
    PROMPT_VARIABLE_KIND_CONFIG,
    PROMPT_VARIABLE_KIND_DATA,
    PROMPT_VARIABLE_TYPES,
)


class VariableTypeError(ValueError):
    """Raised when a stored value does not match its declared ``var_type``."""


@dataclass(frozen=True)
class PromptVariableSpec:
    """One factory-registered variable.

    Attributes:
        name:          Placeholder name as it appears in prompt bodies, i.e.
                       ``{name}``.
        kind:          ``"config"`` or ``"data"``.
        var_type:      ``"int"``, ``"str"``, ``"bool"`` or ``"json"``.
        description:   Human-readable purpose, rendered in the catalog UI.
        default_value: Factory value (already typed, not JSON text).
    """

    name: str
    kind: str
    var_type: str
    description: str
    default_value: Any


def _data(name: str, description: str, var_type: str = "str") -> PromptVariableSpec:
    """Build a code-bound (``kind="data"``) spec with an empty default."""
    return PromptVariableSpec(
        name=name,
        kind=PROMPT_VARIABLE_KIND_DATA,
        var_type=var_type,
        description=description,
        default_value="",
    )


def _config(name: str, description: str, var_type: str, default: Any) -> PromptVariableSpec:
    """Build a data-driven (``kind="config"``) spec."""
    return PromptVariableSpec(
        name=name,
        kind=PROMPT_VARIABLE_KIND_CONFIG,
        var_type=var_type,
        description=description,
        default_value=default,
    )


#: Factory catalog. Every ``{placeholder}`` any shipped prompt template uses
#: appears here exactly once, so the UI can document it and the resolver can
#: tell a typo apart from a known name.
PROMPT_VARIABLE_DEFAULTS: dict[str, PromptVariableSpec] = {
    # --- data (code-bound) -------------------------------------------------
    "need_title": _data("need_title", "Title of the source stakeholder need."),
    "need_description": _data(
        "need_description", "Description of the source stakeholder need."
    ),
    "req_title": _data("req_title", "Title of the source requirement."),
    "req_description": _data(
        "req_description", "Description of the source requirement."
    ),
    "arch_elements_json": _data(
        "arch_elements_json",
        "JSON array of the candidate architecture elements (id, name, description).",
        "json",
    ),
    "goals": _data("goals", "Newline-joined list of the workspace's Goal statements."),
    "ae_title": _data("ae_title", "Title of the source architecture element."),
    "ae_description": _data(
        "ae_description", "Description of the source architecture element."
    ),
    "workspace_text": _data(
        "workspace_text",
        "Concatenated requirement/architecture titles and descriptions of a workspace.",
    ),
    "decision_description": _data(
        "decision_description", "Free-text description of the decision to structure."
    ),
    "bundle_markdown": _data(
        "bundle_markdown", "The raw Markdown requirement bundle to compress."
    ),
    # Issue #18 (scope A): one search result page, summarised on request.
    "query": _data("query", "The search query the caller submitted."),
    "hits_json": _data(
        "hits_json",
        "JSON array of the search hits returned to the caller (max 10).",
        "json",
    ),
    # Issue #1792 (S1): the one artifact under summary plus the already
    # permission-filtered trace neighbours around it.
    "artifact_json": _data(
        "artifact_json",
        "JSON object of the summarised artifact (id, type, label, text).",
        "json",
    ),
    "neighbours_json": _data(
        "neighbours_json",
        "JSON array of the readable trace neighbours (label, type, link type, "
        "direction, hop, rationale); empty when nothing is linked.",
        "json",
    ),
    # S4.6 (REQ-216): the minimized change-impact findings offered to the
    # advisory annotation call (artifact id, entity type, local uid, via link
    # types only -- deliberately no titles/descriptions/rationale text).
    "findings_json": _data(
        "findings_json",
        "JSON array of minimized change-impact findings (artifact id, entity "
        "type, local uid, via link types).",
        "json",
    ),
    # Issue #1793 (S5): the roster the periodic per-type summary reads.
    "items_json": _data(
        "items_json",
        "JSON array of every artifact of the summarised type in the workspace "
        "(id, label, bounded text).",
        "json",
    ),
    "item_count": _data(
        "item_count",
        "Number of artifacts in items_json (capped at the roster ceiling).",
        "int",
    ),
    "answers_text": _data(
        "answers_text", "The interview answers collected so far, as text."
    ),
    "candidates_json": _data(
        "candidates_json",
        "JSON array of candidate artifacts that passed the structural pre-filter.",
        "json",
    ),
    "artifact_type": _data(
        "artifact_type", "PascalCase artifact type the interview is capturing."
    ),
    "phase_name": _data("phase_name", "Name of the current interview protocol phase."),
    "transcript_json": _data(
        "transcript_json",
        "JSON list of {role, text, timestamp} interview turns so far.",
        "json",
    ),
    # L2.4 (transcript cap): the three variables the sliding-window
    # compressor and the capped chat prompt render with.
    "transcript_summary": _data(
        "transcript_summary",
        "Digest of the interview turns already folded out of the transcript "
        "window; empty until the first compression.",
    ),
    "previous_summary": _data(
        "previous_summary",
        "The transcript digest a new compression must supersede; empty on the "
        "first compression of a session.",
    ),
    "overflow_json": _data(
        "overflow_json",
        "JSON list of {role, text, timestamp} turns that fell out of the "
        "transcript window and are being folded into the digest.",
        "json",
    ),
    "current_phase_fragment": _data(
        "current_phase_fragment", "Prompt fragment of the current interview phase."
    ),
    "collected_fields_json": _data(
        "collected_fields_json",
        "JSON object of interview field values collected so far.",
        "json",
    ),
    "missing_fields_json": _data(
        "missing_fields_json",
        "JSON list of {name, type, choices} for fields still needed.",
        "json",
    ),
    "grounding_snapshot_json": _data(
        "grounding_snapshot_json",
        "JSON snapshot of possibly related existing artifacts.",
        "json",
    ),
    "field_contracts": _data(
        "field_contracts",
        "Rendered per-artifact-type REQUIRED field contract for the "
        "multi-artifact interview prompt (one line per type).",
    ),
    "user_message": _data("user_message", "The user's latest interview message."),
    # #2577: capture.extract and the rendered multi-artifact protocol declared
    # these data variables without a catalog entry, which failed the
    # "declared data variable must be registered" guard.
    "create_types": _data(
        "create_types", "Comma-separated artifact types the capture extractor may create."
    ),
    "update_types": _data(
        "update_types", "Comma-separated artifact types the capture extractor may update."
    ),
    "field_contract": _data(
        "field_contract", "Rendered writable-field contract per artifact type."
    ),
    "existing_artifacts": _data(
        "existing_artifacts", "Fenced list of existing artifacts (id, version, title)."
    ),
    "message_text": _data(
        "message_text", "The captured user message, fenced as untrusted data."
    ),
    "transcript": _data(
        "transcript", "Rendered interview transcript for the multi-artifact protocol."
    ),
    "available_link_types": _data(
        "available_link_types",
        "Rendered link-type catalogue for the multi-artifact protocol.",
    ),
    "memory_context": _data(
        "memory_context",
        "Rendered workspace/user memory context (memory plan Task 6); empty when none.",
    ),
    # Plan A T-A1-6 (PR-A14): the per-scope sections and the flat fact list of
    # the same render. Each is wrapped in the fixed <memory> data boundary when
    # it carries content; ``memory_facts_json`` is the machine-readable form.
    "memory_artifact_context": _data(
        "memory_artifact_context",
        "Rendered artifact-scope memory section (heading + hits); empty when the "
        "slot has no artifact or the scope is not searched.",
    ),
    "memory_workspace_context": _data(
        "memory_workspace_context",
        "Rendered workspace-scope memory section (heading + hits); empty when "
        "nothing was retrieved.",
    ),
    "memory_user_context": _data(
        "memory_user_context",
        "Rendered user-scope memory section (heading + hits); empty when nothing "
        "was retrieved or the user scope is not injected.",
    ),
    "memory_facts_json": _data(
        "memory_facts_json",
        "JSON array of the retrieved memory hits as {scope, content, "
        "contributor, date}.",
        "json",
    ),
    "element_title": _data(
        "element_title", "Title of the architecture element being decomposed."
    ),
    "interaction_text": _data(
        "interaction_text",
        "Raw interview interaction text to extract durable memory facts from.",
    ),
    # RFC #1002 PR C: the two extra placeholders the memory.extract factory
    # default uses. artifact_context describes the artifact an interaction
    # happened in (id + type) so the extractor can scope facts to it;
    # language is the workspace's content language.
    "artifact_context": _data(
        "artifact_context",
        "Id and artifact type the consolidated interaction happened in; empty "
        "when the interaction is not bound to a single artifact.",
    ),
    "language": _data(
        "language",
        "ISO 639-1 content language of the workspace (Workspace.language).",
    ),
    # Plan B/B5-T2 (#378): the four memory-free ``quality_*`` review slots
    # render ONE artifact through these placeholders. The requirement slot
    # exposes its IEEE-29148 review fields individually; ADR / test case /
    # risk share the serialized field map.
    "artifact_title": _data(
        "artifact_title", "Title of the artifact under quality review."
    ),
    "artifact_description": _data(
        "artifact_description", "Description of the artifact under quality review."
    ),
    "artifact_fields_json": _data(
        "artifact_fields_json",
        "JSON object of the artifact's type-specific fields (ADR, test case, risk).",
        "json",
    ),
    "acceptance_criteria": _data(
        "acceptance_criteria",
        "Acceptance criteria of the requirement under quality review.",
    ),
    "rationale": _data(
        "rationale", "Rationale of the requirement under quality review."
    ),
    "verification_method": _data(
        "verification_method",
        "Verification method of the requirement under quality review.",
    ),
    # --- config (data-driven, admin-editable) ------------------------------
    "max_breadth": _config(
        "max_breadth",
        "Upper bound on child elements the AI may propose per level. Not a "
        "target — the AI decides the real number from the content.",
        "int",
        5,
    ),
    "max_depth": _config(
        "max_depth",
        "Upper bound on decomposition levels the AI may propose in one draft.",
        "int",
        3,
    ),
    "max_requirements_per_need": _config(
        "max_requirements_per_need",
        "Upper bound on requirement drafts derived from one stakeholder need. "
        "Not a target — the AI produces only as many as the need justifies.",
        "int",
        3,
    ),
    # --- config (memory render knobs, Plan A T-A1-6 / PR-A14) --------------
    # These are read by ``memory.context_builder.MemoryRenderConfig`` through
    # ``prompt_resolver._auto_memory_context``; an invalid value falls back to
    # the default here with a WARNING instead of breaking the render.
    "memory_top_k": _config(
        "memory_top_k",
        "Number of memory hits retrieved per searched scope.",
        "int",
        5,
    ),
    "memory_scopes": _config(
        "memory_scopes",
        "Comma list of memory scopes to inject, intersected with the slot's "
        "injection policy. Render order is artifact, workspace, user.",
        "str",
        "artifact,workspace,user",
    ),
    "memory_max_chars": _config(
        "memory_max_chars",
        "Character budget for the rendered memory block; 0 means unlimited. "
        "Truncation is line-wise (whole facts only), never mid-fact.",
        "int",
        0,
    ),
    "memory_format": _config(
        "memory_format",
        "Rendered memory format: 'block' (with provenance), 'compact' (without "
        "provenance) or 'json'.",
        "str",
        "block",
    ),
    "memory_include_dates": _config(
        "memory_include_dates",
        "Whether the provenance line of a memory hit carries the entry date.",
        "bool",
        True,
    ),
    "memory_query_fields": _config(
        "memory_query_fields",
        "Comma list of data variable names that feed the memory search query; "
        "empty means every data value of the slot (the default).",
        "str",
        "",
    ),
    "memory_section_heading": _config(
        "memory_section_heading",
        "Single heading above the whole memory block. Empty keeps the "
        "per-scope headings (Artifact/Workspace/User context).",
        "str",
        "",
    ),
    # Plan B/B5-T4 (#378): advisory score floor of the QUAL-P2 audit rule. Read
    # by ``traceability.audit.rules.quality_score`` through
    # ``resolve_config_values``; a non-numeric or out-of-range stored value
    # falls back to this default instead of disabling the rule.
    # ``var_type="json"`` because it is the only registered type that round-trips
    # a float: ``"str"`` would store the threshold as the *string* "0.6" and
    # ``"int"`` would round it to 0 or 1.
    "quality_min_score": _config(
        "quality_min_score",
        "Advisory quality-score floor (0.0-1.0) for SE-Auditor rule QUAL-P2: "
        "an assessed artifact whose latest successful score is below this value "
        "is reported as a warning. Never blocks a baseline.",
        "json",
        0.6,
    ),
}


def serialize_variable_value(value: Any) -> str:
    """Return the JSON text stored in ``PromptVariable.default_value``."""
    return json.dumps(value)


def deserialize_variable_value(var_type: str, raw: str) -> Any:
    """Return the typed value encoded in *raw* for *var_type*.

    ``"str"`` tolerates a bare, unquoted body so a hand-edited row (or an
    older import) is still readable instead of hard-failing.

    Raises:
        VariableTypeError: Unknown *var_type*, malformed JSON, or a value
            whose Python type does not match *var_type*.
    """
    if var_type not in PROMPT_VARIABLE_TYPES:
        raise VariableTypeError(
            f"Unknown var_type {var_type!r}; expected one of {PROMPT_VARIABLE_TYPES}."
        )
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        if var_type == "str":
            return raw
        raise VariableTypeError(
            f"Value for a {var_type!r} variable is not valid JSON: {raw!r}"
        ) from exc

    if var_type == "int":
        # bool is a subclass of int — reject it explicitly.
        if isinstance(parsed, bool) or not isinstance(parsed, int):
            raise VariableTypeError(f"Expected an int value, got {parsed!r}.")
        return parsed
    if var_type == "bool":
        if not isinstance(parsed, bool):
            raise VariableTypeError(f"Expected a bool value, got {parsed!r}.")
        return parsed
    if var_type == "str":
        return parsed if isinstance(parsed, str) else raw
    return parsed


__all__ = [
    "PROMPT_VARIABLE_DEFAULTS",
    "PromptVariableSpec",
    "VariableTypeError",
    "deserialize_variable_value",
    "serialize_variable_value",
]
