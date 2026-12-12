"""
ASGI config for ReqFlow project.

It exposes the ASGI callable as a module-level variable named ``application``.

This is the entry point for *both* deployments:

* production — ``gunicorn reqogniloom.asgi:application -k
  reqogniloom.worker.BoundedUvicornWorker`` (see ``backend/Dockerfile``), and
* development — ``uvicorn reqogniloom.asgi:application --reload`` (see
  ``deploy/docker-compose.override.yml``).

ASGI is mandatory rather than a preference: the MCP SSE transport
(``GET /mcp/sse/``) is an async streaming view, and Django can only serve an
async iterator over WSGI by buffering it in full — which never terminates for
an endless event stream (issue #455).

The handler is :class:`reqogniloom.asgi_handler.StaleExecutorSafeASGIHandler`
rather than the stock ``ASGIHandler``: an aborted request otherwise leaves a
finished ``CurrentThreadExecutor`` in the request task and Django's
``request_finished`` dispatch submits onto it (#2166).
"""

import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "reqogniloom.settings")

# Same bootstrap ``django.core.asgi.get_asgi_application()`` performs; it is
# inlined only because that helper always instantiates the stock handler.
django.setup(set_prefix=False)

from reqogniloom.asgi_handler import (  # noqa: E402  (needs the app registry)
    StaleExecutorSafeASGIHandler,
)

application = StaleExecutorSafeASGIHandler()

# #2359: when ``limit_concurrency`` is reached uvicorn answers the request
# itself, before this application runs, with a bare text/plain 503. Replace
# that response with the canonical envelope (Retry-After, X-Request-ID,
# SERVICE_UNAVAILABLE). Installed here because this is the one entry point the
# gunicorn worker and the dev ``uvicorn`` server share.
from reqogniloom.overload import install_overload_response  # noqa: E402

install_overload_response()

# Serve ``/static/`` in development only.
#
# ``manage.py runserver`` wraps its handler in a StaticFilesHandler; a plain
# ASGI server does not, so switching the dev stack from runserver to uvicorn
# would otherwise 404 every asset behind ``/admin/`` and the drf-spectacular
# Swagger UI. Mirror runserver's behaviour under the same condition it uses
# (``DEBUG``). In production ``DJANGO_ENV`` forces ``DEBUG = False``
# (REQ-115 hardening), so this wrapper is never installed there and static
# files stay the reverse proxy's job — unchanged from before.
from django.conf import settings  # noqa: E402  (settings need the app registry)

if settings.DEBUG:
    from django.contrib.staticfiles.handlers import (  # noqa: E402
        ASGIStaticFilesHandler,
    )

    from reqogniloom.asgi_handler import StaleExecutorSafeMixin  # noqa: E402

    class _StaleExecutorSafeStaticFilesHandler(StaleExecutorSafeMixin, ASGIStaticFilesHandler):
        """Static-file wrapper that inherits the #2166 guard.

        ``ASGIStaticFilesHandler`` serves ``/static/`` itself instead of
        delegating, so it needs the guard in its own ``run_get_response``.
        """

    application = _StaleExecutorSafeStaticFilesHandler(application)
