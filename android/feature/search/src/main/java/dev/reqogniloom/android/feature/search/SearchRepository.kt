package dev.reqogniloom.android.feature.search

import dev.reqogniloom.android.core.auth.AuthenticatedCaller
import dev.reqogniloom.android.core.auth.SettingsStore
import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import dev.reqogniloom.android.core.network.ReqogniLoomApi
import dev.reqogniloom.android.core.network.SearchHitDto
import dev.reqogniloom.android.core.network.SearchResponse
import dev.reqogniloom.android.core.network.map

/**
 * Search (plan P3.4 / AC-7). The 5-hit cap is enforced twice: the request always
 * sends `limit=5` (see [ReqogniLoomApi.search]) and this repository truncates a
 * server answer that ignores it.
 */
class SearchRepository(
    private val api: ReqogniLoomApi,
    private val caller: AuthenticatedCaller,
    private val settings: SettingsStore,
) {

    suspend fun search(query: String): ApiResult<SearchResponse> {
        val trimmed = query.trim()
        if (trimmed.length < MIN_QUERY_LENGTH) {
            return ApiResult.Success(SearchResponse(results = emptyList(), query = trimmed))
        }
        val workspaceId = settings.workspaceId
            ?: return ApiResult.Failure(ApiFailure(FailureKind.NOT_CONFIGURED))

        return caller.call { api.search(workspaceId, trimmed) }.map { response ->
            response.copy(results = response.results.take(limit))
        }
    }

    companion object {
        const val limit = 5
        const val MIN_QUERY_LENGTH = 2
    }
}

data class SearchUiState(
    val query: String = "",
    val loading: Boolean = false,
    val hits: List<SearchHitDto> = emptyList(),
    val totalCount: Int = 0,
    val degraded: Boolean = false,
    val failure: ApiFailure? = null,
    val selected: SearchHitDto? = null,
)
