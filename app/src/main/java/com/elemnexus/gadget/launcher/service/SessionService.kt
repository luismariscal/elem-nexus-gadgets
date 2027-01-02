package com.elemnexus.gadget.launcher.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.ui.MainActivity
import com.elemnexus.gadget.launcher.util.CeFiles
import com.elemnexus.gadget.launcher.util.CrashReporter
import com.elemnexus.gadget.launcher.util.SafeLogger
import com.elemnexus.gadget.launcher.util.SettingsStore

/**
 * SessionService — foreground service (type specialUse) owning the
 * Chaquopy runtime and the Muse session (Spec §1, L2).
 *
 * Persistent ongoing status notification; reconnect backoff is the
 * upstream Service's (1s floor growing to minutes, with jitter in the
 * overlay). Not Direct Boot credential-accessible: before the first
 * unlock it does not start, and BootReceiver posts the generic
 * "Unlock once to reconnect elem" notice instead (§0.3).
 *
 * Its §0.5 shutdown hook marks the run clean ONLY when an explicit
 * app-requested full shutdown was requested (Settings > Shut down).
 */
class SessionService : Service() {

    companion object {
        const val CHANNEL_ID = "session_status"
        private const val NOTIFICATION_ID = 4100
        private const val ACTION_STOP = "com.elemnexus.gadget.launcher.STOP_SESSION"

        fun start(context: Context) {
            // FGS start failures are handled and reported, never
            // thrown into callers (FIX-PASS-001 step 9).
            try {
                ContextCompat.startForegroundService(
                    context, Intent(context, SessionService::class.java)
                )
            } catch (e: Exception) {
                SafeLogger.event(
                    SafeLogger.Event.SESSION_STATE,
                    outcome = "fgs_start_failed",
                    reason = e.javaClass.simpleName.take(40)
                )
            }
        }

        fun stop(context: Context) {
            context.startService(
                Intent(context, SessionService::class.java).setAction(ACTION_STOP)
            )
        }

        fun createChannel(context: Context) {
            val nm = context.getSystemService(NotificationManager::class.java)
            if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                nm.createNotificationChannel(
                    NotificationChannel(
                        CHANNEL_ID, "Gadget session",
                        NotificationManager.IMPORTANCE_LOW
                    ).apply { description = "Persistent Muse gadget session status" }
                )
            }
        }
    }

    @Volatile
    private var pythonStarted = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createChannel(this)
        GadgetBridge.sessionStateListener = { state -> updateNotification(state) }
        try {
            startForegroundWith(buildNotification(GadgetBridge.sessionState))
        } catch (e: Exception) {
            // e.g. ForegroundServiceStartNotAllowedException: stop
            // cleanly instead of crashing the process (step 9).
            SafeLogger.event(
                SafeLogger.Event.SESSION_STATE,
                outcome = "fgs_start_failed",
                reason = e.javaClass.simpleName.take(40)
            )
            stopSelf()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopPython()
            stopSelf()
            return START_NOT_STICKY
        }
        if (!PairingManager.isPaired(this)) {
            // Boot/UI paths gate on pairing; an unpaired start is a
            // no-op with an honest status, never a fake session.
            updateNotification("offline")
            stopSelf()
            return START_NOT_STICKY
        }
        SettingsStore.setPairedHint(this, true)
        startPythonIfNeeded()
        return START_STICKY
    }

    override fun onDestroy() {
        stopPython()
        // §0.5: only an explicit app-requested full shutdown marks clean.
        if (CrashReporter.orderlyShutdownRequested(this)) {
            CrashReporter.completeOrderlyShutdown(this)
        }
        GadgetBridge.sessionStateListener = null
        super.onDestroy()
    }

    private fun startPythonIfNeeded() {
        if (pythonStarted) {
            // Python-thread death detection (FIX-PASS-001 step 9): if
            // the service thread died underneath us, restart it
            // instead of leaving a stale "running" state. (The Python
            // side also notifies "offline" on thread death.)
            val alive = try {
                Python.isStarted() &&
                    Python.getInstance().getModule("elemlaunch.service")
                        .callAttr("is_running").toBoolean()
            } catch (_: Exception) {
                false
            }
            if (alive) return
            pythonStarted = false
        }
        pythonStarted = true
        SafeLogger.event(SafeLogger.Event.SESSION_START)
        val stateDir = CeFiles.musegadgetStateDir(this).absolutePath
        Thread({
            try {
                if (!Python.isStarted()) {
                    Python.start(AndroidPlatform(this))
                }
                val module = Python.getInstance().getModule("elemlaunch.service")
                module.callAttr("start", stateDir, GadgetBridge)
            } catch (e: Exception) {
                // Exception text can carry payload fragments; log class only.
                SafeLogger.event(
                    SafeLogger.Event.SESSION_STATE,
                    outcome = "start_failed",
                    reason = e.javaClass.simpleName.take(40)
                )
                GadgetBridge.notifySessionState("offline")
            }
        }, "elemlaunch-session").start()
    }

    private fun stopPython() {
        if (!pythonStarted) return
        pythonStarted = false
        try {
            if (Python.isStarted()) {
                Python.getInstance().getModule("elemlaunch.service").callAttr("stop")
            }
        } catch (_: Exception) {
        }
        SafeLogger.event(SafeLogger.Event.SESSION_STOP)
        GadgetBridge.notifySessionState("offline")
    }

    private fun startForegroundWith(notification: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(
                NOTIFICATION_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun buildNotification(state: String): Notification {
        val openApp = PendingIntent.getActivity(
            this, 0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val text = when (state) {
            "connected" -> "Connected to elem"
            "reconnecting" -> "Reconnecting…"
            "locked_credentials" -> "Unlock once to reconnect elem"
            else -> "Offline"
        }
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.presence_online)
            .setContentTitle("ELEM Launcher")
            .setContentText(text)
            .setContentIntent(openApp)
            .setOngoing(true)
            .build()
    }

    private fun updateNotification(state: String) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIFICATION_ID, buildNotification(state))
        // F-01 (LAUNCHER-014): the connected transition is where
        // BootReceiver's pre-unlock "Unlock once" notice becomes
        // stale — cancel it here, at the transition itself.
        UnlockNoticePolicy.cancelIfStale(this, state)
    }
}
