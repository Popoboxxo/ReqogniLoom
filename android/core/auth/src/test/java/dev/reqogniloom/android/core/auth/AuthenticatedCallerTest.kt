package dev.reqogniloom.android.core.auth

import dev.reqogniloom.android.core.network.ApiFailure
import dev.reqogniloom.android.core.network.ApiResult
import dev.reqogniloom.android.core.network.FailureKind
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AuthenticatedCallerTest {

    @Test
    fun `a 401 is retried exactly once after a successful refresh`() = runTest {
        var refreshes = 0
        var calls = 0
        val caller = AuthenticatedCaller(refresh = { refreshes++; true })

        val result = caller.call {
            calls++
            if (calls == 1) {
                ApiResult.Failure(ApiFailure(FailureKind.UNAUTHORIZED, httpStatus = 401))
            } else {
                ApiResult.Success("ok")
            }
        }

        assertTrue(result is ApiResult.Success)
        assertEquals(1, refreshes)
        assertEquals(2, calls)
    }

    @Test
    fun `a failed refresh returns the original failure and does not loop`() = runTest {
        var calls = 0
        val caller = AuthenticatedCaller(refresh = { false })

        val result = caller.call {
            calls++
            ApiResult.Failure(ApiFailure(FailureKind.UNAUTHORIZED, httpStatus = 401))
        }

        assertTrue(result is ApiResult.Failure)
        assertEquals(FailureKind.UNAUTHORIZED, (result as ApiResult.Failure).error.kind)
        assertEquals(1, calls)
    }

    @Test
    fun `a second 401 after refresh is not retried again`() = runTest {
        var calls = 0
        val caller = AuthenticatedCaller(refresh = { true })

        val result = caller.call {
            calls++
            ApiResult.Failure(ApiFailure(FailureKind.UNAUTHORIZED, httpStatus = 401))
        }

        assertTrue(result is ApiResult.Failure)
        assertEquals(2, calls)
    }

    @Test
    fun `a conflict is never retried`() = runTest {
        var refreshes = 0
        var calls = 0
        val caller = AuthenticatedCaller(refresh = { refreshes++; true })

        val result = caller.call {
            calls++
            ApiResult.Failure(ApiFailure(FailureKind.CONFLICT, 409, code = "CAPTURE_DISABLED"))
        }

        assertTrue(result is ApiResult.Failure)
        assertEquals(1, calls)
        assertEquals(0, refreshes)
    }
}
