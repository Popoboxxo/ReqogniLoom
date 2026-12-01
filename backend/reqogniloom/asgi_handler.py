"""ASGI handler that survives a finished thread-sensitive executor (#2166).

The problem
-----------
Django 6.1 dispatches ``request_finished`` with ``asend()`` on the client-abort
path only (``django/core/handlers/asgi.py:215-216``); the normal path sends the
same signal synchronously from ``HttpResponseBase.close()``
(``django/http/response.py:346``). ``asend()`` runs the synchronous receivers
(``close_old_connections``, ``close_caches``, ``reset_urlconf``) through a
thread-sensitive ``sync_to_async`` (``django/dispatch/dispatcher.py:308``),
which resolves its executor from ``AsyncToSync.executors.current``
(``asgiref/sync.py:512``).

While a request is in flight, every sync-only middleware makes Django wrap the
async terminal handler in ``async_to_sync``
(``django/core/handlers/base.py:135``), and that bridge installs a
``CurrentThreadExecutor`` for the duration of the call. asgiref restores the
bridge's context into the surrounding asyncio task
(``asgiref/sync.py:600``), and marks the executor ``_broken`` the moment the
bridge returns (``asgiref/current_thread_executor.py:71``). Once that dead
executor is visible to the request task, any later thread-sensitive
``sync_to_async`` there submits onto it and raises
``RuntimeError: CurrentThreadExecutor already quit or is broken``
(``asgiref/current_thread_executor.py:114``).

Because only the abort path calls ``asend()`` — and it does so after the view
stage has returned — an aborted request can end in that ``RuntimeError``
escaping ``ASGIHandler.handle()``. The response is already gone, so the client
sees nothing; uvicorn logs the traceback as "Exception in ASGI application" and
the signal's teardown (``close_old_connections``) never runs.

The fix
-------
Drop a *finished* executor once the view stage returns, so the remaining
request work falls back to the request's live thread-sensitive executor
(the ``ThreadSensitiveContext`` pool ``django/core/handlers/asgi.py`` creates).
This is deliberately narrow:

* only an executor asgiref itself has marked as finished is removed — a live
  executor is left untouched, so nested sync/async bridges keep working;
* nothing is caught or suppressed — a genuinely failing teardown still raises
  and is still logged.
"""

from __future__ import annotations

from asgiref.current_thread_executor import CurrentThreadExecutor
from asgiref.sync import AsyncToSync
from django.core.handlers.asgi import ASGIHandler
from django.http import HttpRequest, HttpResponse


def _can_run_work(executor: CurrentThreadExecutor) -> bool:
    """Whether ``executor`` (or a parent it falls back to) can still run work.

    Mirrors the walk ``CurrentThreadExecutor.submit()`` performs
    (``asgiref/current_thread_executor.py:104-115``): a finished executor
    delegates to the executor it replaced, and only an entirely finished chain
    raises. An executor that lost the ``_broken`` attribute is treated as
    usable — the safe direction, because dropping a live executor would move
    thread-sensitive work onto another thread.
    """
    while executor is not None:
        if not getattr(executor, "_broken", False):
            return True
        executor = getattr(executor, "_old_executor", None)  # type: ignore[assignment]
    return False


def drop_finished_thread_executor() -> bool:
    """Remove an unusable ``CurrentThreadExecutor`` from the current context.

    Returns ``True`` when a dead executor was removed. A live executor — or a
    dead one that still has a live parent to fall back to — is left exactly as
    it is.

    ``_broken`` is asgiref's only marker for "this executor has finished and
    can never run work again" (``asgiref/current_thread_executor.py:55/71``);
    the class exposes no public accessor for it.
    """
    executor = getattr(AsyncToSync.executors, "current", None)
    if executor is None or _can_run_work(executor):
        return False
    # This is the same state asgiref restores after a bridge returns
    # (``asgiref/sync.py:373``): no thread-sensitive executor for this frame.
    AsyncToSync.executors.current = None
    return True


class StaleExecutorSafeMixin:
    """Drops a finished thread executor once the view stage returns.

    The view stage is the only phase that runs under an ``async_to_sync``
    bridge (``_get_response_async``); everything Django does afterwards — in
    particular ``request_finished.asend()`` on the abort path — must not
    inherit that bridge's dead executor.
    """

    async def run_get_response(self, request: HttpRequest) -> HttpResponse:
        try:
            return await super().run_get_response(request)  # type: ignore[misc]
        finally:
            # Also runs when the request is cancelled because the client went
            # away, which is exactly the abort path that dispatches
            # ``request_finished`` with ``asend()``.
            drop_finished_thread_executor()


class StaleExecutorSafeASGIHandler(StaleExecutorSafeMixin, ASGIHandler):
    """ASGI entry point for :data:`reqogniloom.asgi.application`."""
