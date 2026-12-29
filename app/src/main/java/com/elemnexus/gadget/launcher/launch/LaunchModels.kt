package com.elemnexus.gadget.launcher.launch

import android.content.Intent
import org.json.JSONObject

/**
 * A validated, ready-to-build launch. The [intent] is the prospective
 * intent used for advisory resolution and the actual start attempt;
 * [pendingSpec] is the CE-storable description (command name + params)
 * from which FallbackLaunchActivity rebuilds the identical intent —
 * raw payloads never leave CE storage (Spec §1, PendingLaunchStore).
 */
class BuiltLaunch(
    val intent: Intent,
    val pendingCommand: String,
    val pendingParams: JSONObject
)

/** Outcome of a LaunchHelper attempt, before envelope wrapping. */
sealed class LaunchOutcome {
    /** Direct launch observed, or fallback successfully posted. */
    data class Completed(val result: JSONObject) : LaunchOutcome()

    /** Definitive failure: envelope error + retained failed result (§0.2). */
    data class Failed(
        val code: String,
        val message: String,
        val reason: String,
        val locked: Boolean
    ) : LaunchOutcome()

    /** The intent command targeted this app itself: a refusal, not an error. */
    object RefusedOwnPackage : LaunchOutcome()
}
