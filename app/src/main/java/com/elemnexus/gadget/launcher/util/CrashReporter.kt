package com.elemnexus.gadget.launcher.util

import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.content.Context
import android.os.Build
import android.os.UserManager
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

/**
 * §0.5 run markers, dirty-shutdown detection, and termination reports.
 *
 * Shared design with the standby gadget; this is the launcher instance.
 *
 * - [reconcileOnStartup] runs once CE is available, BEFORE the SDK
 *   session starts: it consumes DE boot/update correlation metadata,
 *   reconciles any persisted uncaught-exception record and
 *   [ApplicationExitInfo] against the previous run marker, queues at
 *   most ONE sanitized report per incident (a crash report supersedes a
 *   dirty-shutdown candidate), then writes the new run's marker.
 * - The uncaught-exception handler persists a sanitized record
 *   (exception class + this app's stack frames only; never the message)
 *   for the next launch to queue.
 * - Only an explicit app-requested full shutdown — the user tapping
 *   **Shut down** in Settings — marks a run clean, via
 *   [requestOrderlyShutdown] + [completeOrderlyShutdown]. Ordinary
 *   lifecycle callbacks never mark clean.
 *
 * Reports land in the CE event queue (filesDir/event_queue) and are
 * delivered by the Python overlay; they are deleted only after the
 * matching `crash.report.ack` (G7).
 */
object CrashReporter {

    private const val MARKER_NAME = "run_state.marker"
    private const val ORDERLY_FLAG = "orderly_stop_requested"
    private const val APP_ID = "launcher"

    @Volatile
    private var currentRunId: String = ""

    @Volatile
    private var reconciledThisProcess = false

    fun currentIncidentId(): String = currentRunId

    /**
     * FIX-PASS-001 step 9: reconciliation runs once per process, from
     * whichever entry point first has CE available — Application
     * create, or the USER_UNLOCKED receiver when the process was
     * started pre-unlock (previously a pre-unlock start skipped
     * reconciliation for the whole process lifetime).
     */
    fun reconcileIfNeeded(context: Context) {
        if (reconciledThisProcess) return
        if (!isCeAvailable(context)) return
        // FIX-PASS-002 (Meta N-07): the latch is set only AFTER
        // reconciliation completes. Setting it first meant a throw
        // during startup reconciliation permanently suppressed
        // reconciliation for the rest of the process.
        //
        // FIX-PASS-003 (META-BRIDGE-015 item 2): a reconciliation
        // failure must NEVER crash startup. Both callers —
        // LauncherApp.onCreate and the BootReceiver USER_UNLOCKED
        // path — run on the process-start path and neither catches;
        // an uncaught throw here crash-loops the app on every launch
        // (Meta 015: the latch fix alone is ineffective without this
        // catch). The failure is caught HERE, logged payload-free
        // (event + exception class only, never the message), and the
        // latch stays UNSET so a later entry point in the same
        // process can retry reconciliation.
        try {
            reconcileOnStartup(context)
        } catch (e: Exception) {
            SafeLogger.event(
                SafeLogger.Event.BOOT_RECOVERY,
                outcome = "reconcile_failed",
                reason = e.javaClass.simpleName.take(40)
            )
            return
        }
        reconciledThisProcess = true
    }

    fun isCeAvailable(context: Context): Boolean {
        val um = context.getSystemService(Context.USER_SERVICE) as? UserManager
        return um?.isUserUnlocked ?: true
    }

    // ---------------------------------------------------------------
    // Uncaught-exception capture
    // ---------------------------------------------------------------

