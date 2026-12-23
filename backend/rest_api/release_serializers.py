"""Request/response contracts for the ADR-028 release cascade.

Kept beside the views (not in the general ``serializers`` module) because they
describe one cohesive feature and are only used by ``release_views``.
"""

from __future__ import annotations

from rest_framework import serializers

from rest_api.serializers_write_envelope import RuleWarningSerializer


class ReleaseRequestSerializer(serializers.Serializer):
    """Body of both release routes."""

    change_reason = serializers.CharField(
        required=True,
        allow_blank=False,
        help_text=(
            "Audit reason recorded on every workflow transition of the cascade."
        ),
    )


class ReleaseImpactSerializer(serializers.Serializer):
    """Read-only preview returned by ``GET .../release-impact/``."""

    element_id = serializers.UUIDField()
    release_state = serializers.CharField(
        allow_null=True,
        help_text="The workspace state carrying freeze_on_enter, or null when none is configured.",
    )
    allowed_source_states = serializers.ListField(child=serializers.CharField())
    descendant_elements = serializers.IntegerField()
    requirements_total = serializers.IntegerField()
    requirements_releasable = serializers.IntegerField()
    requirements_by_state = serializers.DictField(
        child=serializers.IntegerField(),
        help_text="Requirement count per current workflow state.",
    )
    content_freeze = serializers.BooleanField(
        help_text="True when the workspace preset is extended (content snapshots)."
    )
    async_required = serializers.BooleanField(
        help_text="True when the cascade exceeds the synchronous item limit."
    )
    conflicts = serializers.IntegerField(
        help_text="Requirements with more than one active allocation.",
    )


class ReleaseResultSerializer(serializers.Serializer):
    """Result of an element release."""

    element_id = serializers.UUIDField()
    release_state = serializers.CharField()
    elements_released = serializers.IntegerField()
    requirements_released = serializers.IntegerField()
    content_snapshots = serializers.IntegerField(
        help_text="ArtifactVersion snapshots written (extended preset only)."
    )
    pinned_tiers = serializers.IntegerField(
        help_text="Requirements whose tier_key was pinned at release time."
    )
    content_freeze = serializers.BooleanField()
    warnings = RuleWarningSerializer(
        many=True,
        required=False,
        help_text="Additive reaction-rule warnings; absent when empty.",
    )


class RequirementReleaseResultSerializer(serializers.Serializer):
    """Result of a single-requirement release (D10 special case)."""

    requirement_id = serializers.UUIDField()
    release_state = serializers.CharField()
    released = serializers.BooleanField(
        help_text="False when the requirement was already released (no-op success)."
    )
    reason = serializers.CharField(required=False)
    content_snapshots = serializers.IntegerField(required=False)
    pinned_tiers = serializers.IntegerField(required=False)
    warnings = RuleWarningSerializer(
        many=True,
        required=False,
        help_text="Additive reaction-rule warnings; absent when empty.",
    )


class ReleaseConflictDetailSerializer(serializers.Serializer):
    """One actionable detail entry of a ``RELEASE_NOT_ALLOWED`` (409)."""

    field = serializers.CharField()
    required_action = serializers.CharField()
    change_request_url = serializers.CharField()
    reason = serializers.CharField()


class ReleaseQueuedSerializer(serializers.Serializer):
    """Body of the ``202 Accepted`` answer to an oversized release (GH-1804)."""

    task_id = serializers.CharField(
        help_text="Celery task id of the queued cascade; poll ``status_url``."
    )
    status = serializers.CharField(
        help_text="Always 'queued' — the cascade has not started yet."
    )
    status_url = serializers.CharField(
        help_text="Relative URL of the polling route for this task id."
    )


class ReleaseStatusSerializer(serializers.Serializer):
    """Body of ``GET .../release-status/<task_id>/`` (GH-1804)."""

    task_id = serializers.CharField()
    state = serializers.ChoiceField(
        choices=["PENDING", "STARTED", "SUCCESS", "FAILURE"],
        help_text=(
            "Celery state of the queued cascade. PENDING covers 'not started "
            "yet' and 'unknown to the worker' (Celery's result backend cannot "
            "tell them apart)."
        ),
    )
    result = serializers.DictField(
        required=False,
        help_text="The release result, present once state='SUCCESS'.",
    )
    error = serializers.CharField(
        required=False,
        help_text="Failure message, present once state='FAILURE'.",
    )


class ReleaseErrorBodySerializer(serializers.Serializer):
    """Inner error object; unique name so drf-spectacular cannot confuse it
    with the generic ``ErrorBodySerializer`` from ``rest_api.openapi``."""

    code = serializers.CharField()
    message = serializers.CharField()
    details = serializers.ListField(
        child=ReleaseConflictDetailSerializer(), required=False
    )


class ReleaseErrorSerializer(serializers.Serializer):
    """Standard error envelope (REQ-L2-RA-009) for the release routes."""

    error = ReleaseErrorBodySerializer()
