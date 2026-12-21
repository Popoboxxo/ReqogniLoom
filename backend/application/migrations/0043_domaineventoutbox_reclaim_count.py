"""Issue #2588: give a lost worker its own budget on the outbox row.

``retry_count`` used to be incremented by a stale-claim reclaim (F5), so the
same five units covered two unrelated conditions: "a subscriber failed to
process this event" and "the worker died before it could report anything". A
deployment that kills the poller mid-dispatch five times therefore buried a
healthy event in the DLQ. ``reclaim_count`` makes the lost-worker streak
observable on its own, so the reclaim path can be budgeted separately (and much
more generously) without losing the poison-message guard.

Additive and non-null with a default, so the ALTER is a catalogue change on
PostgreSQL 11+ rather than a table rewrite.

The default is a **database** default as well (``db_default``), not only a
Django one: the outbox is also written by raw SQL — the RLS test suite inserts
rows directly to prove the tenant guard, and any outbox maintenance script has
the same shape. A Django-level default alone leaves ``NOT NULL`` without a
value behind those inserts, which fails them with an ``IntegrityError`` instead
of rejecting only the foreign-tenant write they are about.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("application", "0042_alter_domaineventoutbox_event_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="domaineventoutbox",
            name="reclaim_count",
            field=models.IntegerField(default=0, db_default=0),
        ),
    ]
