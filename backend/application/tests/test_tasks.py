"""
Tests for the application-layer Celery tasks.

req_id : REQ-032

Coverage:
  - dispatch_outbox_events delegates to poll_and_dispatch and returns its count
  - dispatch_outbox_events swallows exceptions (beat loop must not crash) and
    returns 0 on failure
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

from application.tasks import dispatch_outbox_events


def test_dispatch_outbox_events_returns_processed_count() -> None:
    """Task returns the number of events poll_and_dispatch processed."""
    with patch("application.tasks.poll_and_dispatch", return_value=3) as poll:
        result = dispatch_outbox_events.run()

    poll.assert_called_once_with()
    assert result == 3


def test_dispatch_outbox_events_swallows_exceptions() -> None:
    """Task must not propagate exceptions so the beat loop keeps running."""
    with patch(
        "application.tasks.poll_and_dispatch",
        side_effect=RuntimeError("boom"),
    ):
        result = dispatch_outbox_events.run()

    assert result == 0


# ---------- H-58: the worker rebuild honours API-key expiry ----------


@pytest.mark.django_db
def test_expired_api_key_is_refused_when_the_worker_context_is_rebuilt() -> None:
    """H-58: an expired key is as dead as a revoked one."""
    from datetime import timedelta

    from django.utils import timezone

    from application.base import ProducerContextRequiredError
    from application.tasks import _resolve_agent_context
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authentication import (
        generate_api_key_plaintext,
        hash_api_key,
    )
    from persistence.tests.factories import active_tenant, make_user

    with active_tenant() as tenant:
        owner = make_user(tenant)
        key = ApiKey.unscoped.create(
            tenant=tenant,
            user=owner,
            name="expired-worker-key",
            key_hash=hash_api_key(generate_api_key_plaintext()),
            principal_type="agent",
            scope="author",
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        with pytest.raises(ProducerContextRequiredError):
            _resolve_agent_context(str(tenant.id), str(key.id))


@pytest.mark.django_db
def test_live_api_key_is_accepted_when_the_worker_context_is_rebuilt() -> None:
    """Positive control: an unexpired key still rebuilds the context."""
    from datetime import timedelta

    from django.utils import timezone

    from application.tasks import _resolve_agent_context
    from auth_tenancy.models import ApiKey
    from auth_tenancy.services.authentication import (
        generate_api_key_plaintext,
        hash_api_key,
    )
    from persistence.tests.factories import active_tenant, make_user

    with active_tenant() as tenant:
        owner = make_user(tenant)
        key = ApiKey.unscoped.create(
            tenant=tenant,
            user=owner,
            name="live-worker-key",
            key_hash=hash_api_key(generate_api_key_plaintext()),
            principal_type="agent",
            scope="author",
            expires_at=timezone.now() + timedelta(hours=1),
        )
        ctx = _resolve_agent_context(str(tenant.id), str(key.id))
        assert ctx.api_key_id == key.id
