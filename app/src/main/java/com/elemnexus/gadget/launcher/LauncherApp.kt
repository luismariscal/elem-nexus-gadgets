package com.elemnexus.gadget.launcher

import android.app.Application
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.launch.FallbackNotifier
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.service.SessionService
import com.elemnexus.gadget.launcher.util.CrashReporter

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
            // reconcileIfNeeded (FIX-PASS-001 step 9): if this process
            // started pre-unlock, the USER_UNLOCKED receiver runs it.
            CrashReporter.reconcileIfNeeded(this)
            PairingManager.recoverStaging(this)
        }
    }
}
