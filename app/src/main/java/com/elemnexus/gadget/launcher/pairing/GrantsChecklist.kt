package com.elemnexus.gadget.launcher.pairing

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.elemnexus.gadget.launcher.launch.FallbackNotifier

/**
 * The L8 first-run grants checklist: exactly five items, each with a
 * one-line plain-language justification and a live granted/missing
 * state (Spec §4).
 *
 * 1. Nearby devices (BLE pairing)
 * 2. Draw over other apps (background launch opportunity)
 * 3. Full-screen notifications (locked-screen fallback)
 * 4. Battery: Unrestricted (session survives Doze policy)
 * 5. Notifications (session status + fallback)
 *
 * On API 26–30 the Nearby devices row also covers Android's
 * location-for-BLE-scan requirement; that does not add a sixth row.
 */
object GrantsChecklist {

    data class GrantItem(
        val label: String,
        val justification: String,
        val granted: Boolean,
        /** Runtime permissions to request, when that is the grant path. */
        val runtimePermissions: Array<String>? = null,
        /** Settings screen to open, when that is the grant path. */
        val settingsIntent: Intent? = null
    ) {
        override fun equals(other: Any?): Boolean {
            if (this === other) return true
            if (other !is GrantItem) return false
            return label == other.label && granted == other.granted
        }

        override fun hashCode(): Int = label.hashCode() * 31 + granted.hashCode()
    }

    fun build(context: Context): List<GrantItem> = listOf(
        nearbyDevices(context),
        drawOverApps(context),
        fullScreenNotifications(context),
        batteryUnrestricted(context),
        notifications(context)
    )

    fun allGranted(context: Context): Boolean = build(context).all { it.granted }

    private fun hasPermission(context: Context, permission: String): Boolean =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    private fun nearbyDevices(context: Context): GrantItem {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val perms = arrayOf(
                Manifest.permission.BLUETOOTH_SCAN,
                Manifest.permission.BLUETOOTH_CONNECT,
                Manifest.permission.BLUETOOTH_ADVERTISE
            )
            GrantItem(
                label = "Nearby devices",
                justification = "Lets the Muse app find and pair with this gadget over Bluetooth.",
                granted = perms.all { hasPermission(context, it) },
                runtimePermissions = perms
            )
        } else {
            GrantItem(
                label = "Nearby devices",
                justification = "Lets the Muse app find and pair over Bluetooth. On this Android version, pairing scans also need Location permission — it is used only for the pairing scan.",
                granted = hasPermission(context, Manifest.permission.ACCESS_FINE_LOCATION),
                runtimePermissions = arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)
            )
        }
    }

    private fun drawOverApps(context: Context): GrantItem =
        GrantItem(
            label = "Draw over other apps",
            justification = "Lets a launch open directly while another app is on screen; without it, launches arrive as notifications.",
            granted = Settings.canDrawOverlays(context),
            settingsIntent = Intent(
                Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                Uri.parse("package:" + context.packageName)
            )
        )

    private fun fullScreenNotifications(context: Context): GrantItem {
        val granted = FallbackNotifier.canUseFullScreenIntent(context)
        val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            Intent("android.settings.MANAGE_APP_USE_FULL_SCREEN_INTENT")
                .setData(Uri.parse("package:" + context.packageName))
        } else {
            null
        }
        return GrantItem(
            label = "Full-screen notifications",
            justification = "Lets a launch wake the locked screen so you can tap to open it.",
            granted = granted,
            settingsIntent = intent
        )
    }

    private fun batteryUnrestricted(context: Context): GrantItem {
        val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        return GrantItem(
            label = "Battery: Unrestricted",
            justification = "Keeps the gadget session connected instead of being put to sleep by battery policy.",
            granted = pm.isIgnoringBatteryOptimizations(context.packageName),
            settingsIntent = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        )
    }

    private fun notifications(context: Context): GrantItem {
        val enabled = NotificationManagerCompat.from(context).areNotificationsEnabled()
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            GrantItem(
                label = "Notifications",
                justification = "Shows the session status and the tap-to-open launch fallback.",
                granted = enabled && hasPermission(context, Manifest.permission.POST_NOTIFICATIONS),
                runtimePermissions = arrayOf(Manifest.permission.POST_NOTIFICATIONS)
            )
        } else {
            GrantItem(
                label = "Notifications",
                justification = "Shows the session status and the tap-to-open launch fallback.",
                granted = enabled,
                settingsIntent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
            )
        }
    }

    /** Performs the grant action for an item from an Activity. */
    fun act(activity: Activity, item: GrantItem, requestCode: Int) {
        when {
            item.runtimePermissions != null ->
                activity.requestPermissions(item.runtimePermissions, requestCode)
            item.settingsIntent != null ->
                try {
                    activity.startActivity(item.settingsIntent)
                } catch (_: Exception) {
                    // A settings surface may not exist on every OEM build;
                    // the row simply stays "missing" and actionable.
                }
        }
    }
}
