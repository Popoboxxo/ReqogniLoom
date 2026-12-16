"""Shared ReqIF 1.2 attribute contract for export and import.

Single source of truth for the deterministic ReqIF identifiers
(``SPEC-OBJECT-TYPE`` and ``ATTR-*`` names) and the per-type known-attribute
sets both services agree on. Constants only — no logic, no ORM imports and no
``reqif`` package import, so this module stays importable when the optional
``reqif`` dependency is unavailable (issue #131) and creates no import cycles.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Stable, deterministic ReqIF identifiers
# ---------------------------------------------------------------------------

_SPEC_OBJECT_TYPE_NEED = "ST-StakeholderNeed"
_SPEC_OBJECT_TYPE_REQUIREMENT = "ST-Requirement"
# D14d: TestCase and Icd as standard-conformant SPEC-OBJECTs.
_SPEC_OBJECT_TYPE_TESTCASE = "ST-TestCase"
_SPEC_OBJECT_TYPE_ICD = "ST-Icd"

_ATTR_UID = "ATTR-UID"
_ATTR_TITLE = "ATTR-TITLE"
_ATTR_DESCRIPTION = "ATTR-DESCRIPTION"
_ATTR_STATUS = "ATTR-STATUS"
_ATTR_CATEGORY = "ATTR-CATEGORY"
_ATTR_CUSTOM_FIELDS = "ATTR-CUSTOM-FIELDS"
_ATTR_VERIFICATION_METHOD = "ATTR-VERIFICATION-METHOD"
_ATTR_MOSCOW_PRIORITY = "ATTR-MOSCOW-PRIORITY"
#: P2/V4/V5 — the Requirement's tier: stable ladder key plus the ladder's
#: display label. Requirement-only (a StakeholderNeed carries no tier).
_ATTR_TIER_KEY = "ATTR-TIER-KEY"
_ATTR_TIER_NAME = "ATTR-TIER-NAME"

# D14d: TestCase-only attributes (all STRING, JSON-encoded where structured).
_ATTR_TEST_TYPE = "ATTR-TEST-TYPE"
_ATTR_SCENARIO_KIND = "ATTR-SCENARIO-KIND"
_ATTR_STEPS_JSON = "ATTR-STEPS-JSON"
_ATTR_ORIGIN = "ATTR-ORIGIN"
_ATTR_REVIEWED = "ATTR-REVIEWED"
_ATTR_TEST_SUSPECT = "ATTR-TEST-SUSPECT"

# D14d: Icd-only attributes (all STRING, JSON-encoded where structured).
_ATTR_ICD_NAME = "ATTR-ICD-NAME"
_ATTR_ICD_SOURCE_ELEMENT = "ATTR-ICD-SOURCE-ELEMENT"
_ATTR_ICD_TARGET_ELEMENT = "ATTR-ICD-TARGET-ELEMENT"
_ATTR_ICD_DIRECTION = "ATTR-ICD-DIRECTION"
_ATTR_ICD_INTERFACE_TYPE = "ATTR-ICD-INTERFACE-TYPE"
_ATTR_ICD_SEMANTIC_DESCRIPTION = "ATTR-ICD-SEMANTIC-DESCRIPTION"
_ATTR_ICD_PRECONDITIONS = "ATTR-ICD-PRECONDITIONS"
_ATTR_ICD_POSTCONDITIONS = "ATTR-ICD-POSTCONDITIONS"
_ATTR_ICD_INVARIANTS = "ATTR-ICD-INVARIANTS"
_ATTR_ICD_CURRENT_REVISION = "ATTR-ICD-CURRENT-REVISION"

# P3: additional Requirement attributes published by the standard-conformant
# ReqIF mapping.
_ATTR_LEVEL = "ATTR-LEVEL"
_ATTR_COMPLEXITY_FIBONACCI = "ATTR-COMPLEXITY-FIBONACCI"
_ATTR_SUSPECT = "ATTR-SUSPECT"

# ---------------------------------------------------------------------------
# Known ATTR-* identifiers per SPEC-OBJECT-TYPE
# ---------------------------------------------------------------------------
# Mirrors the SpecAttributeDefinition lists in reqif_export_service. Anything
# else imported on a SPEC-OBJECT is preserved in custom_fields instead.

_NEED_KNOWN_ATTRS = frozenset(
    {
        _ATTR_UID,
        _ATTR_TITLE,
        _ATTR_DESCRIPTION,
        _ATTR_STATUS,
        _ATTR_CATEGORY,
        _ATTR_CUSTOM_FIELDS,
        _ATTR_MOSCOW_PRIORITY,
    }
)
_REQUIREMENT_KNOWN_ATTRS = frozenset(
    {
        _ATTR_UID,
        _ATTR_TITLE,
        _ATTR_DESCRIPTION,
        _ATTR_STATUS,
        _ATTR_CATEGORY,
        _ATTR_CUSTOM_FIELDS,
        _ATTR_VERIFICATION_METHOD,
        _ATTR_TIER_KEY,
        _ATTR_LEVEL,
        _ATTR_COMPLEXITY_FIBONACCI,
        _ATTR_SUSPECT,
    }
)
# D14d: TestCase / Icd attribute sets mirrored from reqif_export_service.
_TESTCASE_KNOWN_ATTRS = frozenset(
    {
        _ATTR_UID,
        _ATTR_TITLE,
        _ATTR_DESCRIPTION,
        _ATTR_STATUS,
        _ATTR_CUSTOM_FIELDS,
        _ATTR_TEST_TYPE,
        _ATTR_SCENARIO_KIND,
        _ATTR_STEPS_JSON,
        _ATTR_ORIGIN,
        _ATTR_REVIEWED,
        _ATTR_TEST_SUSPECT,
    }
)
_ICD_KNOWN_ATTRS = frozenset(
    {
        _ATTR_UID,
        _ATTR_TITLE,
        _ATTR_DESCRIPTION,
        _ATTR_STATUS,
        _ATTR_CUSTOM_FIELDS,
        _ATTR_ICD_NAME,
        _ATTR_ICD_SOURCE_ELEMENT,
        _ATTR_ICD_TARGET_ELEMENT,
        _ATTR_ICD_DIRECTION,
        _ATTR_ICD_INTERFACE_TYPE,
        _ATTR_ICD_SEMANTIC_DESCRIPTION,
        _ATTR_ICD_PRECONDITIONS,
        _ATTR_ICD_POSTCONDITIONS,
        _ATTR_ICD_INVARIANTS,
        _ATTR_ICD_CURRENT_REVISION,
    }
)
