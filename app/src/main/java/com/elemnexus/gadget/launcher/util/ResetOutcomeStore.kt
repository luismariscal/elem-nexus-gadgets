package com.elemnexus.gadget.launcher.util

import android.content.Context
import org.json.JSONObject
import java.io.File

/**
 * Pairing-reset outcome record (FIX-PASS-012, E4 pattern audit).
 *
 * E4-N01: the Settings reset outcome used to live ONLY in the
 * activity's status TextView and a Toast. A rotation mid-reset
 * destroyed the activity; the worker's result posted to the dead
 * instance and was dropped by its isDestroyed guard, so the
 * outcome — reset done, or DEFERRED with pairing unchanged — was
 * silently lost, and the recreated screen showed a fresh enabled
 * button with no trace of what happened.
 *
 * The class fix: the outcome is a persisted record, written BEFORE
 * any display, and the screen re-renders from the record on every
 * onCreate. States: in_progress (written when the reset starts,
 * before the worker runs), done, deferred. [resolve] is the pure
 * render decision: a stale in_progress with pairing intact means
 * the process died mid-reset (INTERRUPTED — pairing untouched, the
 * reset may be retried); a stale in_progress with pairing GONE
 * means the reset landed and only its report was lost (DONE).
 *
 * Holds only {state, ts} — no pairing material, ever. CE storage,
 * same discipline as LastCommandStore.
 */
object ResetOutcomeStore {

    const val STATE_IN_PROGRESS = "in_progress"
    const val STATE_DONE = "done"
    const val STATE_DEFERRED = "deferred"

    /**
     * A live reset quiesces within stop_and_wait's 10 s bound plus
     * scheduling slack; an in_progress record older than this is
     * not a live reset.
     */
    const val STALE_MS = 60_000L

    data class Record(val state: String, val ts: Long)

    enum class Display { NONE, IN_PROGRESS, DONE, DEFERRED, INTERRUPTED }

    /** Pure render decision (JVM-testable; no Android calls). */
    fun resolve(record: Record?, now: Long, paired: Boolean): Display = when {
        record == null -> Display.NONE
        // A completed reset whose purpose has been consumed by a
        // successful re-pair is history, not a live outcome.
        record.state == STATE_DONE && paired -> Display.NONE
        record.state == STATE_DONE -> Display.DONE
        record.state == STATE_DEFERRED -> Display.DEFERRED
        record.state == STATE_IN_PROGRESS && !paired -> Display.DONE
        record.state == STATE_IN_PROGRESS && now - record.ts <= STALE_MS ->
            Display.IN_PROGRESS
        record.state == STATE_IN_PROGRESS -> Display.INTERRUPTED
        else -> Display.NONE
    }

    private fun file(context: Context): File =
        File(CeFiles.ceFilesDir(context), "reset_outcome.json")

    fun save(context: Context, state: String) {
        CeFiles.atomicWriteText(
            file(context),
            toJson(Record(state, System.currentTimeMillis())).toString()
        )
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
    internal fun toJson(record: Record): JSONObject =
        JSONObject().put("state", record.state).put("ts", record.ts)

    /** Pure JSON mapping (JVM-testable; no Android calls). */
    internal fun fromJson(json: JSONObject): Record = Record(
        state = json.optString("state"),
        ts = json.optLong("ts")
    )
}
