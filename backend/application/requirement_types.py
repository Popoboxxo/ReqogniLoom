"""The closed value domain of ``Requirement.type`` (#2441).

``Requirement.type`` is the SE-mask classification (REQ-L3-RF003-005) and its
only valid values are the members of :class:`persistence.models.RequirementType`
(``SyReq`` | ``UseCase`` | ``FeatureReq``). The REST serializer and the MCP
schema both declare that enum, but the *service* did not validate it - and the
service is the single entry point every transport funnels through, so a
suggestion payload carrying a semantic label like ``"functional"`` reached
``Requirement.objects.create`` and blew up later (HTTP 500 on accept, #2441).

Two callers with deliberately different policies share this module:

* the domain boundary (:meth:`RequirementService.create_requirement` and the
  suggestion accept adapter) is **strict**: an unknown value is rejected, not
  rewritten, because silently changing a caller's classification is worse than
  a 400 that names the field.
* ``suggestion.capture`` is **lenient**: the value comes from an LLM, and a
  semantic class (``functional``, ``use case``, ...) is a meaningful hint that
  maps onto the wire type. Unknown values are dropped there so the proposal
  keeps its title/description instead of being discarded wholesale.
"""
from __future__ import annotations

from persistence.models import RequirementType

__all__ = [
    "REQUIREMENT_TYPE_ALIASES",
    "REQUIREMENT_TYPES",
    "is_requirement_type",
    "normalize_requirement_type",
]

#: Every valid ``Requirement.type`` value, in declaration order.
REQUIREMENT_TYPES: tuple[str, ...] = tuple(
    choice.value for choice in RequirementType
)

#: Semantic labels an LLM (or a human) uses for the same classification,
#: keyed by their casefolded spelling. A non-functional requirement is still a
#: system requirement on the wire: the enum classifies the *specification
#: level*, not the requirement's quality category.
REQUIREMENT_TYPE_ALIASES: dict[str, str] = {
    "functional": "SyReq",
    "non-functional": "SyReq",
    "non functional": "SyReq",
    "nonfunctional": "SyReq",
    "system": "SyReq",
    "system requirement": "SyReq",
    "use case": "UseCase",
    "use-case": "UseCase",
    "usecase": "UseCase",
    "feature": "FeatureReq",
    "feature requirement": "FeatureReq",
}


def is_requirement_type(value: object) -> bool:
    """Whether *value* is exactly one of :data:`REQUIREMENT_TYPES`."""
    return isinstance(value, str) and value in REQUIREMENT_TYPES


def normalize_requirement_type(value: object) -> str | None:
    """Return the canonical type for *value*, or ``None`` when it is unknown.

    Exact enum members are returned unchanged (case-sensitively, because the
    wire enum is case-sensitive); known semantic aliases are mapped through
    :data:`REQUIREMENT_TYPE_ALIASES`.
    """
    if is_requirement_type(value):
        return str(value)
    if not isinstance(value, str):
        return None
    return REQUIREMENT_TYPE_ALIASES.get(value.strip().casefold())
