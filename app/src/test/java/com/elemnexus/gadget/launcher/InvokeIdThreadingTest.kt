package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.executor.CommandExecutor
import com.elemnexus.gadget.launcher.executor.Envelope
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * FIX-PASS-013 (LAUNCHER-015, META-BRIDGE-022 F1): the two bridge
 * identifiers stay separate. The request/correlation ID is never
 * read as an invoke ID, and a refusal records its category as the
 * card outcome. Both seams are pure, so they are proven here on the
 * JVM; the Context-bound record write itself is exercised on device.
 */
class InvokeIdThreadingTest {

    // -- GadgetBridge.parseInvokeId -----------------------------------

    @Test
    fun invokeIdComesFromItsOwnField() {
        val request = JSONObject()
            .put("id", "request-correlation-1")
            .put("invoke_id", "inv-42")
        assertEquals("inv-42", GadgetBridge.parseInvokeId(request))
    }

    @Test
    fun uncorrelatedRequestRecordsNullNotTheRequestUuid() {
        // The F1 invariant at the parse seam: an uncorrelated request
        // carries a minted UUID as "id" and a JSON null invoke_id —
        // the parse must yield null, never the UUID.
        val request = JSONObject()
            .put("id", "9f2c1e44-7a1b-4c3d-8e5f-0123456789ab")
            .put("invoke_id", JSONObject.NULL)
        assertNull(GadgetBridge.parseInvokeId(request))
    }

    @Test
    fun absentEmptyOrMistypedInvokeIdIsNull() {
        assertNull(GadgetBridge.parseInvokeId(JSONObject().put("id", "req-1")))
        assertNull(
            GadgetBridge.parseInvokeId(
                JSONObject().put("id", "req-1").put("invoke_id", "")
            )
        )
        assertNull(
            GadgetBridge.parseInvokeId(
                JSONObject().put("id", "req-1").put("invoke_id", 42)
            )
        )
    }

    // -- CommandExecutor.outcomeOf ------------------------------------

    @Test
    fun refusalOutcomeIsTheRefusalCategory() {
        // Refusal envelopes carry no result object; before this pass
        // they recorded a null outcome. INT-4: the card shows the
        // refusal category.
        val env = Envelope.notInCatalog("req-1", "system.run")
        assertEquals("NOT_IN_CATALOG", CommandExecutor.outcomeOf(env))
    }

    @Test
    fun handlerRefusalOutcomeIsItsCode() {
        val env = Envelope.refused(
            "req-1", "intent", "intent", "CONSENT_REQUIRED", "not enabled"
        )
        assertEquals("CONSENT_REQUIRED", CommandExecutor.outcomeOf(env))
    }

    @Test
    fun resultOutcomeStillWinsOverErrorCode() {
        val result = JSONObject()
            .put("outcome", "failed")
            .put("reason", "keyguard_locked")
        val env = Envelope.error(
            "req-1", "navigate", "LAUNCH_FAILED", "launch failed",
            result = result
        )
        assertEquals("failed", CommandExecutor.outcomeOf(env))
    }

    @Test
    fun okOutcomeIsTheResultOutcome() {
        val env = Envelope.ok(
            "req-1", "navigate", JSONObject().put("outcome", "launched_direct")
        )
        assertEquals("launched_direct", CommandExecutor.outcomeOf(env))
    }

    @Test
    fun resultlessErrorOutcomeIsItsCode() {
        val env = Envelope.error("req-1", "navigate", "INTERNAL", "internal error")
        assertEquals("INTERNAL", CommandExecutor.outcomeOf(env))
    }
}
