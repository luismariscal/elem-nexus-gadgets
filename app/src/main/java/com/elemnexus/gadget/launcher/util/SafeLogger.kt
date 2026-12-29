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
        TRANSPORT_STATE, ONBOARDING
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
        durationMs: Long? = null
    ) {
        val sb = StringBuilder("event=").append(event.name)
        if (outcome != null) sb.append(" outcome=").append(safe(outcome))
        if (reason != null) sb.append(" reason=").append(safe(reason))
        if (count != null) sb.append(" count=").append(count)
        if (durationMs != null) sb.append(" duration_ms=").append(durationMs)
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
