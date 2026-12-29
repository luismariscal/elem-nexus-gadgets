package com.elemnexus.gadget.launcher.launch

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.os.Bundle
import kotlinx.coroutines.CompletableDeferred
import java.util.concurrent.ConcurrentHashMap

/**
 * Registry connecting LaunchHelper to LaunchTrampolineActivity
 * instances. A launch is "direct" only when the trampoline is actually
 * observed being covered by the target (its onStop) — never assumed.
 */
object TrampolineRegistry {

    enum class Kind { DIRECT, NO_ACTIVITY, SECURITY, OTHER }

    private val waiters = ConcurrentHashMap<String, CompletableDeferred<Kind>>()
    private val finishers = ConcurrentHashMap<String, () -> Unit>()

    fun register(launchId: String): CompletableDeferred<Kind> {
        val deferred = CompletableDeferred<Kind>()
        waiters[launchId] = deferred
        return deferred
    }

    fun registerFinisher(launchId: String, finisher: () -> Unit) {
        finishers[launchId] = finisher
    }

    fun signal(launchId: String, kind: Kind) {
        waiters.remove(launchId)?.complete(kind)
    }

    fun finish(launchId: String) {
        finishers.remove(launchId)?.invoke()
        waiters.remove(launchId)
    }

    fun unregister(launchId: String) {
        waiters.remove(launchId)
        finishers.remove(launchId)
    }
}

/**
 * True-black, non-lock-screen trampoline (Spec §1). Starts the target
 * intent and reports the observable outcome:
 * - startActivity throws ActivityNotFoundException -> NO_ACTIVITY
 * - startActivity throws SecurityException -> SECURITY
 * - any other synchronous throw -> OTHER
 * - the trampoline is stopped after starting the target AND does not
 *   resume within a short confirmation window -> DIRECT
 *
 * FIX-PASS-001 step 7: onStop alone is NOT proof of coverage (dialogs,
 * screen-off, and unrelated activities also stop the trampoline). The
 * DIRECT signal is now confirmed: onStop schedules the signal, and an
 * onResume inside the window cancels it. Recreation never relaunches
 * the target.
 */
class LaunchTrampolineActivity : Activity() {

    companion object {
        const val EXTRA_LAUNCH_ID = "launch_id"
        const val EXTRA_TARGET = "target_intent"
        private const val COVER_CONFIRM_MS = 400L
    }

    private var launchId: String = ""
    private var startedTarget = false
    private val handler = android.os.Handler(android.os.Looper.getMainLooper())
    private var coverCheck: Runnable? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        launchId = intent.getStringExtra(EXTRA_LAUNCH_ID) ?: ""
        if (savedInstanceState != null) {
            // Recreation (rotation, process restore) must never start
            // the target a second time.
            TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.OTHER)
            finish()
            return
        }
        @Suppress("DEPRECATION")
        val target = intent.getParcelableExtra<Intent>(EXTRA_TARGET)
        if (target == null) {
            TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.OTHER)
            finish()
            return
        }
        TrampolineRegistry.registerFinisher(launchId) {
            runOnUiThread { if (!isFinishing) finish() }
        }
        try {
            startActivity(target)
            startedTarget = true
        } catch (e: ActivityNotFoundException) {
            TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.NO_ACTIVITY)
            finish()
        } catch (e: SecurityException) {
            TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.SECURITY)
            finish()
        } catch (e: Exception) {
            TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.OTHER)
            finish()
        }
    }

    override fun onResume() {
        super.onResume()
        // Back in front: whatever stopped us was not the target
        // covering us. Cancel any pending DIRECT confirmation.
        coverCheck?.let { handler.removeCallbacks(it) }
        coverCheck = null
    }

    override fun onStop() {
        super.onStop()
        if (startedTarget && !isFinishing) {
            val check = Runnable {
                if (!isFinishing) {
                    TrampolineRegistry.signal(launchId, TrampolineRegistry.Kind.DIRECT)
                    finish()
                }
            }
            coverCheck = check
            handler.postDelayed(check, COVER_CONFIRM_MS)
        }
    }

    override fun onDestroy() {
        coverCheck?.let { handler.removeCallbacks(it) }
        super.onDestroy()
    }
}
