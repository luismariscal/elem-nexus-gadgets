package com.elemnexus.gadget.launcher

import android.app.Application
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.launch.FallbackNotifier
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.service.SessionService
import com.elemnexus.gadget.launcher.util.CrashReporter
import com.elemnexus.gadget.launcher.util.SafeLogger

/**
 * Application entry: installs the sanitized crash capture, performs
 * §0.5 startup reconciliation once CE is available (before any session
 * starts), recovers stale pairing staging, and creates the
 * notification channels.
 */
class LauncherApp : Application() {

    override fun onCreate() {
        super.onCreate()
        GadgetBridge.init(this)
        CrashReporter.installExceptionHandler(this)
        SessionService.createChannel(this)
        FallbackNotifier.createChannel(this)
        if (CrashReporter.isCeAvailable(this)) {
            // FIX-PASS-004 APP_START: was a sign-in left pending when
            // the process last died? The on-disk marker is the staged
            // token (presence + age only, never the value). Logged
            // BEFORE recoverStaging, which may wipe stale staging.
            val markerPresent = PairingManager.hasStagedToken(this)
            val markerAgeMs = if (markerPresent) {
                System.currentTimeMillis() -
                    PairingManager.tokenStagingFile(this).lastModified()
            } else {
                null
            }
            SafeLogger.event(
                SafeLogger.Event.APP_START,
                outcome = if (markerPresent) "signin_pending" else "no_pending_signin",
                durationMs = markerAgeMs
            )
            // reconcileIfNeeded (FIX-PASS-001 step 9): if this process
            // started pre-unlock, the USER_UNLOCKED receiver runs it.
            CrashReporter.reconcileIfNeeded(this)
            PairingManager.recoverStaging(this)
        }
    }
}
