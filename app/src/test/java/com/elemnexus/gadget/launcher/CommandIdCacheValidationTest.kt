package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.executor.CommandIdCache
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * FIX-PASS-003 (META-BRIDGE-015 item 7): structural validation of
 * loaded command-cache entries. A corrupt entry — terminal without
 * an envelope, an unknown state string, an in-progress entry
 * carrying an envelope, an empty command — must be dropped, never
 * used: the pre-fix code reached envelope!! on a terminal entry
 * whose envelope was missing and threw on every retry of that ID.
 * Runs in CI via :launcher:testReleaseUnitTest.
 */
class CommandIdCacheValidationTest {

    private fun entry(state: String, envelope: JSONObject?, command: String = "navigate") =
        CommandIdCache.Entry(command, state, envelope, 1_700_000_000_000L)

    @Test
    fun validEntriesPass() {
        assertTrue(CommandIdCache.isValidEntry(entry("in_progress", null)))
        assertTrue(CommandIdCache.isValidEntry(entry("terminal", JSONObject())))
    }

    @Test
    fun terminalWithoutEnvelopeIsCorrupt() {
        assertFalse(CommandIdCache.isValidEntry(entry("terminal", null)))
    }

    @Test
    fun inProgressWithEnvelopeIsCorrupt() {
        assertFalse(CommandIdCache.isValidEntry(entry("in_progress", JSONObject())))
    }

    @Test
    fun unknownStateIsCorrupt() {
        assertFalse(CommandIdCache.isValidEntry(entry("done", JSONObject())))
        assertFalse(CommandIdCache.isValidEntry(entry("", null)))
    }

    @Test
    fun emptyCommandIsCorrupt() {
        assertFalse(CommandIdCache.isValidEntry(entry("terminal", JSONObject(), command = "")))
        assertFalse(CommandIdCache.isValidEntry(entry("in_progress", null, command = "")))
    }
}
