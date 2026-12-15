"""Tests for the ReqogniLoom delegation provider (#hermes-real-plugin A1).

The provider logic is a plain mixin, so it runs without a Hermes core; the
registration is probed with a fake context and a patched ``build_provider``.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from _loader import load_plugin


@pytest.fixture(scope="module")
def plugin():
    return load_plugin()


@pytest.fixture(scope="module")
def delegation(plugin):
    import importlib

    return importlib.import_module(f"{plugin.__name__}.reqogniloom_delegation")


@pytest.fixture
def routing(delegation):
    return delegation.ReqogniLoomRouting()


def _config(**backend) -> dict:
    return {"delegation": {"backends": {"reqogniloom": backend}}}


def test_only_roles_with_a_route_are_offered(delegation, routing) -> None:
    config = _config(
        options=[
            {"name": "tester", "provider": "p", "model": "m"},
            {"name": "risk", "base_url": "http://localhost:1/v1", "model": "r"},
        ]
    )

    params = routing.task_parameters(config)

    assert params["option"]["enum"] == ["tester", "risk"]
    assert "Derive test cases" in params["option"]["description"]


def test_an_empty_catalogue_offers_no_parameter(delegation, routing) -> None:
    assert routing.task_parameters(_config()) == {}
    assert routing.description(_config()) == ""


def test_the_enum_never_carries_a_route(delegation, routing) -> None:
    """Only the role name and description reach the model."""
    config = _config(options=[{"name": "tester", "provider": "secret-provider", "model": "hidden-model"}])

    params = str(routing.task_parameters(config))

    assert "secret-provider" not in params
    assert "hidden-model" not in params


def test_route_task_returns_the_configured_route_with_a_label(delegation, routing) -> None:
    config = _config(
        options=[
            {
                "name": "architect",
                "provider": "opencode-go",
                "model": "m",
                "reasoning_effort": "high",
            }
        ]
    )

    route = routing.route_task({"option": "architect"}, config)

    assert route == {
        "provider": "opencode-go",
        "model": "m",
        "reasoning_effort": "high",
        "label": "architect",
    }


def test_route_task_falls_back_to_the_default(delegation, routing) -> None:
    config = _config(options=[{"name": "tester", "provider": "p", "model": "m"}], default="tester")

    assert routing.route_task({}, config)["label"] == "tester"


def test_route_task_without_a_choice_or_default_is_the_parent_route(delegation, routing) -> None:
    config = _config(options=[{"name": "tester", "provider": "p", "model": "m"}])

    assert routing.route_task({}, config) == {}


def test_route_task_ignores_a_removed_option(delegation, routing) -> None:
    """The enum is pinned at session build; config can change under a task."""
    config = _config(options=[{"name": "tester", "provider": "p", "model": "m"}])

    assert routing.route_task({"option": "risk"}, config) == {}


def test_unknown_and_malformed_entries_are_skipped(delegation) -> None:
    options = delegation.configured_options(
        {
            "options": [
                "not-a-mapping",
                {"name": "nonsense", "provider": "p", "model": "m"},
                {"name": "risk"},
                {"name": "risk", "provider": "p", "model": "m"},
            ]
        }
    )

    assert list(options) == ["risk"]


def test_settings_for_reads_the_backend_block(delegation) -> None:
    assert delegation.settings_for(_config(default="x")) == {"default": "x"}
    assert delegation.settings_for(None) == {}
    assert delegation.settings_for({"delegation": "broken"}) == {}


def test_register_provider_is_a_noop_without_the_seam(delegation) -> None:
    assert delegation.register_provider(SimpleNamespace()) is False


def test_register_provider_registers_when_the_host_supports_it(delegation, monkeypatch) -> None:
    captured = []
    ctx = SimpleNamespace(register_delegation_provider=captured.append)
    sentinel = object()
    monkeypatch.setattr(delegation, "build_provider", lambda: sentinel)

    assert delegation.register_provider(ctx) is True
    assert captured == [sentinel]


def test_register_provider_degrades_on_an_old_core(delegation) -> None:
    """build_provider imports agent.delegation_provider; absent here -> False."""
    ctx = SimpleNamespace(register_delegation_provider=lambda _provider: None)

    assert delegation.register_provider(ctx) is False
