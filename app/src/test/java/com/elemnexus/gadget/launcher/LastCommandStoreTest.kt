package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.util.LastCommandStore
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * FIX-PASS-012 (Meta seam 1): the last-command record carries the
 * pinned invoke ID verbatim. The JSON mapping is pure, so the
 * round-trip — including pre-014 records with no invoke_id — is
 * proven here on the JVM.
 */
class LastCommandStoreTest {

    private fun record(invokeId: String?) = LastCommandStore.Record(
        command = "navigate",
        invokeId = invokeId,
        ts = 1_700_000_000_000L,
        envelopeStatus = "ok",
        outcome = "launched_direct",
        reason = "none"
    )

    @Test
    fun invokeIdRoundTripsVerbatim() {
        val id = "9f2c1e44-7a1b-4c3d-8e5f-0123456789ab"
        val restored = LastCommandStore.fromJson(LastCommandStore.toJson(record(id)))
        assertEquals(id, restored.invokeId)
        assertEquals("navigate", restored.command)
        assertEquals("ok", restored.envelopeStatus)
        assertEquals("launched_direct", restored.outcome)
    }

    @Test
    fun missingInvokeIdStoresNoKeyAndLoadsNull() {
        val json = LastCommandStore.toJson(record(null))
        assertFalse(json.has("invoke_id"))
        assertNull(LastCommandStore.fromJson(json).invokeId)
    }

    @Test
    fun legacyRecordWithoutInvokeIdLoads() {
        // The exact pre-014 on-disk shape.
        val legacy = JSONObject(
            """{"command":"open","ts":42,"envelope_status":"refused",""" +
                """"outcome":"fallback_notification","reason":"keyguard_locked"}"""
        )
        val restored = LastCommandStore.fromJson(legacy)
        assertNull(restored.invokeId)
        assertEquals("open", restored.command)
        assertEquals(42L, restored.ts)
        assertEquals("refused", restored.envelopeStatus)
    }
}
