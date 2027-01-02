package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.util.ResetOutcomeStore
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * FIX-PASS-012 (E4 pattern audit, E4-N01): the Settings reset
 * outcome is a persisted record and the screen re-renders from it.
 * resolve() is the whole render decision — rotation, process
 * death, and the lost-report races are decided here, on the JVM.
 */
class ResetOutcomeStoreTest {

    private val now = 1_700_000_000_000L

    private fun rec(state: String, ageMs: Long) =
        ResetOutcomeStore.Record(state, now - ageMs)

    @Test
    fun noRecordShowsNothing() {
        assertEquals(
            ResetOutcomeStore.Display.NONE,
            ResetOutcomeStore.resolve(null, now, paired = true)
        )
    }

    @Test
    fun freshInProgressDisablesAndReports() {
        assertEquals(
            ResetOutcomeStore.Display.IN_PROGRESS,
            ResetOutcomeStore.resolve(
                rec(ResetOutcomeStore.STATE_IN_PROGRESS, 5_000), now, paired = true
            )
        )
    }

    @Test
    fun doneShowsUntilRepaired() {
        assertEquals(
            ResetOutcomeStore.Display.DONE,
            ResetOutcomeStore.resolve(
                rec(ResetOutcomeStore.STATE_DONE, 5_000), now, paired = false
            )
        )
        // After a successful re-pair the outcome is history.
        assertEquals(
            ResetOutcomeStore.Display.NONE,
            ResetOutcomeStore.resolve(
                rec(ResetOutcomeStore.STATE_DONE, 5_000), now, paired = true
            )
        )
    }

    @Test
    fun deferredShowsWithPairingIntact() {
        assertEquals(
            ResetOutcomeStore.Display.DEFERRED,
            ResetOutcomeStore.resolve(
                rec(ResetOutcomeStore.STATE_DEFERRED, 5_000), now, paired = true
            )
        )
    }

    @Test
    fun staleInProgressWithPairingIntactIsInterrupted() {
        // Process died mid-reset: no worker will ever report, and
        // pairing is untouched — the user may retry.
        assertEquals(
            ResetOutcomeStore.Display.INTERRUPTED,
            ResetOutcomeStore.resolve(
                rec(
                    ResetOutcomeStore.STATE_IN_PROGRESS,
                    ResetOutcomeStore.STALE_MS + 1
                ),
                now, paired = true
            )
        )
    }

    @Test
    fun staleInProgressWithPairingGoneIsDone() {
        // The reset landed; only its report was lost.
        assertEquals(
            ResetOutcomeStore.Display.DONE,
            ResetOutcomeStore.resolve(
                rec(
                    ResetOutcomeStore.STATE_IN_PROGRESS,
                    ResetOutcomeStore.STALE_MS + 1
                ),
                now, paired = false
            )
        )
    }

    @Test
    fun jsonRoundTrips() {
        val record = rec(ResetOutcomeStore.STATE_DEFERRED, 1_234)
        assertEquals(
            record,
            ResetOutcomeStore.fromJson(ResetOutcomeStore.toJson(record))
        )
    }

    @Test
    fun unknownStateShowsNothing() {
        assertEquals(
            ResetOutcomeStore.Display.NONE,
            ResetOutcomeStore.resolve(rec("bogus", 0), now, paired = true)
        )
    }
}
