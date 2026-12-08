"""Issue #2309 — the DRF Browsable API must render instead of 500'ing.

HONEST SCOPE: this is a *regression guard*, not proof of the settings.py fix.
``settings_test.py`` already overrides ``STORAGES['staticfiles']`` to plain
(non-manifest) storage precisely because the test pipeline runs no
``collectstatic``, so this test also passes without the #2309 change. It pins
the render path itself: an authenticated ``Accept: text/html`` GET on a DRF list
endpoint must return DRF's browsable HTML — not an empty body and not a 500
raised while resolving ``{% static %}``.

The settings resolution (manifest by default, plain only on an explicit
``STATICFILES_USE_MANIFEST=False``) is covered in
``reqogniloom/tests/test_staticfiles_manifest_2309.py``.
"""

from __future__ import annotations

import pytest


@pytest.mark.django_db
def test_workspaces_list_renders_browsable_api_html(authed_client) -> None:
    response = authed_client.get("/api/v1/workspaces/", HTTP_ACCEPT="text/html")

    assert response.status_code == 200, response.content[:2000]
    assert response["Content-Type"].startswith("text/html")

    body = response.content.decode()
    # DRF's browsable template, not an empty error page: a real document that
    # references the DRF bootstrap stylesheet through {% static %}. The JSON
    # renderer never emits either of these.
    assert body.lstrip().startswith("<!DOCTYPE html>")
    assert "rest_framework/css/bootstrap.min.css" in body
    # Markers from DRF's own base template (rest_framework/base.html): the
    # breadcrumb navigation and the main content region. A JSON response — or a
    # bare error page — contains neither.
    assert 'class="breadcrumb"' in body
    assert '<div id="content" role="main"' in body
