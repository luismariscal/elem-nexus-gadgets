package com.elemnexus.gadget.launcher.util

import android.content.Context
import org.json.JSONObject
import java.io.File

/**
 * L9 last-command surface store. Holds ONLY
 * {command, invoke_id?, ts, envelope_status, outcome?, reason?} —
 * never a label, query, URI, package, extras, address, or any other
 * payload (Spec §1).
 *
 * FIX-PASS-012 (LAUNCHER-014, Meta seam 1): the record now carries
 * the pinned link-layer invoke ID VERBATIM — the `message.get("id")`
 * the invoke verifier protects. It is a correlation ID, not
 * a payload, and it is stored untransformed (never through
 * SafeLogger.safeName) so the card shows exactly the ID elem sent.
 * Records written before this pass simply have no invoke_id and
 * load back with a null invokeId.
 *
 * FIX-PASS-013 (LAUNCHER-015, META-BRIDGE-022 F1): the ID arrives
 * as the bridge request's own `invoke_id` field, threaded separately
 * from the request/correlation ID — never as the request ID — so an
 * uncorrelated dispatch records null here instead of the overlay's
 * per-call UUID.
 */
object LastCommandStore {

    data class Record(
        val command: String,
        val invokeId: String?,
        val ts: Long,
        val envelopeStatus: String,
        val outcome: String?,
        val reason: String?
    )

    private fun file(context: Context): File =
        File(CeFiles.ceFilesDir(context), "last_command.json")

    fun save(context: Context, record: Record) {
        CeFiles.atomicWriteText(file(context), toJson(record).toString())
    }

    fun load(context: Context): Record? {
        val f = file(context)
        if (!f.exists()) return null
        return try {
            fromJson(JSONObject(f.readText()))
        } catch (_: Exception) {
            null
        }
    }

    /** Pure JSON mapping (JVM-testable; no Android calls). */
    internal fun toJson(record: Record): JSONObject {
        val json = JSONObject()
            .put("command", SafeLogger.safeName(record.command))
            .put("ts", record.ts)
            .put("envelope_status", record.envelopeStatus)
        if (record.invokeId != null) json.put("invoke_id", record.invokeId)
        if (record.outcome != null) json.put("outcome", record.outcome)
        if (record.reason != null) json.put("reason", record.reason)
        return json
    }

    /** Pure JSON mapping (JVM-testable; no Android calls). */
    internal fun fromJson(json: JSONObject): Record = Record(
        command = json.optString("command"),
        invokeId = if (json.has("invoke_id")) json.optString("invoke_id") else null,
        ts = json.optLong("ts"),
        envelopeStatus = json.optString("envelope_status"),
        outcome = if (json.has("outcome")) json.optString("outcome") else null,
        reason = if (json.has("reason")) json.optString("reason") else null
    )
}
