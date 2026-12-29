package com.elemnexus.gadget.launcher.util

import android.content.Context
import org.json.JSONObject
import java.io.File

/**
 * L9 last-command surface store. Holds ONLY
 * {command, ts, envelope_status, outcome?, reason?} — never a label,
 * query, URI, package, extras, address, or any other payload (Spec §1).
 */
object LastCommandStore {

    data class Record(
        val command: String,
        val ts: Long,
        val envelopeStatus: String,
        val outcome: String?,
        val reason: String?
    )

    private fun file(context: Context): File =
        File(CeFiles.ceFilesDir(context), "last_command.json")

    fun save(context: Context, record: Record) {
        val json = JSONObject()
            .put("command", SafeLogger.safeName(record.command))
            .put("ts", record.ts)
            .put("envelope_status", record.envelopeStatus)
        if (record.outcome != null) json.put("outcome", record.outcome)
        if (record.reason != null) json.put("reason", record.reason)
        CeFiles.atomicWriteText(file(context), json.toString())
    }

    fun load(context: Context): Record? {
        val f = file(context)
        if (!f.exists()) return null
        return try {
            val json = JSONObject(f.readText())
            Record(
                command = json.optString("command"),
                ts = json.optLong("ts"),
                envelopeStatus = json.optString("envelope_status"),
                outcome = if (json.has("outcome")) json.optString("outcome") else null,
                reason = if (json.has("reason")) json.optString("reason") else null
            )
        } catch (_: Exception) {
            null
        }
    }
}
