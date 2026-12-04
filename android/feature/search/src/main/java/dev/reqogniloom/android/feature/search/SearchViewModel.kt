package dev.reqogniloom.android.feature.search

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.UserFacingText
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

class SearchViewModel(
    private val repository: SearchRepository,
) : ViewModel() {

    private val _state = MutableStateFlow(SearchUiState())
    val state: StateFlow<SearchUiState> = _state.asStateFlow()

    fun onQueryChanged(query: String) {
        _state.update { it.copy(query = query) }
    }

    fun search() {
        val query = _state.value.query
        viewModelScope.launch {
            _state.update { it.copy(loading = true, failure = null) }
            when (val result = repository.search(query)) {
                is ApiResult.Success -> _state.update {
                    it.copy(
                        loading = false,
                        hits = result.value.results,
                        totalCount = result.value.totalCount,
                        degraded = result.value.degraded,
                        failure = null,
                    )
                }

                is ApiResult.Failure -> _state.update {
                    it.copy(loading = false, failure = result.error)
                }
            }
        }
    }

    fun open(hit: dev.reqogniloom.android.core.network.SearchHitDto) {
        _state.update { it.copy(selected = hit) }
    }

    fun closeDetail() {
        _state.update { it.copy(selected = null) }
    }

    fun message(): String? = _state.value.failure?.let(UserFacingText::messageFor)
}
