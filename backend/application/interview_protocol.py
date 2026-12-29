"""Interview protocol configuration (Interview-Management-Engine spec §3.1).

Protocols are stored as PromptTemplate rows under the
"interview.protocol.<ArtifactType>" namespace, reusing that model's
existing 3-level override chain (workspace -> tenant-global ->
factory-default) instead of a new model. This module owns the YAML
structure inside a protocol's content and the factory-default registry.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import yaml

from application.attribute_definition_service import (
    AttributeDefinitionNotFound,
    AttributeDefinitionService,
)
from application.base import NotFoundError, ValidationError
from application.interview_multi_protocol import (
    _MULTI_PROTOCOL_FACTORY_DEFAULT,
    _MULTI_PROTOCOL_SLOT,
)
from application.prompt_resolver import _as_uuid
from application.prompt_template_versioning import get_active_template

# All artifact types Spec 1 puts in scope (spec §1) -- everything except
# MainGoal, which stays read-only (matches the MCP surface: only
# main_goal.read/list_versions exist, no write tools).
IN_SCOPE_ARTIFACT_TYPES = (
    "Requirement",
    "ArchitectureElement",
    "StakeholderNeed",
    "Risk",
    "TestCase",
    "Adr",
    "Issue",
    "Goal",
)

#: Real artifact types the interview surface deliberately does not cover.
#: They are *known*, so a request naming one is a domain answer ("not
#: available"), never an "unknown value" error (#1611).
OUT_OF_SCOPE_ARTIFACT_TYPES = ("MainGoal",)

#: Squashed-lowercase name -> canonical artifact type (#1611).
#:
#: The REST body field and the MCP ``interview.start`` parameter used to be a
#: bare string compared against :data:`IN_SCOPE_ARTIFACT_TYPES` by exact
#: equality, so ``requirement``/``need`` were answered with the same "not
#: available" sentence as a typo. Every canonical type has an entry here (the
#: drift guard is ``TestNormalizeArtifactType``); the extra keys are the
#: spellings a client actually sends.
ARTIFACT_TYPE_ALIASES: dict[str, str] = {
    "requirement": "Requirement",
    "requirements": "Requirement",
    "req": "Requirement",
    "architectureelement": "ArchitectureElement",
    "architecture": "ArchitectureElement",
    "arch": "ArchitectureElement",
    "stakeholderneed": "StakeholderNeed",
    "stakeholder": "StakeholderNeed",
    "need": "StakeholderNeed",
    "needs": "StakeholderNeed",
    "risk": "Risk",
    "risks": "Risk",
    "testcase": "TestCase",
    "test": "TestCase",
    "adr": "Adr",
    "adrs": "Adr",
    "issue": "Issue",
    "issues": "Issue",
    "goal": "Goal",
    "goals": "Goal",
    "maingoal": "MainGoal",
}


def artifact_type_key(value: str) -> str:
    """Return the lookup key for *value*: case-insensitive, separator-free.

    ``"Stakeholder Need"``, ``"stakeholder_need"`` and ``"STAKEHOLDER-NEED"``
    all collapse to ``"stakeholderneed"``.
    """
    return "".join(ch for ch in value.casefold() if ch not in " _-")


def normalize_artifact_type(value: Any) -> str | None:
    """Resolve a client-supplied ``artifact_type`` to its canonical name (#1611).

    Accepts the canonical PascalCase names as well as the aliases and
    case/separator variants in :data:`ARTIFACT_TYPE_ALIASES`.

    Args:
        value: The raw request value. ``None`` (and an empty string, which keeps
            the pre-#1611 "not supplied" semantics) pass through unchanged so
            the session-shape gate still reports the mode-specific error.

    Returns:
        The canonical artifact type, or the falsy input unchanged.

    Raises:
        ValidationError: the value names no known artifact type. The exception
            carries ``details=[{"field": "artifact_type", "allowed_values": ...}]``
            — this is a *value* error, deliberately distinct from the
            "known type, no interview protocol" answer
            (:data:`OUT_OF_SCOPE_ARTIFACT_TYPES`).
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise _unknown_artifact_type_error(value)
    stripped = value.strip()
    if not stripped:
        return value
    canonical = ARTIFACT_TYPE_ALIASES.get(artifact_type_key(stripped))
    if canonical is None:
        raise _unknown_artifact_type_error(value)
    return canonical


def _unknown_artifact_type_error(value: Any) -> ValidationError:
    """Build the 400 ``VALIDATION_ERROR`` for an unrecognised ``artifact_type``.

    The value is echoed truncated: an error message is not a place to reflect
    an arbitrarily large payload back to the caller.
    """
    allowed = list(IN_SCOPE_ARTIFACT_TYPES)
    shown = repr(value)
    if len(shown) > 64:
        shown = shown[:61] + "..."
    exc = ValidationError(
        f"Unknown artifact_type {shown}; allowed values: {', '.join(allowed)}."
    )
    exc.details = [{"field": "artifact_type", "allowed_values": allowed}]
    return exc


class ProtocolValidationError(Exception):
    """Raised when protocol YAML is malformed or violates the schema."""


@dataclass
class ProtocolField:
    name: str
    type: str = "text"
    choices: list[str] | None = None
    #: H-156: whether ``_current_phase_and_missing`` blocks on this field.
    #: Elicitation *preferences* (``_SE_ELICIT_PREFERENCES``) are declared in
    #: the protocol so the interview asks for them, but must not gate
    #: formalize() -- that is the whole difference between "the artifact is
    #: invalid without it" and "the interview should ask". Defaults to True
    #: so every existing protocol keeps its exact behaviour.
    required: bool = True


@dataclass
class ProtocolPhase:
    name: str
    required_fields: list[ProtocolField] = field(default_factory=list)
    prompt_fragment: str = ""


@dataclass
class ProtocolConfig:
    phases: list[ProtocolPhase]


_VALID_FIELD_TYPES = {"text", "textarea", "enum", "number"}


def parse_protocol_yaml(content: str) -> ProtocolConfig:
    """Parse and validate a protocol's YAML content.

    Raises:
        ProtocolValidationError: malformed YAML, missing required keys, or
            an ``enum`` field without ``choices``.
    """
    try:
        raw: Any = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise ProtocolValidationError(f"Invalid YAML: {exc}") from exc

    if not isinstance(raw, dict) or "phases" not in raw:
        raise ProtocolValidationError("Protocol YAML must have a top-level 'phases' list.")

    raw_phases = raw["phases"]
    if not isinstance(raw_phases, list) or not raw_phases:
        raise ProtocolValidationError(
            "Protocol YAML 'phases' must be a non-empty list of phases."
        )

    phases = []
    for raw_phase in raw_phases:
        if not isinstance(raw_phase, dict):
            raise ProtocolValidationError("Each phase must be a dict, not a list item or scalar.")
        phase_name = raw_phase.get("name")
        if not isinstance(phase_name, str) or not phase_name:
            raise ProtocolValidationError("Each phase needs a 'name'.")
        raw_fields = raw_phase.get("required_fields") or []
        fields = []
        for raw_field in raw_fields:
            if not isinstance(raw_field, dict):
                raise ProtocolValidationError("Each required_field must be a dict.")
            field_name = raw_field.get("name")
            if not isinstance(field_name, str) or not field_name:
                raise ProtocolValidationError("Each required_field needs a 'name'.")
            field_type = raw_field.get("type", "text")
            if field_type not in _VALID_FIELD_TYPES:
                raise ProtocolValidationError(
                    f"Unknown field type {field_type!r} for field {field_name!r}."
                )
            choices = raw_field.get("choices")
            if choices is not None and (
                not isinstance(choices, (list, tuple))
                or not all(isinstance(choice, str) for choice in choices)
            ):
                raise ProtocolValidationError(
                    f"Field {field_name!r} 'choices' must be a list or tuple of strings."
                )
            if field_type == "enum" and not choices:
                raise ProtocolValidationError(
                    f"Field {field_name!r} has type 'enum' but no 'choices'."
                )
            required = raw_field.get("required", True)
            if not isinstance(required, bool):
                raise ProtocolValidationError(
                    f"Field {field_name!r} 'required' must be a bool."
                )
            fields.append(
                ProtocolField(
                    name=field_name,
                    type=field_type,
                    choices=choices,
                    # H-156: a protocol may declare a field as elicited but
                    # not required (``required: false``); it stays answerable
                    # but no longer gates the phase's completion.
                    required=required,
                )
            )
        prompt_fragment = raw_phase.get("prompt_fragment", "")
        if not isinstance(prompt_fragment, str):
            raise ProtocolValidationError(
                f"Phase {phase_name!r} 'prompt_fragment' must be a string."
            )
        phases.append(
            ProtocolPhase(
                name=phase_name,
                required_fields=fields,
                prompt_fragment=prompt_fragment,
            )
        )
    return ProtocolConfig(phases=phases)


# Extra elicitation fields a type needs beyond title+rationale, because its
# create_X() service method declares them without a default. Keyed by
# artifact type; every type not listed keeps the two-field default. This is
# tier-3 (get_protocol's hardcoded factory fallback) -- reached only when no
# admin override (tier 1) and no attribute-definition ai_elicit coverage
# (tier 2, protocol_from_definition) exists yet, e.g. a fresh
# workspace/tenant before bootstrap_attribute_definitions has run.
#
# TIER-2 TWIN: every entry here needs a matching one in
# ``bootstrap_attribute_definitions.PER_ITEM_TYPE_AI_ELICIT_FIELDS``, which is
# what a bootstrapped tenant -- i.e. every real deployment, self_init runs the
# bootstrap per tenant -- actually resolves. Fixing only this dict makes the
# regression test pass and leaves production broken.
#
# Risk: RiskService.create_risk(workspace_id, title, probability, impact, ctx)
# -- probability/impact have no default, so a Risk interview that never asks
# for them produces a session formalize() can only reject.
# Adr needs `description`, which the rationale -> description alias in
# interview_artifact_adapters.build_adapter_fields already supplies.
# Requirement (#272): the SE attributes #272 is about. Unlike Risk's, they all
# have a service default, so this is not a formalize() *necessity* -- it is the
# point of the interview: without them every Requirement it creates has an
# empty SE tail. Listing them here makes them protocol fields (the interview
# asks for them and formalize() waits for the answers, exactly like title);
# the attribute-definition create gate is a different axis and stays untouched
# (`required` remains false, see introspect_core_attributes' docstring).
_EXTRA_REQUIRED_FIELDS: dict[str, str] = {
    # Genuinely required by the create signature (no default). The guard test
    # `test_default_protocol_extras_are_required_in_the_field_contract` proves
    # every name here is ``required`` in `artifact_field_contract`, so this is
    # not a second, free-standing required list.
    "Risk": (
        "      - name: probability\n"
        "        type: enum\n"
        "        choices: [low, medium, high]\n"
        "      - name: impact\n"
        "        type: enum\n"
        "        choices: [low, medium, high]\n"
    ),
}

#: Elicitation *preferences*: fields a Requirement interview should ask for even
#: though the create signature defaults them (so formalize() does not block on
#: them). They are deliberately NOT in `_EXTRA_REQUIRED_FIELDS`; the difference
#: between "the artifact is invalid without it" and "the interview should ask"
#: stays visible.
_SE_ELICIT_PREFERENCES: dict[str, str] = {
    "Requirement": (
        "      - name: acceptance_criteria\n"
        "        type: textarea\n"
        "        required: false\n"
        "      - name: verification_method\n"
        "        type: enum\n"
        "        required: false\n"
        "        choices: [Test, Review, Analysis, Inspection, Demonstration]\n"
    ),
}


def _default_protocol_yaml(artifact_type: str) -> str:
    """A minimal, valid factory default: one elicitation phase asking for
    title + rationale (+ any type-specific fields whose create_X() service
    method has no default, see _EXTRA_REQUIRED_FIELDS), then approval and
    formalization with no extra fields. Workspaces that need more override
    this via prompt_template.* (same mechanism as the other 7 derivation
    prompt types)."""
    return (
        "phases:\n"
        "  - name: elicitation\n"
        "    required_fields:\n"
        "      - name: title\n"
        "        type: text\n"
        "      - name: rationale\n"
        "        type: textarea\n"
        f"{_EXTRA_REQUIRED_FIELDS.get(artifact_type, '')}"
        f"{_SE_ELICIT_PREFERENCES.get(artifact_type, '')}"
        f"    prompt_fragment: \"Elicit the {artifact_type}'s title and rationale.\"\n"
        "  - name: approval\n"
        f"    prompt_fragment: \"Present the drafted {artifact_type} for approval.\"\n"
        "  - name: formalization\n"
        "    prompt_fragment: \"Confirm and formalize.\"\n"
    )


# Single canonical registry, same pattern as ai_derivation_service.PROMPT_TEMPLATE_DEFAULTS
# (mcp_server.tools.prompt_template reads factory defaults from exactly one
# place per family so every read path agrees). The free-running multi-artifact
# chat registers its factory default here too so the existing
# Workspace -> Tenant -> Factory resolver chain (try_resolve_template_content)
# picks it up identically to the 8 single-type slots. Module-level import of
# interview_multi_protocol is safe: prompt_slots imports this module lazily
# inside get_prompt_slots(), so no import cycle closes.
INTERVIEW_PROTOCOL_DEFAULTS: dict[str, str] = {
    **{
        f"interview.protocol.{artifact_type}": _default_protocol_yaml(artifact_type)
        for artifact_type in IN_SCOPE_ARTIFACT_TYPES
    },
    _MULTI_PROTOCOL_SLOT: _MULTI_PROTOCOL_FACTORY_DEFAULT,
}


#: Attribute type -> protocol field type. The protocol validator accepts only
#: text/textarea/enum/number, so the richer attribute vocabulary is narrowed:
#: multi-enum keeps its choices as a single-select, and the reference-shaped
#: types degrade to free text rather than being dropped (the interview asks for
#: them in prose and formalize() resolves them).
_ATTRIBUTE_TO_PROTOCOL_TYPE = {
    "text": "text",
    "textarea": "textarea",
    "number": "number",
    "enum": "enum",
    "multi-enum": "enum",
    "boolean": "text",
    "date": "text",
    "reference": "text",
    "user": "text",
}

#: #2043: ``ArchitectureElement.parent_id`` is a reference-shaped attribute
#: that the protocol degrades to free text. The generic "Elicit the ..."
#: fragment gives the host/LLM no rule for that text, so the field was filled
#: with a guess (or left out) and every second element was rejected by I5 as a
#: forbidden second root. Append the rule to the elicitation phase so the
#: answer is an actionable id -- or an explicit blank, which is the documented
#: way to ask for the single root (I5 still rejects a blank when a root exists).
_PARENT_ID_PROMPT_HINT = (
    " For 'parent_id', ask for the id of an existing ArchitectureElement to "
    "attach this element under it; leave it blank to create the single root "
    "(blank is rejected by invariant I5 when the workspace already has one)."
)


def _attributes_by_section(
    attributes: list[dict], artifact_type: str
) -> dict[str, list[dict]]:
    """Classify the elicitable attributes of *attributes* by section.

    Non-elicitable and view-only widget attributes are skipped; an elicitable
    widget whose bound fields are not elicitable, an unsupported attribute
    type, and a definition with no elicitable attribute are each rejected with
    the same :class:`ProtocolValidationError` messages as the inline code this
    helper was extracted from (byte-for-byte unchanged).
    """
    by_section: dict[str, list[dict]] = {}
    for attribute in attributes:
        if not isinstance(attribute, dict):
            raise ProtocolValidationError(
                f"Attribute of {artifact_type!r} must be a mapping, got "
                f"{type(attribute).__name__}."
            )
        if not attribute.get("ai_elicit"):
            continue
        name = attribute.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ProtocolValidationError(
                f"Elicitable attribute of {artifact_type!r} is missing a "
                "non-empty 'name'."
            )
        attribute_type = attribute.get("type")
        if attribute_type == "widget":
            # Issue #1991: a widget is a VIEW over core fields (ADR's
            # `decision_record` renders description/context/consequences), not
            # an interview question itself. Its bound fields are separate
            # attributes in the same definition and are processed in their own
            # right, so the widget entry is skipped deliberately -- but only
            # when at least one bound field really is elicitable. Otherwise
            # the definition is broken: reject it explicitly instead of
            # silently dropping the only attribute asked for.
            bound = attribute.get("fields") or []
            if any(
                isinstance(candidate, dict)
                and candidate is not attribute
                and candidate.get("name") in bound
                and candidate.get("ai_elicit")
                for candidate in attributes
            ):
                continue
            raise ProtocolValidationError(
                f"Widget {name!r} of {artifact_type!r} is marked "
                "ai_elicit but none of its bound fields is elicitable; "
                "an interview cannot ask a widget."
            )
        if attribute_type not in _ATTRIBUTE_TO_PROTOCOL_TYPE:
            # Previously `.get(type, "text")` silently downgraded an unknown
            # type to free text, so a misconfigured definition produced a
            # broken interview instead of a readable error. Reject explicitly.
            raise ProtocolValidationError(
                f"Attribute {name!r} of {artifact_type!r} has "
                f"unsupported type {attribute_type!r} for an interview field."
            )
        section = attribute.get("section")
        if not isinstance(section, str) or not section.strip():
            raise ProtocolValidationError(
                f"Attribute {name!r} of {artifact_type!r} is missing a "
                "non-empty 'section'."
            )
        by_section.setdefault(section, []).append(attribute)

    if not by_section:
        raise ProtocolValidationError(
            f"No attribute of artifact_type={artifact_type!r} is marked "
            f"ai_elicit; nothing to interview for."
        )
    return by_section


def _phases_from_sections(
    by_section: dict[str, list[dict]], artifact_type: str
) -> list[ProtocolPhase]:
    """Build elicitation phases from *by_section*, then approval/formalization.

    The emitted :class:`ProtocolPhase` objects (names, field types/choices,
    prompt fragments and order) are byte-for-byte identical to the inline code
    this helper was extracted from.
    """
    phases: list[ProtocolPhase] = []
    for section, section_attributes in by_section.items():
        fields = []
        for attribute in section_attributes:
            field_type = _ATTRIBUTE_TO_PROTOCOL_TYPE[attribute["type"]]
            choices = (
                [o["value"] for o in attribute["options"]]
                if field_type == "enum"
                else None
            )
            fields.append(
                ProtocolField(name=attribute["name"], type=field_type, choices=choices)
            )
        prompt = (
            f"Elicit the {artifact_type}'s {section} attributes: "
            f"{', '.join(f.name for f in fields)}."
        )
        if artifact_type == "ArchitectureElement" and any(
            f.name == "parent_id" for f in fields
        ):
            prompt += _PARENT_ID_PROMPT_HINT
        phases.append(
            ProtocolPhase(
                name=section,
                required_fields=fields,
                prompt_fragment=prompt,
            )
        )

    phases.append(
        ProtocolPhase(
            name="approval",
            required_fields=[],
            prompt_fragment=f"Present the drafted {artifact_type} for approval.",
        )
    )
    phases.append(
        ProtocolPhase(
            name="formalization", required_fields=[], prompt_fragment="Confirm and formalize."
        )
    )
    return phases


def protocol_from_definition(
    attributes: list[dict], artifact_type: str
) -> ProtocolConfig:
    """Derive an interview protocol from a resolved attribute definition.

    Spec section 7: elicitation phases ARE the definition's sections, in the
    definition's order; a phase's required fields are that section's
    ``ai_elicit=true`` attributes. ``approval`` and ``formalization`` are
    appended unchanged so the engine's phase machine is untouched.

    Resolves audit finding L2.2 as a side effect: the hardcoded default only
    ever elicited title + rationale for every type.

    Raises:
        ProtocolValidationError: the definition marks no attribute as
            ``ai_elicit`` — an interview with nothing to ask is not usable, and
            silently returning an empty protocol would strand the session.
    """
    by_section = _attributes_by_section(attributes, artifact_type)

    phases = _phases_from_sections(by_section, artifact_type)
    return ProtocolConfig(phases=phases)


def _validate_protocol_config(config: ProtocolConfig) -> ProtocolConfig:
    """Apply the same structural checks :func:`parse_protocol_yaml` gets for
    free while parsing raw YAML, to a :class:`ProtocolConfig` built some other
    way (I-3: tier 2's ``protocol_from_definition`` output used to skip this
    entirely, unlike tiers 1/3). Not currently reachable -- ``normalize_attribute``
    already rejects an enum with no options before a definition can be saved
    -- but keeps tier 2 honest as the attribute vocabulary grows.
    """
    if not config.phases:
        raise ProtocolValidationError("Protocol must have a non-empty 'phases' list.")
    for phase in config.phases:
        for protocol_field in phase.required_fields:
            if protocol_field.type not in _VALID_FIELD_TYPES:
                raise ProtocolValidationError(
                    f"Unknown field type {protocol_field.type!r} for field "
                    f"{protocol_field.name!r}."
                )
            if protocol_field.type == "enum" and not protocol_field.choices:
                raise ProtocolValidationError(
                    f"Field {protocol_field.name!r} has type 'enum' but no 'choices'."
                )
    return config


def get_protocol(ctx, artifact_type: str, workspace_id) -> ProtocolConfig:
    """Resolve the effective protocol for *artifact_type* in *workspace_id*.

    Resolution order (spec section 7):
      1. an explicit ``interview.protocol.<ArtifactType>`` PromptTemplate row
         (workspace, then tenant-global) — an admin who wrote a protocol by
         hand keeps it;
      2. the attribute definition's ``ai_elicit`` attributes;
      3. the hardcoded factory default (``INTERVIEW_PROTOCOL_DEFAULTS``), for
         a workspace with no definition yet, or an artifact_type outside the
         registry.

    Tier 1 is queried directly via :func:`get_active_template` rather than
    ``application.prompt_resolver.try_resolve_template_content``: that
    resolver's own last-resort fallback IS ``INTERVIEW_PROTOCOL_DEFAULTS``
    (via ``prompt_slots.get_slot_default``), so for every one of the 8
    in-scope artifact types it never actually returns ``None`` — it would
    always resolve to the hardcoded factory default before tier 2 got a
    chance to run, permanently hiding the attribute-definition-derived
    protocol behind the very fallback it is meant to replace. Querying the
    two ``PromptTemplate`` scopes directly distinguishes "an admin wrote an
    override" from "nothing configured, use the wider fallback chain".
    """
    name = f"interview.protocol.{artifact_type}"
    # I-2: get_active_template() filters a UUIDField by workspace_id as-is;
    # unlike tier 2 (guarded by _workspace_preset), a malformed id used to
    # reach Django's ORM raw and crash with an unhandled ValidationError
    # (500) instead of the 404 issue #271 established for every other
    # "bad workspace id" case. Coerce with the same helper prompt_resolver.py
    # itself uses for the identical filter, before either tier touches it.
    try:
        workspace_id = _as_uuid(workspace_id)
    except (ValueError, AttributeError) as exc:
        raise NotFoundError(
            f"No workspace {workspace_id!r} in the active tenant"
        ) from exc

    row = None
    if workspace_id is not None:
        row = get_active_template(tenant_id=ctx.tenant_id, name=name, workspace_id=workspace_id)
    if row is None:
        row = get_active_template(tenant_id=ctx.tenant_id, name=name, workspace_id=None)
    if row is not None:
        return parse_protocol_yaml(row.content)

    try:
        attributes = AttributeDefinitionService().elicit_attributes(
            ctx, artifact_type, workspace_id
        )
        protocol = protocol_from_definition(attributes, artifact_type)
        # I-3: tier 1 (parse_protocol_yaml) and tier 3 (below) both validate
        # phase/field structure; tier 2 built a ProtocolConfig by hand and
        # returned it unchecked. Run the same checks explicitly, inside this
        # try so a validation failure here falls through to the tier-3
        # default exactly like protocol_from_definition's own
        # ProtocolValidationError already does, instead of propagating.
        return _validate_protocol_config(protocol)
    except AttributeDefinitionNotFound as exc:
        # I-1: _workspace_preset (attribute_definition_service.py) raises
        # this same exception for two cases it cannot otherwise tell apart:
        # "no such workspace" and "workspace exists, nothing bootstrapped
        # yet". Only its own raise site's message names the former ("No
        # workspace '...' in the active tenant"); every other raise site
        # (workspace_definition_store.py, global_definition_store.py) talks
        # about a missing *definition*, never a missing *workspace*. A
        # nonexistent workspace should 404 like every other artifact lookup
        # instead of silently degrading to the factory-default protocol; a
        # narrow message check here does that without widening
        # _workspace_preset's already-hardened (Task 7/10/11) contract.
        # No cleaner distinction exists without changing that contract, so
        # this stays a targeted string check rather than a new exception type.
        if str(exc).startswith("No workspace "):
            raise NotFoundError(str(exc)) from exc
    except ProtocolValidationError:
        pass

    default_content = INTERVIEW_PROTOCOL_DEFAULTS.get(name)
    if default_content is None:
        raise ProtocolValidationError(
            f"No interview protocol configured or defaulted for artifact_type={artifact_type!r}."
        )
    return parse_protocol_yaml(default_content)
