package com.elemnexus.gadget.launcher.util

import android.util.Log

/**
 * Structured safe logging (Spec C1).
 *
 * This is the ONLY logging entry point for production Kotlin code. It
 * accepts an event enum plus a small set of safe typed fields (machine
 * outcome/reason strings, counts, durations). There is deliberately no
 * method that takes a free-form message: queries, URIs, addresses,
 * intent extras, tokens, and raw exception text can never reach logcat
 * through this API.
 */
object SafeLogger {

    enum class Event {
        SESSION_START, SESSION_STOP, SESSION_STATE,
        COMMAND_RECEIVED, COMMAND_COMPLETED, COMMAND_REFUSED,
        LAUNCH_RESULT, PAIRING_STATE, PLACES_CHANGED,
        SETTINGS_CHANGED, BOOT_RECOVERY, CRASH_QUEUED,
        TRANSPORT_STATE, ONBOARDING,
        // FIX-PASS-004 sign-in diagnostics: UI taps, the bridge entry,
        // status-line writes, and app start. The Python layer emits
        // the matching SIGNIN_* events (ElemSignin lines); the random
        // per-flow attempt id joins the two sides.
        UI_SEND_TAP, UI_CONFIRM_TAP, BRIDGE_SEND_ENTERED,
        UI_STATUS_SET, APP_START
    }

    private val SAFE_TOKEN = Regex("[A-Za-z0-9_.-]{1,64}")

    /** Command names are logged only in the spec's safe form (§2 refusal list). */
    fun safeName(name: String): String =
        if (SAFE_TOKEN.matches(name)) name else "<invalid-name>"

    private fun safe(value: String?): String =
        if (value != null && SAFE_TOKEN.matches(value)) value else "<invalid>"

    fun event(
        event: Event,
        outcome: String? = null,
        reason: String? = null,
        count: Int? = null,
        durationMs: Long? = null,
        attemptId: String? = null
    ) {
        val sb = StringBuilder("event=").append(event.name)
        if (outcome != null) sb.append(" outcome=").append(safe(outcome))
        if (reason != null) sb.append(" reason=").append(safe(reason))
        if (count != null) sb.append(" count=").append(count)
        if (durationMs != null) sb.append(" duration_ms=").append(durationMs)
        // A random per-flow correlation id (FIX-PASS-004): hex only,
        // minted by the UI per send->confirm flow. It is validated
        // through the same safe-token check as every other field, so
        // nothing free-form can ride along.
        if (attemptId != null) sb.append(" attempt_id=").append(safe(attemptId))
        Log.i(TAG, sb.toString())
    }

    fun commandRefused(commandName: String) {
        Log.i(TAG, "event=COMMAND_REFUSED command=" + safeName(commandName))
    }

    fun commandReceived(commandName: String) {
        Log.i(TAG, "event=COMMAND_RECEIVED command=" + safeName(commandName))
    }

    private const val TAG = "ElemLauncher"
}
