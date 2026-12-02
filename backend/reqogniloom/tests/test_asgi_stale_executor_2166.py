"""Regression tests for #2166 — aborted requests and dead thread executors.

A client-aborted request is the only path on which Django 6.1 dispatches
``request_finished`` with ``asend()``
(``django/core/handlers/asgi.py:215-216``). That dispatch is thread-sensitive,
so it resolves its executor from ``AsyncToSync.executors.current``
(``asgiref/sync.py:512``). asgiref leaves a finished (``_broken``)
``CurrentThreadExecutor`` in the request task's context after the view stage
(``asgiref/sync.py:600``), and submitting onto it raises
``RuntimeError: CurrentThreadExecutor already quit or is broken``
(``asgiref/current_thread_executor.py:114``).

``StaleExecutorSafeASGIHandler`` drops that finished executor when the view
stage returns. These tests pin both halves of the contract: the dead executor
is discarded (so the teardown signal still runs), a live one is preserved, and
a real failure in the view stage still propagates.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Iterator

import pytest
from asgiref.current_thread_executor import CurrentThreadExecutor
from asgiref.sync import AsyncToSync
from django.core.signals import request_finished
from django.http import HttpRequest, HttpResponse

from reqogniloom.asgi_handler import (
    StaleExecutorSafeASGIHandler,
    drop_finished_thread_executor,
)

ReceiveCallable = Callable[[], Awaitable[dict]]


def _finished_executor() -> CurrentThreadExecutor:
    """Return an executor in the state asgiref leaves behind after a bridge.

    asgiref sets ``_broken`` from ``run_until_future``'s done callback
    (``asgiref/current_thread_executor.py:71``) and never resets it, so a
    finished executor can never run work again. Setting the flag directly keeps
    the test deterministic instead of racing a real ``async_to_sync`` bridge.

    The executor is built in a throwaway thread on purpose: in production the
    bridge runs in the request's thread-sensitive worker thread, so a submit
    from the event loop reaches ``submit()``'s "already quit or is broken"
    branch (``asgiref/current_thread_executor.py:114``) instead of the
    same-thread guard above it.
    """
    created: dict[str, CurrentThreadExecutor] = {}

    def build() -> None:
        created["executor"] = CurrentThreadExecutor(None)
        created["executor"]._broken = True

    builder = threading.Thread(target=build)
    builder.start()
    builder.join()
    return created["executor"]


def _install(executor: CurrentThreadExecutor) -> None:
    AsyncToSync.executors.current = executor


def _clear_executor() -> None:
    AsyncToSync.executors.current = None


def _current_executor() -> CurrentThreadExecutor | None:
    return getattr(AsyncToSync.executors, "current", None)


@pytest.fixture(autouse=True)
def _restore_current_executor() -> Iterator[None]:
    """Keep the (process-wide) thread-sensitive executor out of other tests."""
    previous = _current_executor()
    try:
        yield
    finally:
        if previous is None:
            _clear_executor()
        else:
            _install(previous)


def _http_scope(path: str) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 41234),
        "server": ("testserver", 80),
    }


def _request_then(follow_up: ReceiveCallable) -> ReceiveCallable:
    """Serve the request body once, then delegate to *follow_up*."""
    calls = {"n": 0}

    async def receive() -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        return await follow_up()

    return receive


async def _disconnect() -> dict:
    return {"type": "http.disconnect"}


async def _never() -> dict:
    await asyncio.Future()  # only ever cancelled by the handler's TaskGroup
    raise AssertionError("unreachable")


def _drive(handler, receive: ReceiveCallable, path: str = "/health/") -> list[str]:
    """Run one request through *handler*; return the sent ASGI message types."""
    sent: list[str] = []

    async def send(message: dict) -> None:
        sent.append(message["type"])

    asyncio.run(handler(_http_scope(path), receive, send))
    return sent


# ---------------------------------------------------------------------------
# drop_finished_thread_executor()
# ---------------------------------------------------------------------------


def test_drop_finished_thread_executor_removes_a_dead_executor() -> None:
    _install(_finished_executor())

    assert drop_finished_thread_executor() is True
    assert _current_executor() is None


def test_drop_finished_thread_executor_keeps_a_live_executor() -> None:
    live = CurrentThreadExecutor(None)
    _install(live)

    assert drop_finished_thread_executor() is False
    assert _current_executor() is live


def test_drop_finished_thread_executor_keeps_a_dead_executor_with_a_live_parent() -> None:
    """asgiref falls back to ``_old_executor``, so that chain still runs work."""
    live_parent = CurrentThreadExecutor(None)
    dead_child = CurrentThreadExecutor(live_parent)
    dead_child._broken = True
    _install(dead_child)

    assert drop_finished_thread_executor() is False
    assert _current_executor() is dead_child


def test_drop_finished_thread_executor_is_a_no_op_without_an_executor() -> None:
    assert drop_finished_thread_executor() is False
    assert _current_executor() is None


# ---------------------------------------------------------------------------
# Aborted request (#2166)
# ---------------------------------------------------------------------------


def test_aborted_request_dispatches_request_finished_despite_a_dead_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The abort path must still run ``request_finished``'s sync receivers.

    A finished bridge executor becomes visible to the request task once the view
    stage has started (``asgiref/sync.py:600``); without the fix the later
    ``asend()`` dispatch submits onto it and the whole request ends in
    ``RuntimeError: CurrentThreadExecutor already quit or is broken`` — no
    receiver runs and uvicorn logs a failed ASGI application.
    """
    handler = StaleExecutorSafeASGIHandler()

    async def interrupted_view(request: HttpRequest) -> HttpResponse:
        _install(_finished_executor())  # the state asgiref leaves mid-request
        await asyncio.Future()  # the client is gone; only cancellation ends this

    monkeypatch.setattr(handler, "get_response_async", interrupted_view)

    delivered: list[type] = []

    def receiver(sender, **kwargs) -> None:
        delivered.append(sender)

    request_finished.connect(receiver, dispatch_uid="test-2166", weak=False)
    try:
        sent = _drive(handler, _request_then(_disconnect))
    finally:
        request_finished.disconnect(receiver, dispatch_uid="test-2166")

    assert sent == [], "an aborted request must not send a response"
    assert delivered == [StaleExecutorSafeASGIHandler]


def test_cleanup_stays_inside_the_request_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clearing the dead executor must not touch the caller's context."""
    handler = StaleExecutorSafeASGIHandler()

    async def interrupted_view(request: HttpRequest) -> HttpResponse:
        _install(_finished_executor())
        await asyncio.Future()

    monkeypatch.setattr(handler, "get_response_async", interrupted_view)

    assert _current_executor() is None
    _drive(handler, _request_then(_disconnect))

    assert _current_executor() is None, "the request must not leak state outwards"


# ---------------------------------------------------------------------------
# No masking: a genuine failure still reaches the caller
# ---------------------------------------------------------------------------


def test_view_stage_failure_still_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = StaleExecutorSafeASGIHandler()

    class ViewBoom(Exception):
        pass

    async def failing_view(request: HttpRequest) -> HttpResponse:
        _install(_finished_executor())
        raise ViewBoom("view failed")

    monkeypatch.setattr(handler, "get_response_async", failing_view)

    with pytest.raises(ViewBoom, match="view failed"):
        _drive(handler, _request_then(_never))
