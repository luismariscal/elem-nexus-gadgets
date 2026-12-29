package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.executor.Commands
import com.elemnexus.gadget.launcher.executor.HandlerResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * FIX-PASS-002 (Meta N-01): the builder-validation failure mapping
 * that navigate/open depend on. Before this pass, Commands called a
 * validationFailure(...) that did not exist and the project did not
 * compile; these tests pin the mapping's shape so the G5 error keeps
 * the builder's code and the typed failed-launch result (A1-03).
 * Runs in CI via :launcher:testReleaseUnitTest.
 */
class CommandsValidationTest {

    @Test
    fun validationFailurePreservesBuilderCodeAndMessage() {
        val result = Commands.validationFailureResult(
            "UNKNOWN_PLACE", "unknown place label", locked = false
        )
        assertTrue(result is HandlerResult.Error)
        result as HandlerResult.Error
        assertEquals("UNKNOWN_PLACE", result.code)
        assertEquals("unknown place label", result.message)
    }

    @Test
    fun validationFailureCarriesTypedFailedLaunchResult() {
        val result = Commands.validationFailureResult(
            "INVALID_PARAMS", "param query has the wrong type", locked = true
        )
        val payload = result.result
        assertTrue(payload != null)
        payload!!
        assertEquals("failed", payload.getString("outcome"))
        assertEquals("validation_failed", payload.getString("reason"))
        assertEquals(true, payload.getBoolean("locked"))
    }

    @Test
    fun validationFailureDefaultsMessageWhenBuilderGivesNone() {
        val result = Commands.validationFailureResult(
            "INVALID_PARAMS", null, locked = false
        )
        assertEquals("invalid params", result.message)
    }
}
