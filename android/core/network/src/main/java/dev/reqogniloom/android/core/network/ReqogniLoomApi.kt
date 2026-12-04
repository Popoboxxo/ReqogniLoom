package dev.reqogniloom.android.core.network

import kotlinx.serialization.json.JsonElement

/**
 * The typed `/api/v1` surface this client is allowed to use.
 *
 * Two [ApiClient] instances, two credentials (spec §4.1):
 *  * [user] — cookie session (human): login, refresh, workspaces, API-key
 *    management, interview, search;
 *  * [capture] — `X-API-Key` with the agent capture key, used for
 *    `suggestions/capture/` and nothing else.
 */
class ReqogniLoomApi(
    private val user: ApiClient,
    private val capture: ApiClient,
) {

    // -- auth ---------------------------------------------------------------

    suspend fun login(username: String, password: String): ApiResult<LoginResponse> =
        user.post(
            "auth/login/",
            user.encode(LoginRequest.serializer(), LoginRequest(username, password)),
        ).flatMap { user.decode(it, LoginResponse.serializer()) }

    /**
     * Second step of the two-step login. Exchanges the challenge from [login]
     * plus one factor for the session cookies (backend #1308).
     */
    suspend fun loginMfa(
        challenge: String,
        code: String? = null,
        recoveryCode: String? = null,
    ): ApiResult<IdentityResponse> = user.post(
        "auth/login/mfa/",
        user.encode(
            LoginMfaRequest.serializer(),
            LoginMfaRequest(mfaChallenge = challenge, code = code, recoveryCode = recoveryCode),
        ),
    ).flatMap { user.decode(it, IdentityResponse.serializer()) }

    suspend fun refresh(): ApiResult<IdentityResponse> =
        user.post("auth/refresh/").flatMap { user.decode(it, IdentityResponse.serializer()) }

    suspend fun me(): ApiResult<IdentityResponse> =
        user.get("auth/me/").flatMap { user.decode(it, IdentityResponse.serializer()) }

    suspend fun logout(): ApiResult<Unit> =
        user.post("auth/logout/").map { }

    // -- workspaces ---------------------------------------------------------

    suspend fun workspaces(): ApiResult<List<WorkspaceDto>> =
        user.get("workspaces/", mapOf("page_size" to "100"))
            .flatMap { user.decode(it, PageDto.serializer(WorkspaceDto.serializer())) }
            .map { it.results }

    // -- API keys (JWT/cookie only; never the capture key) ------------------

    suspend fun createCaptureKey(
        name: String,
        workspaceIds: List<String>,
        expiresAtIso8601: String,
        agentLabel: String,
    ): ApiResult<CreatedApiKeyDto> = user.post(
        "api-keys/",
        user.encode(
            CreateApiKeyRequest.serializer(),
            CreateApiKeyRequest(
                name = name,
                workspaceIds = workspaceIds,
                expiresAt = expiresAtIso8601,
                agentLabel = agentLabel,
            ),
        ),
    ).flatMap { user.decode(it, CreatedApiKeyDto.serializer()) }

    suspend fun revokeApiKey(id: String): ApiResult<Unit> =
        user.delete("api-keys/$id/").map { }

    // -- capture (capture key only) ----------------------------------------

    suspend fun capture(request: CaptureRequest): ApiResult<CaptureResponse> = capture.post(
        "suggestions/capture/",
        capture.encode(CaptureRequest.serializer(), request),
    ).flatMap { capture.decode(it, CaptureResponse.serializer()) }

    // -- interview ---------------------------------------------------------

    suspend fun startInterview(workspaceId: String): ApiResult<InterviewSessionDto> = user.post(
        "interviews/",
        user.encode(
            StartInterviewRequest.serializer(),
            StartInterviewRequest(workspaceId = workspaceId),
        ),
    ).flatMap { user.decode(it, InterviewSessionDto.serializer()) }

    suspend fun interviewState(sessionId: String): ApiResult<InterviewStateDto> =
        user.get("interviews/$sessionId/state/")
            .flatMap { user.decode(it, InterviewStateDto.serializer()) }

    suspend fun interviewChat(sessionId: String, message: String): ApiResult<InterviewChatResponse> =
        user.post(
            "interviews/$sessionId/chat/",
            user.encode(InterviewChatRequest.serializer(), InterviewChatRequest(message)),
        ).flatMap { user.decode(it, InterviewChatResponse.serializer()) }

    suspend fun interviewProposal(sessionId: String): ApiResult<InterviewProposalResponse> =
        user.get("interviews/$sessionId/propose/")
            .flatMap { user.decode(it, InterviewProposalResponse.serializer()) }

    suspend fun interviewFormalize(
        sessionId: String,
        confirmedProposal: List<JsonElement>,
    ): ApiResult<FormalizeResponse> = user.post(
        "interviews/$sessionId/formalize/",
        user.encode(
            FormalizeRequest.serializer(),
            FormalizeRequest(confirmedProposal = confirmedProposal),
        ),
    ).flatMap { user.decode(it, FormalizeResponse.serializer()) }

    // -- search -------------------------------------------------------------

    /** Server-side cap of 5 hits: the driver-safety rule from spec §4.4. */
    suspend fun search(workspaceId: String, query: String): ApiResult<SearchResponse> =
        user.get(
            "search/",
            mapOf(
                "workspace_id" to workspaceId,
                "q" to query,
                "limit" to SEARCH_LIMIT.toString(),
            ),
        ).flatMap { user.decode(it, SearchResponse.serializer()) }

    companion object {
        const val SEARCH_LIMIT = 5
    }
}
