package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.executor.Envelope
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * G5 envelope shape tests (FIX-PASS-001 step 10). Every outcome the
 * bridge produces — including errors — must be a COMPLETE envelope
 * (A1-02): id, command, status, ts, and a structured error object.
 * Runs in CI via :launcher:testReleaseUnitTest (needs the org.json
 * test dependency declared in app/build.gradle.kts).
 */
class EnvelopeTest {

    @Test
    fun okEnvelopeIsComplete() {
        val env = Envelope.ok("id-1", "navigate", JSONObject().put("outcome", "launched"))
        assertEquals("id-1", env.getString("id"))
        assertEquals("navigate", env.getString("command"))
        assertEquals("ok", env.getString("status"))
        assertTrue(env.getLong("ts") > 0)
        assertFalse(env.has("error"))
    }

    @Test
    fun errorEnvelopeCarriesStructuredErrorAndTypedResult() {
        val result = JSONObject().put("outcome", "failed_to_launch")
        val env = Envelope.error(
            "id-2", "open", "LAUNCH_FAILED", "no activity found",
            retryable = false, result = result
        )
        assertEquals("error", env.getString("status"))
        val error = env.getJSONObject("error")
        assertEquals("LAUNCH_FAILED", error.getString("code"))
        assertEquals("no activity found", error.getString("message"))
        // A1-03: typed results survive alongside the error.
        assertEquals(
            "failed_to_launch",
            env.getJSONObject("result").getString("outcome")
        )
    }

    @Test
    fun refusedEnvelopeNamesTheRefusedCommand() {
        val env = Envelope.refused(
            "id-3", "system.run", "system.run",
            "NOT_IN_CATALOG", "command not in catalog"
        )
        assertEquals("refused", env.getString("status"))
        assertEquals("system.run", env.getString("refused"))
        assertEquals(
            "NOT_IN_CATALOG",
            env.getJSONObject("error").getString("code")
        )
    }
}
