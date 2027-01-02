package com.elemnexus.gadget.launcher.service

import android.app.NotificationManager
import android.content.Context

/**
 * F-01 unlock-notice lifecycle (LAUNCHER-014).
 *
 * BootReceiver posts the "Unlock once to reconnect elem" notice
 * pre-unlock (notification [NOTIFICATION_ID]); it is a one-shot
 * boot artifact, not live status. Before this pass nothing ever
 * cancelled it, so after the session connected it lingered next to
 * the live "Connected to elem" foreground notification until Luis
 * swiped it away — the stacked-notice confusion first seen Dec 30
 * and confirmed again in the Jan 2 acceptance screenshot.
 *
 * The rule: the unlock notice is stale exactly when the session
 * state is "connected". The cancel fires at the real connected
 * transition (SessionService's session-state listener) and,
 * defensively, whenever MainActivity renders while connected.
 *
 * The decision is pure Kotlin so it is unit-testable
 * (PairingStatusState pattern); [cancelIfStale] is the single
 * Android-side operation both call sites share.
 */
object UnlockNoticePolicy {

    /** BootReceiver's unlock-notice ID — pinned by unit test. */
    const val NOTIFICATION_ID = 4101

    /** Stale exactly on the connected transition — never on
     *  reconnecting/offline/locked_credentials, where the notice
     *  is either not posted yet or still telling the truth. */
    fun shouldCancel(sessionState: String): Boolean = sessionState == "connected"

    fun cancelIfStale(context: Context, sessionState: String) {
        if (!shouldCancel(sessionState)) return
        val nm = context.getSystemService(NotificationManager::class.java)
        nm?.cancel(NOTIFICATION_ID)
    }
}
