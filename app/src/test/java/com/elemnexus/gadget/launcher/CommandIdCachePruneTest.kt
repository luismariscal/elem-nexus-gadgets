package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.executor.CommandIdCache
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * FIX-PASS-002 (Meta N-09): the §0.1 cache prune decision. In-progress
 * entries must NEVER be pruned while live — evicting a live claim lets
 * complete() silently no-op and a retry re-execute. Terminal entries
 * expire by age (24h) and by count (eldest first).
 *
 * FIX-PASS-003 (META-BRIDGE-015 item 4): the in-progress side is now
 * BOUNDED — a claim older than IN_PROGRESS_DEADLINE_MS is abandoned,
 * not live, and prune CONVERTS it to a terminal
 * COMMAND_OUTCOME_UNKNOWN entry instead of dropping it, so a late
 * retry is answered "unknown", never re-executed. Runs in CI via
 * :launcher:testReleaseUnitTest.
 */
class CommandIdCachePruneTest {

    private val now = 1_700_000_000_000L
    private val hour = 60L * 60 * 1000
    private val minute = 60L * 1000

    private fun entry(state: String, claimedAt: Long) =
        CommandIdCache.Entry(
            "navigate", state,
            if (state == "terminal") JSONObject() else null, claimedAt
        )

    @Test
    fun abandonedInProgressConvertsInsteadOfVanishing() {
        // A 48h-old in-progress claim is far past the deadline: it is
        // converted to a terminal unknown-outcome entry (its ID still
        // answers retries), while a 48h-old terminal entry expires.
        val source = linkedMapOf(
            "live" to entry("in_progress", now - 48 * hour),
            "stale" to entry("terminal", now - 48 * hour)
        )
        val kept = CommandIdCache.prunedEntries(source, now)
        assertTrue(kept.containsKey("live"))
        assertEquals("terminal", kept.getValue("live").state)
        assertEquals(
            "COMMAND_OUTCOME_UNKNOWN",
            kept.getValue("live").envelope!!.getJSONObject("error").getString("code")
        )
        assertFalse(kept.containsKey("stale"))
    }

    @Test
    fun liveInProgressSurvivesDeadlinePrune() {
        // One minute old: well within the 10-minute deadline, so the
        // claim is untouched — still in-progress, no envelope.
        val source = linkedMapOf(
            "live" to entry("in_progress", now - minute)
        )
        val kept = CommandIdCache.prunedEntries(source, now)
        assertEquals("in_progress", kept.getValue("live").state)
        assertEquals(null, kept.getValue("live").envelope)
    }

    @Test
    fun convertedEntriesCountTowardTerminalCap() {
        // More abandoned claims than the terminal cap: after
        // conversion they are terminal, so the cap applies and the
        // total kept never exceeds it.
        val source = LinkedHashMap<String, CommandIdCache.Entry>()
        for (i in 0 until CommandIdCache.MAX_TERMINAL_ENTRIES + 10) {
            source["a$i"] = entry("in_progress", now - 48 * hour + i)
        }
        val kept = CommandIdCache.prunedEntries(source, now)
        assertEquals(
            CommandIdCache.MAX_TERMINAL_ENTRIES,
            kept.values.count { it.state == "terminal" }
        )
        assertEquals(0, kept.values.count { it.state == "in_progress" })
    }

    @Test
    fun inProgressEntriesSurviveCountPrune() {
        val source = LinkedHashMap<String, CommandIdCache.Entry>()
        // One live claim, eldest of all, plus more terminal entries
        // than the cap: only terminal entries may be evicted.
        source["live"] = entry("in_progress", now - 1000)
        for (i in 0 until CommandIdCache.MAX_TERMINAL_ENTRIES + 10) {
            source["t$i"] = entry("terminal", now - 500 + i)
        }
        val kept = CommandIdCache.prunedEntries(source, now)
        assertTrue(kept.containsKey("live"))
        assertEquals(
            CommandIdCache.MAX_TERMINAL_ENTRIES,
            kept.values.count { it.state == "terminal" }
        )
    }

    @Test
    fun freshTerminalEntriesAreKept() {
        val source = linkedMapOf(
            "a" to entry("terminal", now - hour),
            "b" to entry("in_progress", now - minute)
        )
        val kept = CommandIdCache.prunedEntries(source, now)
        assertEquals(setOf("a", "b"), kept.keys)
        assertEquals("in_progress", kept.getValue("b").state)
    }

    @Test
    fun countPruneEvictsEldestTerminalFirst() {
        val source = LinkedHashMap<String, CommandIdCache.Entry>()
        for (i in 0 until CommandIdCache.MAX_TERMINAL_ENTRIES + 3) {
            source["t$i"] = entry("terminal", now - 10_000 + i)
        }
        val kept = CommandIdCache.prunedEntries(source, now)
        assertFalse(kept.containsKey("t0"))
        assertFalse(kept.containsKey("t1"))
        assertFalse(kept.containsKey("t2"))
        assertTrue(kept.containsKey("t3"))
    }
}
