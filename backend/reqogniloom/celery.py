import os

from celery import Celery
from kombu import Exchange, Queue

# Set the default Django settings module for the 'celery' program.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'reqogniloom.settings')

app = Celery('reqogniloom')

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object('django.conf:settings', namespace='CELERY')

# ---------------------------------------------------------------------------
# Task queues & routing (REQ-077, DEEP_SYSTEM_ANALYSIS.md BE-21)
#
# Splitting work into dedicated queues is the precondition for scaling each
# workload independently. With a single shared queue a slow LLM call (seconds)
# blocks the 5-second outbox dispatch and every other task behind it.
#
#   - llm      : LLM adapter capability runs (potentially long / rate-limited).
#   - events   : domain-event outbox dispatch (latency-sensitive, high volume).
#   - memory   : AI-memory projection tasks (ai-memory-and-search plan).
#   - embedding: bulk row-embedding fan-out after a seed/import (issue #2295) —
#                thousands of one-row tasks, deliberately kept off `default`.
#   - default  : everything else (resilience/audit/control-plane maintenance).
#
# RES-04 / AUD-2026-09-120 — DECISION (Option A, "real routing"):
# The queues are kept because each one has a distinct purpose and a matching
# ``task_routes`` entry; Option B ("collapse to a single queue") would discard
# that documented routing intent. The bug was that the previous bare
# ``Queue(name)`` definitions all fell back to the celery defaults
# ``exchange='default'`` / ``routing_key='default'``, so the four queues were
# declared with *identical* bindings
# (``_kombu.binding.default`` = ``default\x06\x16\x06\x16{default,llm,events,memory}``).
# Any publish through that named exchange + routing key then matched all four
# queues at once (verified live: one message landed in default, llm, events and
# memory = 4 deliveries). Each queue now declares its own routing key on the
# shared direct exchange, so a publish matches exactly one queue.
#
# Routes are matched against the registered task *name* (see @shared_task
# name=...). Unmatched tasks fall through to task_default_queue.
# ---------------------------------------------------------------------------
_DEFAULT_EXCHANGE = Exchange('default', type='direct')
app.conf.task_queues = (
    Queue('default', exchange=_DEFAULT_EXCHANGE, routing_key='default'),
    Queue('llm', exchange=_DEFAULT_EXCHANGE, routing_key='llm'),
    Queue('events', exchange=_DEFAULT_EXCHANGE, routing_key='events'),
    Queue('memory', exchange=_DEFAULT_EXCHANGE, routing_key='memory'),
    # #2295: bulk row embedding. A fresh seed enqueues ~2.5k one-row
    # `application.embed_rows` tasks; on `default` that FIFO backlog buried
    # every control-plane task behind it (the beat heartbeat first of all).
    Queue('embedding', exchange=_DEFAULT_EXCHANGE, routing_key='embedding'),
)
app.conf.task_default_queue = 'default'
# Pin the publish target explicitly. The 'default' routing key is bound by the
# 'default' queue only, so an unrouted task cannot fan out to llm/events/memory.
app.conf.task_default_exchange = 'default'
app.conf.task_default_exchange_type = 'direct'
app.conf.task_default_routing_key = 'default'
app.conf.task_routes = {
    'llm_adapter.*': {'queue': 'llm', 'routing_key': 'llm'},
    'application.dispatch_outbox_events': {'queue': 'events', 'routing_key': 'events'},
    # #1197: the async suggest-links run is a long LLM-bound computation, so it
    # belongs on the llm queue alongside llm_adapter.run_capability rather than
    # blocking the default queue's short maintenance tasks.
    'application.run_traceability_suggest_links': {
        'queue': 'llm',
        'routing_key': 'llm',
    },
    'memory.*': {'queue': 'memory', 'routing_key': 'memory'},
    # #2295: a seed/import fans out thousands of one-row embedding tasks. Keep
    # them on their own queue so a bulk backlog can never again sit in the same
    # FIFO lane as control-plane work (the beat heartbeat that used to be
    # scheduled on `default`, and every other short maintenance task).
    'application.embed_rows': {'queue': 'embedding', 'routing_key': 'embedding'},
    # #2295: explicit control-plane pin. Unrouted tasks already land on
    # `default` via task_default_queue; this keeps that intent readable and
    # stops a future bulk `application.*` route from sweeping admin_ops tasks
    # onto a heavy queue by accident.
    'admin_ops.*': {'queue': 'default', 'routing_key': 'default'},
}

# ---------------------------------------------------------------------------
# Acknowledgement semantics (RES-04 / AUD-2026-09-126)
#
# Acknowledge a task only *after* it ran, and requeue it when a worker child
# dies mid-task (OOM-kill / SIGKILL). With the previous celery defaults
# (``task_acks_late=False``, ``task_reject_on_worker_lost=False``) the message
# was acknowledged before execution, so the live OOM-kills silently lost the
# in-flight task. This is at-least-once delivery: the happy path still delivers
# exactly once, but a crashed worker re-runs the task, so task bodies must be
# idempotent — the outbox consumer (SELECT FOR UPDATE skip_locked) and the
# audit archive (export-before-drop) are; repeated LLM/memory runs on worker
# loss are accepted as the price of not losing work.
# ---------------------------------------------------------------------------
app.conf.task_acks_late = True
app.conf.task_reject_on_worker_lost = True

# Load task modules from all registered Django apps.
app.autodiscover_tasks()

# The change-impact Celery transports live outside ``application.tasks`` so the
# change-impact cluster stays a sink of the application import graph (R2S-009
# counts function-local imports, so the back-edge had to move out of ``tasks``).
# Neither module is imported by ``application.tasks``, hence the explicit
# discovery passes. The scheduled scan lives in its own module because that
# module imports ``change_impact_dispatch`` (see ``change_impact_scheduler``).
app.autodiscover_tasks(['application'], related_name='change_impact_tasks')
app.autodiscover_tasks(['application'], related_name='change_impact_scheduler')
app.autodiscover_tasks(['application'], related_name='artifact_index_reconcile')
