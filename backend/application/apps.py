"""App configuration for ARCH-L1-004 ApplicationService."""
from django.apps import AppConfig


class ApplicationConfig(AppConfig):
    """ARCH-L1-004 ApplicationService — Domain Facade.

    Responsibilities:
    - Facade to all business logic (ADR-01: single entry point for REST and MCP).
    - Use-case-oriented operations: create_requirement, decompose_requirement,
      create_baseline, transition_workflow_state, create_diagram (IF-L1-032),
      create_icd (IF-L1-037), adr/risk/issue CRUD (REQ-L1-029).
    - Orchestrates: WorkflowEngine, BaselineService, TraceabilityEngine,
      PresetConfigEngine, LlmAdapter, AuditLog, PersistenceLayer.
    - Ensures transactional consistency (REQ-L1-025 ACID).
    - WebhookDispatcher and GitHub-Integration route outbound calls via
      ResilienceOrchestrator (IF-L1-049, REQ-L1-032). WebhookDispatcher is
      registered on the DomainEventBus in ready() — see COMP-AS-011.

    See: docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/L2_ApplicationServiceSystem_Architecture.md
    REQ-L1: REQ-L1-001, REQ-L1-002, REQ-L1-004, REQ-L1-012, REQ-L1-019..025
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "application"
    verbose_name = "ARCH-L1-004 ApplicationService"

    def ready(self) -> None:
        """Wire signal-based cache invalidation (REQ-038, BE-7), the
        first-start self-init receiver (REQ-188), and the WebhookDispatcher
        subscriber on application.event_bus's DomainEventBus (COMP-AS-011).

        Previously WebhookDispatcher.subscribe_to_events() was never called
        from any ready() hook, so it never actually received events despite
        being fully implemented (HMAC signing, retry, DLQ) and configurable
        via the Django admin (WebhookSubscription). SYSTEMAUDIT_2026-08-27 P0-3c.
        """
        from application.cache_invalidation import register_signals

        register_signals()

        # G1.1 (#1386/#1402): allocate the local readable ``uid`` on *every*
        # create path — including direct ORM writers such as the ReqIF importer
        # and seed_toothbrush — instead of relying on the eight services that
        # call generate_local_uid explicitly.
        from application.local_uid import register_uid_signals

        register_uid_signals()

        # ADR-014 §7 / D2a: surface the implicit SECRET_KEY-derived fallback for
        # the import idempotency fingerprint at ``manage.py check`` time when no
        # explicit IMPORT_FINGERPRINT_SECRET is configured.
        from django.core.checks import register

        from application.checks import check_import_fingerprint_secret

        register(check_import_fingerprint_secret)

        # SA-21: register the Generic Artifact Model domain entities on the
        # Layer-0 domain-model registry, so traceability (Task 3.2a
        # artifact<->domain-entity resolution), baseline (issue #398 state
        # capture) and workflow.lifecycle_manager's status-mirror write path
        # (_STATUS_MIRROR_MODELS) — all Layer 1 — can resolve them by name
        # instead of importing them directly. See
        # persistence.domain_model_registry's module docstring.
        #
        # Datenmodell-Konsolidierung Phase 2 / Milestone M2: the six classes now
        # live in persistence.models, so this imports them from their owner
        # rather than through application.models' re-export. The registration
        # itself stays here — it is a lazy, ready()-time indirection that lets
        # Layer 1 resolve the models without an import edge, and that value is
        # unchanged by the move.
        from persistence.domain_model_registry import register_models
        from persistence.models import Adr, ChangeRequest, Goal, Issue, MainGoal, Risk

        register_models(
            {
                "Adr": Adr,
                "Risk": Risk,
                "Issue": Issue,
                "Goal": Goal,
                "MainGoal": MainGoal,
                "ChangeRequest": ChangeRequest,
            }
        )

        from application.webhook_dispatcher import get_webhook_dispatcher

        get_webhook_dispatcher().subscribe_to_events()

        # S4.10 (ADR-033 "Policy-Keys und Ebenen", spec §4.2.6): the structured
        # change-impact analysis parameters are an organisational policy keyed on
        # the Q1 preference store (global + workspace, no user level). Registered
        # here because ``application`` owns ``change_impact_policy``; the idiom
        # is the ``traceability`` one.
        from application.change_impact_policy import (
            register_change_impact_policy_keys,
        )

        register_change_impact_policy_keys()

        # Plan A, T-A2-4: keep the Qdrant artifact vectors in step with the
        # outbox. Conditional by design -- on the default ``pgvector`` backend
        # ``register_projector_on_event_bus()`` subscribes nothing, so the hook
        # layer is byte-identical to the behaviour before this task.
        from application.artifact_index_projector import (
            register_projector_on_event_bus,
        )

        register_projector_on_event_bus()

        # Issue #1578: automatic quality assessment. Subscription is
        # unconditional; every gate (flag, tier, agent key) is evaluated in the
        # handler/task, so a disabled feature costs one no-op call per event.
        from application.quality_auto_assess import (
            register_auto_assessor_on_event_bus,
        )

        register_auto_assessor_on_event_bus()

        # Issue #2265 follow-up: let the pure, ORM-free ``prompt_source``
        # resolver read the admin-managed ``PromptGitSource`` rows without
        # importing the ORM-backed service back (that back-import was a
        # module-level cycle, R2S-009). Registered here rather than at
        # ``prompt_source_service`` import time so the provider is installed
        # exactly once, after the app registry is populated and before the first
        # request can resolve a slot. Unregistered, ``active_configs()`` answers
        # from the ``PROMPT_SOURCE_*`` environment alone — identical to what the
        # provider returns for a tenant without an enabled row.
        from application.prompt_source import register_active_config_provider
        from application.prompt_source_service import active_source_configs

        register_active_config_provider(active_source_configs)

        # Reaction rules (SPEC-reaction-rules 4.1): the artifact services report
        # their writes to ``writes``; the engine behind it needs those services,
        # so it is handed in here instead of being imported there (R2S-009).
        from application.reaction_rules import jobs as reaction_jobs
        from application.reaction_rules.runner import run_rules, run_transition_rules
        from application.reaction_rules.writes import (
            register_delete_hook,
            register_runner,
        )
        from traceability.services import register_link_hook
        from workflow.services import register_transition_hook

        register_runner(run_rules)
        # SPEC-reaction-rules 4.1(d): the delete paths enqueue linked
        # recomputations while the links still exist.
        register_delete_hook(reaction_jobs.on_before_delete)
        # SPEC-reaction-rules 4.4/6.6: link creates/changes/deletes enqueue
        # linked aggregation jobs.
        register_link_hook(reaction_jobs.on_links_changed)
        # SPEC-reaction-rules 4.4/6.6: outdate/reactivate/transition count as
        # transitions for rules. The hook runs inside the engine's transaction
        # and is registered here so workflow (Layer 1) never imports application.
        register_transition_hook(run_transition_rules)

        # REQ-188: self-initialise a fresh deployment (admin + base workspace +
        # default workflow/permission definitions) on first start, replacing the
        # dedicated ``bootstrap`` compose service and the manual
        # ``provision_workflow_definitions`` command. Connected with this app
        # config as ``sender`` so it fires exactly once per ``migrate`` run.
        from django.db.models.signals import post_migrate

        post_migrate.connect(
            _run_self_init_on_migrate,
            sender=self,
            dispatch_uid="application.self_init.run_self_init",
        )


def _run_self_init_on_migrate(sender, **kwargs) -> None:
    """post_migrate receiver: run self-init unless disabled (tests).

    Two independent guards keep the pytest suite — which migrates a test database
    on every run and would otherwise be implicitly provisioned — safe:

    * ``settings.SELF_INIT_ON_MIGRATE`` (False under ``reqogniloom.settings_test``),
      the explicit, documented switch, and
    * a defensive test-runner check, because the docker image forces
      ``DJANGO_SETTINGS_MODULE=reqogniloom.settings`` into every process, so a
      ``docker compose exec backend pytest`` inherits the runtime settings
      instead of ``settings_test`` and would slip past the flag alone.
    """
    import sys

    from django.conf import settings

    if not getattr(settings, "SELF_INIT_ON_MIGRATE", True):
        return

    # Defensive: never self-init while a test runner is active, whatever the
    # settings module in effect. ``pytest`` is imported in the running process;
    # ``manage.py test`` puts "test" as the management subcommand in argv.
    if "pytest" in sys.modules or (len(sys.argv) > 1 and sys.argv[1] == "test"):
        return

    from application.self_init import run_self_init

    run_self_init()
