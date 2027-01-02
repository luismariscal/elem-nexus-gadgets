package com.elemnexus.gadget.launcher.launch

import android.app.KeyguardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.util.UUID
import com.elemnexus.gadget.launcher.util.SafeLogger

/**
 * The locked/unlocked launch algorithm (Spec §0.2 + Launcher §1).
 *
 * Core rules implemented here:
 * - Pre-resolution is ADVISORY. A null resolution is classified
 *   `possibly_filtered`; it is never an error, never produces
 *   NO_ACTIVITY, and never suppresses a start attempt or the fallback.
 * - NO_ACTIVITY is returned only after an actual start attempt fails
 *   with ActivityNotFoundException (or equivalent).
 * - A locked device always takes the fallback immediately and honestly
 *   reports `fallback_notification` — never a resolution-derived
 *   failure. The true outcome surfaces when the fallback is tapped and
 *   does not rewrite this result.
 * - A direct launch is claimed only when the trampoline is observed
 *   being covered by the target.
 */
object LaunchHelper {

    private const val TRAMPOLINE_TIMEOUT_MS = 3000L

    fun isLocked(context: Context): Boolean {
        val km = context.getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        return km.isKeyguardLocked
    }

    /**
     * @param refuseOwnPackage for the `intent` command: after a
     *   successful advisory resolution, refuse if the resolved activity
     *   belongs to this app (§1 step 2).
     * @param invokeId the link-layer invoke ID of the command being
     *   launched (FIX-PASS-012): carried into the fallback
     *   notification only — never into the intent, never logged.
     */
    fun launch(
        context: Context,
        built: BuiltLaunch,
        refuseOwnPackage: Boolean = false,
        invokeId: String? = null
    ): LaunchOutcome {
        val locked = isLocked(context)

        // Advisory resolution (never a gate).
        val resolved = try {
            context.packageManager.resolveActivity(
                built.intent, PackageManager.MATCH_DEFAULT_ONLY
            )
        } catch (_: Exception) {
            null
        }
        val possiblyFiltered = resolved == null

        if (refuseOwnPackage && resolved != null &&
            resolved.activityInfo?.packageName == context.packageName
        ) {
            return LaunchOutcome.RefusedOwnPackage
        }

        if (locked) {
            return fallback(context, built, invokeId, "keyguard_locked", locked = true)
        }

        // Unlocked: make the actual start attempt through the observable
        // trampoline, for resolved and possibly_filtered targets alike.
        val launchId = UUID.randomUUID().toString()
        val deferred = TrampolineRegistry.register(launchId)
        val trampoline = Intent(context, LaunchTrampolineActivity::class.java).apply {
            putExtra(LaunchTrampolineActivity.EXTRA_LAUNCH_ID, launchId)
            putExtra(LaunchTrampolineActivity.EXTRA_TARGET, built.intent)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        try {
            context.startActivity(trampoline)
        } catch (_: Exception) {
            TrampolineRegistry.unregister(launchId)
            return fallback(context, built, invokeId, "background_start_unavailable", locked = false)
        }

        val signal = runBlocking {
            withTimeoutOrNull(TRAMPOLINE_TIMEOUT_MS) { deferred.await() }
        }
        return when (signal) {
            TrampolineRegistry.Kind.DIRECT -> {
                TrampolineRegistry.unregister(launchId)
                SafeLogger.event(SafeLogger.Event.LAUNCH_RESULT, outcome = "launched_direct")
                LaunchOutcome.Completed(
                    resultJson("launched_direct", "none", locked = false, null, null)
                )
            }
            TrampolineRegistry.Kind.NO_ACTIVITY -> {
                TrampolineRegistry.unregister(launchId)
                if (possiblyFiltered) {
                    LaunchOutcome.Failed(
                        "NO_ACTIVITY", "no activity handles this intent",
                        "activity_not_found", locked = false
                    )
                } else {
                    // Resolved target raced away (e.g. disabled): the
                    // defined fallback, not a false direct (§1 step 6).
                    fallback(context, built, invokeId, "background_start_unavailable", locked = false)
                }
            }
            TrampolineRegistry.Kind.SECURITY -> {
                TrampolineRegistry.unregister(launchId)
                if (possiblyFiltered) {
                    LaunchOutcome.Failed(
                        "SECURITY_EXCEPTION", "start was security-denied",
                        "security_exception", locked = false
                    )
                } else {
                    fallback(context, built, invokeId, "background_start_unavailable", locked = false)
                }
            }
            TrampolineRegistry.Kind.OTHER -> {
                TrampolineRegistry.unregister(launchId)
                fallback(context, built, invokeId, "background_start_unavailable", locked = false)
            }
            null -> {
                // Trampoline never got covered within the window: the
                // presentation was blocked. Fallback, never a false
                // launched_direct.
                TrampolineRegistry.finish(launchId)
                fallback(context, built, invokeId, "direct_launch_timeout", locked = false)
            }
        }
    }

    private fun fallback(
        context: Context,
        built: BuiltLaunch,
        invokeId: String?,
        reason: String,
        locked: Boolean
    ): LaunchOutcome {
        val launchId = UUID.randomUUID().toString()
        PendingLaunchStore.put(context, launchId, built.pendingCommand, built.pendingParams)
        // FIX-PASS-012 (Meta seam 1): the notification carries the
        // invoke ID + the fallback_notification outcome category.
        val fsi = FallbackNotifier.post(
            context, launchId,
            invokeId = invokeId?.takeIf { it.isNotEmpty() },
            outcome = "fallback_notification"
        )
        val effectiveReason = if (!fsi) "full_screen_intent_denied" else reason
        SafeLogger.event(
            SafeLogger.Event.LAUNCH_RESULT,
            outcome = "fallback_notification",
            reason = effectiveReason
        )
        return LaunchOutcome.Completed(
            resultJson("fallback_notification", effectiveReason, locked, launchId, fsi)
        )
    }

    fun resultJson(
        outcome: String,
        reason: String,
        locked: Boolean,
        launchId: String?,
        fullScreenIntent: Boolean?
    ): JSONObject {
        val json = JSONObject()
            .put("outcome", outcome)
            .put("reason", reason)
            .put("locked", locked)
        if (launchId != null) json.put("launch_id", launchId)
        if (fullScreenIntent != null) json.put("full_screen_intent", fullScreenIntent)
        return json
    }

    /** The failed-launch result retained inside error envelopes (§0.2). */
    fun failedResultJson(reason: String, locked: Boolean): JSONObject =
        resultJson("failed", reason, locked, null, null)
}
