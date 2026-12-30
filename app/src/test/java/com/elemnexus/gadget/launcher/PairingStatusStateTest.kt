package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.pairing.PairingStatusState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * FIX-PASS-004: the pairing status line must keep an action's result
 * text across re-renders (the proven bug was renderPairingStatus
 * overwriting it in the same instant). Only a real pairing-state
 * change — or the next action — may replace it.
 */
class PairingStatusStateTest {

    @Test
    fun freshStateShowsNotPairedDefault() {
        val state = PairingStatusState()
        assertEquals(PairingStatusState.NOT_PAIRED_TEXT, state.resolve(false))
        assertNull(state.overrideText)
    }

    @Test
    fun actionResultPersistsAcrossResumes() {
        val state = PairingStatusState()
        state.resolve(false) // first render, as onResume does
        state.onActionResult("Code sent. Enter it below.", "code_sent")
        // Repeated resumes with no state change re-display the
        // action's text, never the default.
        assertEquals("Code sent. Enter it below.", state.resolve(false))
        assertEquals("Code sent. Enter it below.", state.resolve(false))
        assertEquals("code_sent", state.overrideLabel)
    }

    @Test
    fun errorResultPersistsToo() {
        val state = PairingStatusState()
        state.onActionResult("That did not work — check the entry and try again.", "error_network")
        assertEquals(
            "That did not work — check the entry and try again.",
            state.resolve(false)
        )
    }

    @Test
    fun pairingStateChangeSupersedesActionResult() {
        val state = PairingStatusState()
        state.resolve(false)
        state.onActionResult("Code sent. Enter it below.", "code_sent")
        // Became paired: the paired text wins and the stale result
        // is cleared, so a later unpair shows the default again —
        // not the old "Code sent" text.
        assertEquals(PairingStatusState.PAIRED_TEXT, state.resolve(true))
        assertNull(state.overrideText)
        assertEquals(PairingStatusState.NOT_PAIRED_TEXT, state.resolve(false))
    }

    @Test
    fun pairedFromTheStartShowsPairedText() {
        val state = PairingStatusState()
        assertEquals(PairingStatusState.PAIRED_TEXT, state.resolve(true))
    }

    @Test
    fun nextActionReplacesPreviousResult() {
        val state = PairingStatusState()
        state.onActionResult("Signing in…", "working")
        state.onActionResult("Code sent. Enter it below.", "code_sent")
        assertEquals("Code sent. Enter it below.", state.resolve(false))
    }
}
