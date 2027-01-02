package com.elemnexus.gadget.launcher.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.UserManager
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.ui.MainActivity
import com.elemnexus.gadget.launcher.util.CeFiles
import com.elemnexus.gadget.launcher.util.CrashReporter
import com.elemnexus.gadget.launcher.util.SafeLogger
import com.elemnexus.gadget.launcher.util.SettingsStore

/**
 * Boot/update recovery (Spec §0.3, §0.5).
 *
 * Direct Boot aware. Before the first unlock the launcher stays
 * offline (pairing credentials are CE and unavailable): it records the
 * minimal DE boot metadata and, when the paired hint is set, posts the
 * generic "Unlock once to reconnect elem" notification. It never
 * claims commands can execute pre-unlock.
 *
 * After unlock (BOOT_COMPLETED with the user unlocked, or
 * USER_UNLOCKED), it starts SessionService when a pairing exists.
 * MY_PACKAGE_REPLACED is recorded for §0.5 update correlation.
 */
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_LOCKED_BOOT_COMPLETED -> {
                recordBootMeta(context, bootCompleted = true)
                if (SettingsStore.pairedHint(context)) {
                    postUnlockNotice(context)
                }
                SafeLogger.event(SafeLogger.Event.BOOT_RECOVERY, outcome = "locked_boot")
            }
            Intent.ACTION_BOOT_COMPLETED -> {
                recordBootMeta(context, bootCompleted = true)
                maybeStartSession(context)
            }
            Intent.ACTION_USER_UNLOCKED -> {
                recordBootMeta(context, bootCompleted = true)
                // CE is readable now: run crash reconciliation if the
                // process started pre-unlock and skipped it
                // (FIX-PASS-001 step 9).
                CrashReporter.reconcileIfNeeded(context)
                PairingManager.recoverStaging(context)
                maybeStartSession(context)
            }
            Intent.ACTION_MY_PACKAGE_REPLACED -> {
                recordBootMeta(context, packageReplaced = true)
                maybeStartSession(context)
            }
        }
    }

    private fun maybeStartSession(context: Context) {
        val um = context.getSystemService(Context.USER_SERVICE) as? UserManager
        val unlocked = um?.isUserUnlocked ?: false
        if (!unlocked) {
            if (SettingsStore.pairedHint(context)) postUnlockNotice(context)
            return
        }
        if (PairingManager.isPaired(context)) {
            SettingsStore.setPairedHint(context, true)
            SessionService.start(context)
            SafeLogger.event(SafeLogger.Event.BOOT_RECOVERY, outcome = "session_started")
        }
    }

    private fun recordBootMeta(
        context: Context,
        bootCompleted: Boolean = false,
        packageReplaced: Boolean = false
    ) {
        val prefs = CeFiles.deContext(context)
            .getSharedPreferences("boot_meta", Context.MODE_PRIVATE)
        val edit = prefs.edit()
        val now = System.currentTimeMillis()
        if (bootCompleted) edit.putLong("boot_completed_at", now)
        if (packageReplaced) edit.putLong("package_replaced_at", now)
        edit.apply()
    }

    private fun postUnlockNotice(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(SessionService.CHANNEL_ID) == null) {
            nm.createNotificationChannel(
                NotificationChannel(
                    SessionService.CHANNEL_ID, "Gadget session",
                    NotificationManager.IMPORTANCE_LOW
                )
            )
        }
        val openApp = PendingIntent.getActivity(
            context, 1,
            Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notification = Notification.Builder(context, SessionService.CHANNEL_ID)
            .setSmallIcon(android.R.drawable.presence_online)
            .setContentTitle("ELEM Launcher")
            .setContentText("Unlock once to reconnect elem")
            .setContentIntent(openApp)
            .build()
        // F-01: the ID is UnlockNoticePolicy's — SessionService
        // cancels this exact notice when the session connects.
        nm.notify(UnlockNoticePolicy.NOTIFICATION_ID, notification)
    }
}
