package dev.reqogniloom.android.core.network

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

/** Marker for a credential field in a hand-written [toString]. */
private const val REDACTED = "<redacted>"

/** Credentials never appear in a log line, a crash report or a debugger dump. */
private fun String?.redacted(): String = if (this == null) "null" else REDACTED

// ---------------------------------------------------------------------------
// Auth (POST /auth/login/, /auth/refresh/, /auth/logout/, GET /auth/me/)
// ---------------------------------------------------------------------------

@Serializable
data class LoginRequest(val username: String, val password: String) {
    override fun toString(): String = "LoginRequest(username=$username, password=$REDACTED)"
}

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
) {
    override fun toString(): String =
        "IdentityResponse(user=$user, tenantId=$tenantId, roles=$roles, " +
            "isTenantAdmin=$isTenantAdmin, token=${token.redacted()})"
}

/**
 * Body of `POST /auth/login/` (two-step login, backend #1308).
 *
 * A 2xx of this endpoint is **not** automatically a session: for an MFA account
 * the server answers `{mfa_required: true, mfa_challenge, methods}` — or
 * `{mfa_enrollment_required: true, mfa_challenge}` — with **no cookie and no
 * token**. Only a response without a second-factor marker may be treated as
 * logged in (ANDROID-02).
 */
@Serializable
data class LoginResponse(
    val user: UserDto? = null,
    @SerialName("tenant_id") val tenantId: String? = null,
    val roles: List<String> = emptyList(),
    @SerialName("is_tenant_admin") val isTenantAdmin: Boolean = false,
    val token: String? = null,
    @SerialName("mfa_required") val mfaRequired: Boolean = false,
    @SerialName("mfa_enrollment_required") val mfaEnrollmentRequired: Boolean = false,
    @SerialName("mfa_challenge") val mfaChallenge: String? = null,
    val methods: List<String> = emptyList(),
) {
    /** True when the password step passed but the session is still withheld. */
    val secondFactorRequired: Boolean get() = mfaRequired || mfaEnrollmentRequired

    override fun toString(): String =
        "LoginResponse(user=$user, tenantId=$tenantId, roles=$roles, " +
            "isTenantAdmin=$isTenantAdmin, token=${token.redacted()}, " +
            "mfaRequired=$mfaRequired, mfaEnrollmentRequired=$mfaEnrollmentRequired, " +
            "mfaChallenge=$mfaChallenge, methods=$methods)"

    fun identity(): IdentityResponse = IdentityResponse(
        user = user,
        tenantId = tenantId,
        roles = roles,
        isTenantAdmin = isTenantAdmin,
        token = token,
    )
}

/** Body of `POST /auth/login/mfa/` — exactly one of [code]/[recoveryCode]. */
@Serializable
data class LoginMfaRequest(
    @SerialName("mfa_challenge") val mfaChallenge: String,
    val code: String? = null,
    @SerialName("recovery_code") val recoveryCode: String? = null,
) {
    override fun toString(): String =
        "LoginMfaRequest(mfaChallenge=$mfaChallenge, code=${code.redacted()}, " +
            "recoveryCode=${recoveryCode.redacted()})"
}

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
) {
    override fun toString(): String =
        "CreatedApiKeyDto(id=$id, name=$name, plaintext=$REDACTED, warning=$warning, " +
            "principalType=$principalType, agentLabel=$agentLabel, scope=$scope)"
}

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
