"""ReqogniLoom delegation provider for Hermes (``delegation.backend: reqogniloom``).

Hermes core owns the whole subagent lifecycle (spawning, isolation, depth and
concurrency limits, background runs, results). A *delegation provider* only
answers "which route does this task take", the same seam
``advanced-delegation`` uses (``ctx.register_delegation_provider``, Hermes
>= 0.22.5).

Our options are the ReqogniLoom **agent roles**, not arbitrary models: the
orchestrator picks a role for a subagent (requirements, architect, tester,
risk, ccb, support) and the role's configured route decides which model runs
it. Only role names and their descriptions ever reach the model -- provider,
model id, endpoint and key never become tool parameters.

Settings live in the Hermes ``config.yaml``::

    delegation:
      backend: reqogniloom
      backends:
        reqogniloom:
          options:
            - name: tester          # one of ROLE_CATALOG
              provider: opencode-go
              model: <model>
              description: "Optional override of the role's default text."
          default: requirements

A role without a route is not offered (an option that routes nowhere is
noise). The module imports ``agent.delegation_provider`` only when the host
actually registers a provider, so the rest of the plugin keeps working on
older Hermes cores.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)

BACKEND = "reqogniloom"
SETTINGS_PATH = f"delegation.backends.{BACKEND}"
PARAMETER = "option"

#: Route keys copied into a resolved route (same meaning as the matching
#: Hermes ``delegation.*`` fields). Credentials stay in the provider's normal
#: credential store; an inline key is the user's own config choice.
ROUTE_FIELDS = (
    "provider",
    "model",
    "base_url",
    "api_key",
    "api_mode",
    "reasoning_effort",
    "service_tier",
)

#: The shipped agent roles and their one-line purpose (English, like the
#: distributed agent template pack). Keep in sync with
#: ``docs/agent-templates/*.md`` -- the names are the model-facing contract.
ROLE_CATALOG: tuple[tuple[str, str], ...] = (
    (
        "requirements",
        "Capture stakeholder needs and derive/decompose requirements (V-Modell L0-L3).",
    ),
    (
        "architect",
        "Architecture elements, interfaces (ICD) and system decomposition.",
    ),
    (
        "tester",
        "Derive test cases and test plans, record test-run results.",
    ),
    (
        "risk",
        "Identify risks and link them to the requirements/architecture they threaten.",
    ),
    (
        "ccb",
        "ADRs, issues, change requests, Change Control Board decisions and baselines.",
    ),
    (
        "support",
        "Classify ReqogniLoom defects and file structured GitHub issues.",
    ),
)

ROLE_NAMES: tuple[str, ...] = tuple(name for name, _ in ROLE_CATALOG)

_warned: set[str] = set()


def _warn_once(message: str, *args: Any) -> None:
    """``task_parameters``/``route_task`` run per session build and per task."""
    text = message % args
    if text not in _warned:
        _warned.add(text)
        logger.warning(text)


def _text(entry: Mapping[str, Any], key: str) -> str:
    value = entry.get(key)
    return " ".join(value.split()) if isinstance(value, str) else ""


def settings_for(config: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Return ``delegation.backends.reqogniloom`` from a Hermes config mapping."""
    current: Any = config or {}
    for part in ("delegation", "backends", BACKEND):
        if not isinstance(current, Mapping):
            return {}
        current = current.get(part, {})
    return current if isinstance(current, Mapping) else {}