    fun installExceptionHandler(context: Context) {
        val appContext = context.applicationContext
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            try {
                persistCrashRecord(appContext, throwable)
            } catch (_: Exception) {
                // Best effort only; never mask the original crash.
            }
            previous?.uncaughtException(thread, throwable)
        }
    }

    private fun persistCrashRecord(context: Context, throwable: Throwable) {
        if (!isCeAvailable(context)) return
        val incident = currentRunId.ifEmpty { readMarker(context)?.optString("run_id") ?: "" }
        if (incident.isEmpty()) return
        val frames = JSONArray()
        for (el in throwable.stackTrace) {
            if (el.className.startsWith("com.elemnexus.gadget.launcher")) {
                frames.put("${el.className}.${el.methodName}(${el.fileName}:${el.lineNumber})")
            }
        }
        val record = JSONObject()
            .put("incident_id", incident)
            .put("exception_class", throwable.javaClass.name)
            .put("stack", frames)
            .put("occurred_at", System.currentTimeMillis())
        val file = File(CeFiles.crashPendingDir(context), "$incident.json")
        CeFiles.atomicWriteText(file, record.toString(), 0b110000000) // 0600
    }

    // ---------------------------------------------------------------
    // Startup reconciliation
    // ---------------------------------------------------------------

    fun reconcileOnStartup(context: Context) {
        if (!isCeAvailable(context)) return
        val now = System.currentTimeMillis()
        val marker = readMarker(context)
        val bootMeta = readBootMeta(context)
        val pendingCrashes = readPendingCrashes(context)
        val pendingCrash = pendingCrashes.firstOrNull {
            it.optString("incident_id") == (marker?.optString("run_id") ?: "")
        } ?: pendingCrashes.firstOrNull()

        // FIX-PASS-002 (Meta N-07): an incident counts as handled
        // ONLY when its report was actually queued above. The old
        // code marked the SELECTED pending record handled even when
        // the marker branch never queued it (e.g. the previous run
        // was clean), so the per-file loop skipped it and the delete
        // below destroyed an unqueued record.
        val queuedIncidents = mutableSetOf<String>()
        if (marker != null) {
            val prevRunId = marker.optString("run_id")
            val prevStartedAt = marker.optLong("started_at")
            val prevClean = marker.optBoolean("clean", false)
            val exit = correlatedExit(context, prevStartedAt)
            val rebootCorrelated =
                (bootMeta?.optLong("boot_completed_at", 0) ?: 0) > prevStartedAt
            val updateCorrelated =
                (bootMeta?.optLong("package_replaced_at", 0) ?: 0) > prevStartedAt

            when {
                // A crash report supersedes any dirty-shutdown candidate
                // for the same incident (§0.5 rule 5).
                pendingCrash != null && pendingCrash.optString("incident_id") == prevRunId -> {
                    queueReport(
                        context,
                        reportType = "crash",
                        incidentId = prevRunId,
                        occurredAt = pendingCrash.optLong("occurred_at", now),
                        terminationReason = exit?.second ?: "crash",
                        exceptionClass = pendingCrash.optString("exception_class"),
                        stack = pendingCrash.optJSONArray("stack")
                    )
                    queuedIncidents += prevRunId
                }
                prevClean || rebootCorrelated || updateCorrelated -> {
                    // Expected termination: no report.
                }
                else -> {
                    queueReport(
                        context,
                        reportType = "dirty_shutdown",
                        incidentId = prevRunId,
                        occurredAt = exit?.first ?: now,
                        terminationReason = exit?.second ?: "unknown",
                        exceptionClass = null,
                        stack = null
                    )
                }
            }
        } else if (pendingCrash != null) {
            // Crash record without a readable marker: still one report.
            val incident = pendingCrash.optString("incident_id")
            queueReport(
                context,
                reportType = "crash",
                incidentId = incident,
                occurredAt = pendingCrash.optLong("occurred_at", now),
                terminationReason = "crash",
                exceptionClass = pendingCrash.optString("exception_class"),
                stack = pendingCrash.optJSONArray("stack")
            )
            if (incident.isNotEmpty()) queuedIncidents += incident
        }

        // FIX-PASS-001 step 9: pending records are consumed PER FILE.
        // The old code read an arbitrary first file and then deleted
        // ALL pending files, losing records from other incidents.
        // Here every remaining record gets its own queued report
        // (deduped by the stable report_id filename), and each file
        // is deleted only after its report is queued. A record whose
        // incident was NOT queued above is never skipped (N-07).
        for (record in pendingCrashes) {
            val incident = record.optString("incident_id")
            if (incident.isEmpty() || incident in queuedIncidents) continue
            queueReport(
                context,
                reportType = "crash",
                incidentId = incident,
                occurredAt = record.optLong("occurred_at", now),
                terminationReason = "crash",
                exceptionClass = record.optString("exception_class"),
                stack = record.optJSONArray("stack")
            )
            queuedIncidents += incident
        }
        CeFiles.crashPendingDir(context).listFiles()?.forEach { it.delete() }

        // Write the new run's marker (clean:false until an orderly
        // shutdown completes).
        currentRunId = UUID.randomUUID().toString()
        val newMarker = JSONObject()
            .put("schema", 1)
            .put("run_id", currentRunId)
            .put("started_at", now)
            .put("app_version", appVersion(context))
            .put("clean", false)
        CeFiles.atomicWriteText(markerFile(context), newMarker.toString(), 0b110000000)
        SafeLogger.event(SafeLogger.Event.BOOT_RECOVERY, outcome = "reconciled")
    }

    // ---------------------------------------------------------------
    // Orderly shutdown (§0.5 rules 2 + N13)
    // ---------------------------------------------------------------

    /** Called ONLY by the Settings "Shut down" action. The flag
     *  carries the requesting run's ID (FIX-PASS-001 step 9): a stale
     *  flag left by an older run can no longer suppress a later run's
     *  dirty-shutdown report. */
    fun requestOrderlyShutdown(context: Context) {
        val runId = currentRunId.ifEmpty {
            readMarker(context)?.optString("run_id") ?: ""
        }
        CeFiles.atomicWriteText(
            File(CeFiles.ceFilesDir(context), ORDERLY_FLAG), runId, 0b110000000
        )
    }

    fun orderlyShutdownRequested(context: Context): Boolean {
        val flag = File(CeFiles.ceFilesDir(context), ORDERLY_FLAG)
        if (!flag.exists()) return false
        val boundRun = try {
            flag.readText().trim()
        } catch (_: Exception) {
            ""
        }
        val markerRun = readMarker(context)?.optString("run_id") ?: ""
        return boundRun.isNotEmpty() && boundRun == markerRun
    }

    /**
     * Called from SessionService teardown when, and only when, an
     * orderly shutdown was requested for THIS run. Atomically marks
     * the run clean.
     */
    fun completeOrderlyShutdown(context: Context) {
        val marker = readMarker(context) ?: return
        marker.put("clean", true)
        CeFiles.atomicWriteText(markerFile(context), marker.toString(), 0b110000000)
        File(CeFiles.ceFilesDir(context), ORDERLY_FLAG).delete()
    }

    // ---------------------------------------------------------------
    // Queue
    // ---------------------------------------------------------------

    private const val MAX_QUEUED_REPORTS = 32

    private fun pruneQueue(context: Context) {
        val files = CeFiles.eventQueueDir(context).listFiles() ?: return
        if (files.size < MAX_QUEUED_REPORTS) return
        files.sortedBy { it.lastModified() }
            .take(files.size - MAX_QUEUED_REPORTS + 1)
            .forEach { it.delete() }
    }

    private fun queueReport(
        context: Context,
        reportType: String,
        incidentId: String,
        occurredAt: Long,
        terminationReason: String,
        exceptionClass: String?,
        stack: JSONArray?
    ) {
        if (incidentId.isEmpty()) return
        pruneQueue(context)
        // report_id is deterministically stable per incident (§0.5 rule 4).
        val reportId = "rpt-$incidentId"
        val file = File(CeFiles.eventQueueDir(context), "$reportId.json")
        if (file.exists()) return // one logical report per incident
        val report = JSONObject()
            .put("event", "crash.report")
            .put("event_id", "evt-$incidentId")
            .put("report_id", reportId)
            .put("incident_id", incidentId)
            .put("report_type", reportType)
            .put("app", APP_ID)
            .put("app_version", appVersion(context))
            .put("occurred_at", occurredAt)
            .put("android_sdk", Build.VERSION.SDK_INT)
            .put("device_model", Build.MODEL ?: "unknown")
            .put("abi", Build.SUPPORTED_ABIS.firstOrNull() ?: "unknown")
            .put("termination_reason", terminationReason)
        if (exceptionClass != null) report.put("exception_class", exceptionClass)
        else report.put("exception_class", JSONObject.NULL)
        if (stack != null) report.put("stack", stack) else report.put("stack", JSONObject.NULL)
        report.put("session_state", "offline")
        CeFiles.atomicWriteText(file, report.toString(), 0b110000000)
        SafeLogger.event(SafeLogger.Event.CRASH_QUEUED, outcome = reportType)
    }

    fun pendingCrashReports(context: Context): Int =
        CeFiles.eventQueueDir(context).listFiles()?.size ?: 0

    // ---------------------------------------------------------------
    // Internals
    // ---------------------------------------------------------------

    private fun markerFile(context: Context): File =
        File(CeFiles.ceFilesDir(context), MARKER_NAME)

    private fun readMarker(context: Context): JSONObject? {
        val f = markerFile(context)
        if (!f.exists()) return null
        return try {
            JSONObject(f.readText())
        } catch (_: Exception) {
            null
        }
    }

    private fun readPendingCrashes(context: Context): List<JSONObject> {
        val files = CeFiles.crashPendingDir(context).listFiles() ?: return emptyList()
        val records = mutableListOf<JSONObject>()
        for (file in files.sortedBy { it.name }) {
            try {
                records.add(JSONObject(file.readText()))
            } catch (_: Exception) {
                // An unreadable record is dropped with its file below.
            }
        }
        return records
    }

    /** DE boot metadata written by BootReceiver (§0.5 rule 3). */
    private fun readBootMeta(context: Context): JSONObject? {
        val prefs = CeFiles.deContext(context)
            .getSharedPreferences("boot_meta", Context.MODE_PRIVATE)
        if (!prefs.contains("boot_completed_at") && !prefs.contains("package_replaced_at")) {
            return null
        }
        return JSONObject()
            .put("boot_completed_at", prefs.getLong("boot_completed_at", 0))
            .put("package_replaced_at", prefs.getLong("package_replaced_at", 0))
    }

    /** Returns (exit timestamp, safe reason) for the previous run, if correlatable. */
    private fun correlatedExit(context: Context, startedAt: Long): Pair<Long, String>? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return null
        return try {
            val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
            val exits = am.getHistoricalProcessExitReasons(context.packageName, 0, 5)
            val match = exits.firstOrNull { it.timestamp >= startedAt } ?: return null
            Pair(match.timestamp, mapExitReason(match.reason))
        } catch (_: Exception) {
            null
        }
    }

    private fun mapExitReason(reason: Int): String = when (reason) {
        ApplicationExitInfo.REASON_CRASH, ApplicationExitInfo.REASON_CRASH_NATIVE -> "crash"
        ApplicationExitInfo.REASON_ANR -> "anr"
        ApplicationExitInfo.REASON_SIGNALED -> "signaled"
        ApplicationExitInfo.REASON_USER_REQUESTED -> "user_requested"
        ApplicationExitInfo.REASON_LOW_MEMORY -> "low_memory"
        ApplicationExitInfo.REASON_EXCESSIVE_RESOURCE_USAGE -> "excessive_resource_usage"
        ApplicationExitInfo.REASON_PACKAGE_UPDATED -> "package_updated"
        else -> "other"
    }

    private fun appVersion(context: Context): String = try {
        @Suppress("DEPRECATION")
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "unknown"
    } catch (_: Exception) {
        "unknown"
    }
}
