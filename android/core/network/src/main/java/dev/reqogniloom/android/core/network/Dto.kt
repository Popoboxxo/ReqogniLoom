package dev.reqogniloom.android.core.network

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

// ---------------------------------------------------------------------------
// Auth (POST /auth/login/, /auth/refresh/, /auth/logout/, GET /auth/me/)
// ---------------------------------------------------------------------------

@Serializable
data class LoginRequest(val username: String, val password: String)

@Serializable
data class UserDto(
    val id: String = "",
    val username: String = "",
    val email: String = "",
)

/**
 * Response of login / refresh / me. The body token is optional: it is a
 * deprecated transport (`AUTH_LOGIN_INCLUDE_BODY_TOKEN`) and is **not** sent by
 * `/auth/refresh/`, which is why the app authenticates through the cookie jar.
 */
@Serializable
data class IdentityResponse(
    val user: UserDto? = null,
    @SerialName("tenant_id") val tenantId: String? = null,
    val roles: List<String> = emptyList(),
    @SerialName("is_tenant_admin") val isTenantAdmin: Boolean = false,
    val token: String? = null,
)

// ---------------------------------------------------------------------------
// Workspaces (GET /workspaces/)
// ---------------------------------------------------------------------------

@Serializable
data class WorkspaceDto(
    val id: String,
    val name: String = "",
    val description: String = "",
)

@Serializable
data class PageDto<T>(
    val count: Int = 0,
    val results: List<T> = emptyList(),
)

// ---------------------------------------------------------------------------
// API keys (POST /api-keys/, DELETE /api-keys/{id}/)
// ---------------------------------------------------------------------------

@Serializable
data class CreateApiKeyRequest(
    val name: String,
    @SerialName("principal_type") val principalType: String = "agent",
    val scope: String = "author",
    @SerialName("workspace_ids") val workspaceIds: List<String>,
    @SerialName("expires_at") val expiresAt: String,
    @SerialName("capture_enabled") val captureEnabled: Boolean = true,
    @SerialName("agent_label") val agentLabel: String? = null,
)

@Serializable
data class CreatedApiKeyDto(
    val id: String,
    val name: String = "",
    /** Returned exactly once by the server; never logged, never persisted in clear. */
    val plaintext: String,
    val warning: String = "",
    @SerialName("principal_type") val principalType: String = "",
    @SerialName("agent_label") val agentLabel: String = "",
    val scope: String = "",
)

// ---------------------------------------------------------------------------
// Capture (POST /suggestions/capture/)
// ---------------------------------------------------------------------------

@Serializable
data class CaptureRequest(
    @SerialName("workspace_id") val workspaceId: String,
    val text: String,
    val client: String,
    @SerialName("idempotency_key") val idempotencyKey: String? = null,
    @SerialName("source_session") val sourceSession: String? = null,
    @SerialName("message_id") val messageId: String? = null,
)

@Serializable
data class SkippedDto(
    val duplicate: Int = 0,
    val filtered: Int = 0,
    val invalid: Int = 0,
    val redacted: Int = 0,
) {
    val total: Int get() = duplicate + filtered + invalid + redacted
}

@Serializable
data class CaptureResponse(
    val created: List<String> = emptyList(),
    val skipped: SkippedDto = SkippedDto(),
    @SerialName("request_id") val requestId: String = "",
)

// ---------------------------------------------------------------------------
// Interview (start / state / chat / propose / formalize)
// ---------------------------------------------------------------------------

@Serializable
data class StartInterviewRequest(
    @SerialName("workspace_id") val workspaceId: String,
    @SerialName("session_kind") val sessionKind: String = "multi",
)

@Serializable
data class InterviewSessionDto(
    val id: String,
    @SerialName("workspace_id") val workspaceId: String = "",
    @SerialName("artifact_type") val artifactType: String? = null,
    val status: String = "",
)

@Serializable
data class InterviewStateDto(
    val id: String,
    val status: String = "",
    @SerialName("session_kind") val sessionKind: String? = null,
    val phase: String? = null,
    @SerialName("collected_fields") val collectedFields: Map<String, JsonElement> = emptyMap(),
    @SerialName("missing_fields") val missingFields: List<JsonElement> = emptyList(),
    @SerialName("grounding_snapshot") val groundingSnapshot: JsonElement? = null,
    val transcript: List<JsonElement> = emptyList(),
    @SerialName("transcript_summary") val transcriptSummary: String? = null,
)

@Serializable
data class InterviewChatRequest(val message: String)

@Serializable
data class InterviewChatResponse(
    val reply: String = "",
    val state: InterviewStateDto,
    val proposal: List<JsonElement>? = null,
    @SerialName("missing_fields") val missingFields: List<JsonElement> = emptyList(),
)

@Serializable
data class InterviewProposalResponse(
    val proposal: List<JsonElement>? = null,
    @SerialName("missing_fields") val missingFields: List<JsonElement> = emptyList(),
)

@Serializable
data class FormalizeRequest(
    @SerialName("confirmed_proposal") val confirmedProposal: List<JsonElement>,
)

@Serializable
data class FormalizeResponse(
    val status: String = "",
    val created: List<JsonElement> = emptyList(),
    @SerialName("resulting_artifact_ids") val resultingArtifactIds: List<String> = emptyList(),
)

// ---------------------------------------------------------------------------
// Search (GET /search/?workspace_id=&q=&limit=5)
// ---------------------------------------------------------------------------

@Serializable
data class SearchHitDto(
    val id: String,
    @SerialName("artifact_type") val artifactType: String = "",
    val title: String = "",
    val description: String = "",
    @SerialName("relevance_score") val relevanceScore: Double = 0.0,
    @SerialName("workspace_id") val workspaceId: String = "",
    val status: String = "",
    val outdated: Boolean = false,
)

@Serializable
data class SearchResponse(
    val results: List<SearchHitDto> = emptyList(),
    @SerialName("total_count") val totalCount: Int = 0,
    val page: Int = 1,
    val limit: Int = 5,
    val query: String = "",
    val mode: String = "",
    @SerialName("mode_used") val modeUsed: String = "",
    @SerialName("vector_backend") val vectorBackend: String = "",
    val degraded: Boolean = false,
    @SerialName("degraded_reason") val degradedReason: String = "",
)