def configured_options(settings: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """``{role: {description, route}}`` for every role that has a route.

    Malformed entries are skipped; unknown role names are ignored with one
    warning (the catalogue is code, not user input).
    """
    overrides: dict[str, Mapping[str, Any]] = {}
    raw = settings.get("options")
    if raw is not None and not isinstance(raw, list):
        _warn_once(
            "%s.options must be a list of {name, provider/model, ...} entries; ignoring it.",
            SETTINGS_PATH,
        )
    elif isinstance(raw, list):
        for index, entry in enumerate(raw):
            if not isinstance(entry, Mapping):
                _warn_once("%s.options[%d] is not a mapping; skipped.", SETTINGS_PATH, index)
                continue
            name = _text(entry, "name")
            if not name:
                _warn_once("%s.options[%d] has no name; skipped.", SETTINGS_PATH, index)
                continue
            if name not in ROLE_NAMES:
                _warn_once(
                    "%s.options[%d] names unknown role %r; known: %s",
                    SETTINGS_PATH,
                    index,
                    name,
                    list(ROLE_NAMES),
                )
                continue
            overrides[name] = entry

    options: dict[str, dict[str, Any]] = {}
    for name, default_description in ROLE_CATALOG:
        entry = overrides.get(name, {})
        route = {
            key: entry[key].strip()
            for key in ROUTE_FIELDS
            if isinstance(entry.get(key), str) and entry[key].strip()
        }
        if not route:
            continue
        options[name] = {
            "description": _text(entry, "description") or default_description,
            "route": route,
        }
    return options


class ReqogniLoomRouting:
    """The provider logic, independent of the Hermes base class.

    Kept as a plain mixin so the tests exercise it without a Hermes core
    installed; :func:`build_provider` combines it with the real
    ``DelegationProvider`` when the host has one.
    """

    @property
    def name(self) -> str:
        return BACKEND

    @property
    def display_name(self) -> str:
        return "ReqogniLoom"

    @property
    def summary(self) -> str:
        return "The agent picks a ReqogniLoom agent role for each subagent."

    def settings(self, config: Mapping[str, Any]) -> Mapping[str, Any]:
        return settings_for(config)

    def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        options = configured_options(self.settings(config))
        if not options:
            return {}
        lines = [
            "Which ReqogniLoom agent role runs this subagent. Omit for the default route.",
            *(f"{name}: {option['description']}" for name, option in options.items()),
        ]
        return {
            PARAMETER: {
                "type": "string",
                "enum": list(options),
                "description": "\n".join(lines),
            }
        }

    def description(self, config: Mapping[str, Any]) -> str:
        if not configured_options(self.settings(config)):
            return ""
        return (
            "Each task may set `option` to run that subagent as one of the listed "
            "ReqogniLoom agent roles."
        )

    def route_task(
        self, task: Mapping[str, Any], config: Mapping[str, Any]
    ) -> dict[str, Any]:
        settings = self.settings(config)
        options = configured_options(settings)
        chosen = task.get(PARAMETER)
        if not chosen:
            default = settings.get("default")
            chosen = default.strip() if isinstance(default, str) else ""
            if chosen and chosen not in options:
                _warn_once(
                    "%s.default %r is not a configured option; tasks without an option "
                    "use the parent route.",
                    SETTINGS_PATH,
                    chosen,
                )
                chosen = ""
        if not chosen:
            return {}  # the parent's route
        if chosen not in options:
            # The enum is pinned at session build while config is live: a
            # removed option can still be named by a task.
            _warn_once(
                "%s has no option %r any more; this task uses the parent route.",
                SETTINGS_PATH,
                chosen,
            )
            return {}
        return {**options[chosen]["route"], "label": chosen}


def build_provider() -> Any:
    """Return the provider instance, or raise ``ModuleNotFoundError``.

    The import is the feature probe: an older Hermes has no
    ``agent.delegation_provider``, and the caller degrades instead of failing.
    """
    from agent.delegation_provider import DelegationProvider

    class ReqogniLoomDelegationProvider(ReqogniLoomRouting, DelegationProvider):
        """``delegation.backend: reqogniloom`` (see the module docstring)."""

    return ReqogniLoomDelegationProvider()


def register_provider(ctx: Any) -> bool:
    """Register the provider on *ctx*; return whether it was registered.

    Three independent degradations, none of which may break the plugin:
    the host has no delegation seam (old Hermes), the ``agent.delegation_provider``
    module is missing, or the host refuses the provider.
    """
    register = getattr(ctx, "register_delegation_provider", None)
    if not callable(register):
        return False
    try:
        register(build_provider())
    except ModuleNotFoundError as exc:
        # The missing module is "agent" when nothing of the package exists,
        # or "agent.delegation_provider" on a core that has the package only.
        if exc.name not in ("agent", "agent.delegation_provider"):
            raise
        logger.warning(
            "reqogniloom: this Hermes has no pluggable delegation providers "
            "(agent.delegation_provider); the reqogniloom delegation backend is "
            "inactive. Update Hermes to use it."
        )
        return False
    except Exception:  # noqa: BLE001 - a host-side refusal must not break the plugin
        logger.warning("reqogniloom: could not register the delegation provider", exc_info=True)
        return False
    return True
