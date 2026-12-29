package com.elemnexus.gadget.launcher.launch

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * Posts the locked/blocked-launch fallback on channel
 * `launcher_fallback` at IMPORTANCE_HIGH (Spec §1). Both the
 * contentIntent and the fullScreenIntent target the explicit internal
 * FallbackLaunchActivity. The notification text is generic — it never
 * contains a destination, label, or payload.
 *
 * Returns whether the full-screen intent was attached (false when the
 * Android 14+ grant is denied; the high-importance notification is
 * still posted, per §0.2 step 7).
 */
object FallbackNotifier {

    const val CHANNEL_ID = "launcher_fallback"
    private const val LEGACY_NOTIFICATION_BASE = 4200
    private const val PREFS = "fallback_ids"
    private const val COUNTER_START = 100_000

    /**
     * FIX-PASS-001 step 7: PendingIntent identity ignores intent
     * extras, so two launches differing only in their launch_id extra
     * shared ONE PendingIntent under the old hash request code — and
     * the 4096-bucket notification IDs collided the same way. Every
     * post now allocates a unique, persisted request code AND
     * notification ID from a monotonic counter, stored per launch_id
     * so cancel() hits exactly the right pair.
     */
    @Synchronized
    private fun allocate(context: Context, launchId: String): Int {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val next = prefs.getInt("counter", COUNTER_START) + 1
        prefs.edit()
            .putInt("counter", next)
            .putInt("id:$launchId", next)
            .apply()
        return next
    }

    fun createChannel(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Launch fallback",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Opens a launch elem requested while the phone was locked or busy"
            }
            nm.createNotificationChannel(channel)
        }
    }

    fun canUseFullScreenIntent(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.UPSIDE_DOWN_CAKE) return true
        val nm = context.getSystemService(NotificationManager::class.java)
        return nm.canUseFullScreenIntent()
    }

    /** Posts the fallback; returns true if fullScreenIntent was attached. */
    fun post(context: Context, launchId: String): Boolean {
        createChannel(context)
        val intent = Intent(context, FallbackLaunchActivity::class.java).apply {
            putExtra(FallbackLaunchActivity.EXTRA_LAUNCH_ID, launchId)
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val allocatedId = allocate(context, launchId)
        val pending = PendingIntent.getActivity(
            context,
            allocatedId,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val fsiAllowed = canUseFullScreenIntent(context)
        val builder = Notification.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_dialog_map)
            .setContentTitle("elem asked to open something")
            .setContentText("Tap to continue the launch.")
            .setContentIntent(pending)
            .setAutoCancel(true)
            .setCategory(Notification.CATEGORY_CALL)
        if (fsiAllowed) {
            builder.setFullScreenIntent(pending, true)
        }
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.notify(allocatedId, builder.build())
        return fsiAllowed
    }

    fun cancel(context: Context, launchId: String) {
        val nm = context.getSystemService(NotificationManager::class.java)
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val allocatedId = prefs.getInt("id:$launchId", -1)
        if (allocatedId >= 0) {
            nm.cancel(allocatedId)
            prefs.edit().remove("id:$launchId").apply()
        } else {
            // Pre-fix-pass notifications used the legacy hash bucket.
            nm.cancel(LEGACY_NOTIFICATION_BASE + (launchId.hashCode() and 0xFFF))
        }
    }
}
