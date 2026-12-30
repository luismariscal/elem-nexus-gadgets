package com.elemnexus.gadget.launcher.pairing

/**
 * Pairing status-line decision logic (FIX-PASS-004).
 *
 * The proven bug this replaces: OnboardingActivity re-rendered the
 * paired/not-paired default on every onResume AND immediately after
 * setting an action's result text, so "Code sent", "Token saved",
 * and every error were overwritten in the same instant they were
 * set — the user saw "Not paired yet." no matter what happened.
 *
 * The rule now: a status set by an ACTION (an [onActionResult] text)
 * persists across re-renders until the next action or a REAL pairing
 * state change (unpaired -> paired or paired -> unpaired). A resume
 * with no state change re-displays the action's text, never the
 * default. Fail-closed is preserved: with no action result and no
 * pairing, the line is the not-paired default.
 *
 * Pure Kotlin (no Android imports) so the rule is unit-testable.
 */
class PairingStatusState {

    /** The last action's status text, with its log label. */
    var overrideText: String? = null
        private set
    var overrideLabel: String? = null
        private set

    private var lastPaired: Boolean? = null

    fun onActionResult(text: String, label: String) {
        overrideText = text
        overrideLabel = label
    }

    /**
     * The text the status line must show for the CURRENT real
     * pairing state. Observing a state change clears any stale
     * action result; observing the paired state always wins.
     */
    fun resolve(paired: Boolean): String {
        if (lastPaired != null && lastPaired != paired) {
            overrideText = null
            overrideLabel = null
        }
        lastPaired = paired
        if (paired) {
            overrideText = null
            overrideLabel = null
            return PAIRED_TEXT
        }
        return overrideText ?: NOT_PAIRED_TEXT
    }

    companion object {
        const val PAIRED_TEXT = "Paired. The session starts automatically."
        const val NOT_PAIRED_TEXT = "Not paired yet."
    }
}
