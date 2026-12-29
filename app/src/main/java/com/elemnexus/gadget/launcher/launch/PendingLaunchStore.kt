package com.elemnexus.gadget.launcher.launch

import android.content.Context
import org.json.JSONObject
import java.io.File
import com.elemnexus.gadget.launcher.util.CeFiles

/**
 * CE storage for fallback launch payloads (Spec §1). Keyed by
 * launch_id; deleted after consumption, cancellation, or 24 hours.
 * Notifications never contain the destination — only this store holds
 * the raw payload, and it never leaves CE storage.
 *
 * The stored record is {command, params, created_at}: the fallback
 * activity rebuilds the launch through the same validated builders the
 * original command used, so fidelity (including typed intent extras)
 * is preserved exactly.
 */
object PendingLaunchStore {

    private const val TTL_MS = 24L * 60 * 60 * 1000

    /** Rate/size discipline (FIX-PASS-001 step 10): pending launches
     *  are capped; the oldest are dropped first. */
    const val MAX_RECORDS = 8

    private fun dir(context: Context): File =
        File(CeFiles.ceFilesDir(context), "pending_launches").apply { mkdirs() }

    private fun file(context: Context, launchId: String): File =
        File(dir(context), "$launchId.json")

    fun put(context: Context, launchId: String, command: String, params: JSONObject) {
        prune(context)
        enforceCap(context)
        val record = JSONObject()
            .put("command", command)
            .put("params", params)
            .put("created_at", System.currentTimeMillis())
        CeFiles.atomicWriteText(file(context, launchId), record.toString(), 0b110000000)
    }

    private fun enforceCap(context: Context) {
        val files = dir(context).listFiles()?.toMutableList() ?: return
        val dated = files.mapNotNull { f ->
            try {
                f to JSONObject(f.readText()).optLong("created_at", 0)
            } catch (_: Exception) {
                f to 0L
            }
        }.sortedBy { it.second }
        var excess = dated.size - (MAX_RECORDS - 1)
        for ((f, _) in dated) {
            if (excess <= 0) break
            f.delete()
            excess--
        }
    }

    /**
     * Returns (command, params) or null when absent/expired.
     *
     * This is a NON-destructive read (FIX-PASS-003, E3-N03: renamed
     * from take() — the old name implied a destructive consume and
     * misled readers; [consume] is the destructive operation). The
     * record stays stored until consume() deletes it; only the
     * expired case deletes, as a prune side effect.
     */
    fun peek(context: Context, launchId: String): Pair<String, JSONObject>? {
        val f = file(context, launchId)
        if (!f.exists()) return null
        return try {
            val record = JSONObject(f.readText())
            val created = record.optLong("created_at", 0)
            if (System.currentTimeMillis() - created > TTL_MS) {
                f.delete()
                null
            } else {
                Pair(record.getString("command"), record.getJSONObject("params"))
            }
        } catch (_: Exception) {
            null
        }
    }

    fun consume(context: Context, launchId: String) {
        file(context, launchId).delete()
    }

    fun prune(context: Context) {
        val now = System.currentTimeMillis()
        dir(context).listFiles()?.forEach { f ->
            try {
                val created = JSONObject(f.readText()).optLong("created_at", 0)
                if (now - created > TTL_MS) f.delete()
            } catch (_: Exception) {
                f.delete()
            }
        }
    }
}
