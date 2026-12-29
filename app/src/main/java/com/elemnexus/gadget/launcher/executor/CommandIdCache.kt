package com.elemnexus.gadget.launcher.executor

import android.content.Context
import org.json.JSONObject
import java.io.File
import com.elemnexus.gadget.launcher.util.CeFiles

/**
 * §0.1 command-ID deduplication cache (CE private store).
 *
 * - Before a side-effecting handler runs, its inbound command ID is
 *   atomically claimed here.
 * - A retry whose ID already has a terminal result receives the cached
 *   terminal envelope without re-executing the handler.
 * - A concurrent retry of an in-progress ID is answered
 *   COMMAND_IN_PROGRESS (retryable) by the executor.
 * - Reusing an ID for a different command name is COMMAND_ID_REUSED.
 * - Retention: last 256 TERMINAL IDs or 24 hours, whichever expires
 *   first. In-progress entries are never pruned WHILE LIVE
 *   (FIX-PASS-002, Meta N-09): evicting a live claim would let
 *   complete() silently no-op and a retry re-execute.
 * - BOUNDED in-progress (FIX-PASS-003, META-BRIDGE-015 item 4): a
 *   claim may stay in-progress at most IN_PROGRESS_DEADLINE_MS
 *   (10 minutes — 20x the largest catalog timeout of 30s, so no
 *   handler that could still be running is ever touched). A claim
 *   older than the deadline is by definition abandoned (its caller
 *   timed out long ago): prune CONVERTS it to a terminal
 *   COMMAND_OUTCOME_UNKNOWN envelope — never a silent drop — so a
 *   late retry is answered "unknown" instead of re-executing, and
 *   the entry then counts against the normal terminal cap. On top
 *   of that, at most MAX_IN_PROGRESS_ENTRIES (64) claims may be
 *   in-progress at once; a NEW claim past the cap is refused
 *   (COMMAND_CACHE_BUSY, retryable) — live claims are never evicted
 *   to make room.
 * - VALIDATED entries (FIX-PASS-003, META-BRIDGE-015 item 7): every
 *   loaded entry is structurally checked (known state, envelope
 *   present exactly for terminal entries, non-empty command).
 *   A corrupt entry is DROPPED with a payload-free log line instead
 *   of poisoning its ID — the old code reached envelope!! on a
 *   terminal entry whose envelope was missing and threw on every
 *   retry of that ID.
 * - An in-progress entry left behind by a dead process is reconciled
 *   at cache load to a terminal COMMAND_OUTCOME_UNKNOWN (retryable)
 *   envelope: the side effect may or may not have happened, and the
 *   honest answer is "unknown", never a blind duplicate execution.
 *   (Only for claims that REACHED disk — see persist().)
 *
 * Cached envelopes are CE-private and are never logged or displayed.
 * No raw command payloads are stored — only the envelope, whose
 * contents are already payload-free by construction.
 */
class CommandIdCache(context: Context) {

    sealed class Claim {
        object New : Claim()
        object InProgress : Claim()
        object ReusedOtherCommand : Claim()

        /** FIX-PASS-003: the in-progress cap is full; this NEW claim
         *  is refused (retryable) without evicting any live claim. */
        object TooManyInProgress : Claim()
        data class Terminal(val envelope: JSONObject) : Claim()
    }

    internal data class Entry(
        val command: String,
        val state: String, // "in_progress" | "terminal"
        val envelope: JSONObject?,
        val claimedAt: Long
    )

    private val file: File = File(CeFiles.ceFilesDir(context), "command_id_cache.json")
    private val entries = LinkedHashMap<String, Entry>()

    init {
        load()
        reconcileStaleInProgress(context)
    }

    @Synchronized
    fun claim(id: String, command: String): Claim {
        // Prune FIRST (FIX-PASS-001): an expired terminal entry must
        // never be replayed as if it were still within retention.
        prune()
        // FIX-PASS-003 (item 7): never let a structurally corrupt
        // entry answer a claim — drop it and treat the ID as
        // unclaimed, instead of throwing on envelope!! and poisoning
        // the ID for every retry. (Load validates too; this is the
        // belt-and-braces check at the point of use.)
        val found = entries[id]
        if (found != null && !isValidEntry(found)) {
            entries.remove(id)
            com.elemnexus.gadget.launcher.util.SafeLogger.event(
                com.elemnexus.gadget.launcher.util.SafeLogger.Event.BOOT_RECOVERY,
                outcome = "id_cache_entry_dropped"
            )
            persist()
        }
        val existing = entries[id]
        if (existing != null) {
            if (existing.command != command) return Claim.ReusedOtherCommand
            return when (existing.state) {
                // isValidEntry above guarantees a terminal entry
                // carries its envelope, so !! cannot throw here.
                "terminal" -> Claim.Terminal(existing.envelope!!)
                else -> Claim.InProgress
            }
        }
        // FIX-PASS-003 (item 4): the in-progress cap. Refusing a NEW
        // claim past the cap bounds the map without ever evicting a
        // claim whose handler may still be running.
        if (entries.values.count { it.state == "in_progress" } >= MAX_IN_PROGRESS_ENTRIES) {
            return Claim.TooManyInProgress
        }
        entries[id] = Entry(command, "in_progress", null, System.currentTimeMillis())
        prune()
        persist()
        return Claim.New
    }

    @Synchronized
    fun complete(id: String, envelope: JSONObject) {
        val existing = entries[id] ?: return
        entries[id] = existing.copy(state = "terminal", envelope = envelope)
        prune()
        persist()
    }

    private fun reconcileStaleInProgress(context: Context) {
        var changed = false
        for ((id, entry) in entries) {
            if (entry.state == "in_progress") {
                entries[id] = entry.copy(
                    state = "terminal", envelope = outcomeUnknownEnvelope(id, entry)
                )
                changed = true
            }
        }
        if (changed) persist()
    }

    private fun prune() {
        val kept = prunedEntries(entries, System.currentTimeMillis())
        // FIX-PASS-003: compare CONTENT, not just size — prune can
        // now CONVERT an abandoned in-progress entry to terminal
        // without changing the entry count, and a size-only check
        // would silently discard that conversion.
        if (kept != entries) {
            entries.clear()
            entries.putAll(kept)
        }
    }

    private fun load() {
        if (!file.exists()) return
        try {
            val root = JSONObject(file.readText())
            val ids = root.keys()
            var dropped = 0
            while (ids.hasNext()) {
                val id = ids.next()
                val obj = root.getJSONObject(id)
                val entry = Entry(
                    command = obj.getString("command"),
                    state = obj.getString("state"),
                    envelope = if (obj.has("envelope")) obj.getJSONObject("envelope") else null,
                    claimedAt = obj.optLong("claimed_at")
                )
                // FIX-PASS-003 (item 7): validate BEFORE the entry
                // can answer a claim. A terminal entry without an
                // envelope, an unknown state string, or an
                // in-progress entry carrying an envelope is corrupt:
                // drop just that entry (payload-free log) instead of
                // letting it poison its ID. A record so malformed it
                // cannot even be parsed still lands in the catch
                // below and quarantines the whole file.
                if (isValidEntry(entry)) {
                    entries[id] = entry
                } else {
                    dropped++
                }
            }
            if (dropped > 0) {
                com.elemnexus.gadget.launcher.util.SafeLogger.event(
                    com.elemnexus.gadget.launcher.util.SafeLogger.Event.BOOT_RECOVERY,
                    outcome = "id_cache_entries_dropped",
                    count = dropped
                )
            }
        } catch (_: Exception) {
            // Corrupt cache (FIX-PASS-001): keep the damaged file aside
            // for diagnosis instead of silently discarding the dedup
            // record, and say so in the log.
            entries.clear()
            try {
                file.renameTo(File(file.parentFile, file.name + ".corrupt"))
            } catch (_: Exception) {
            }
            com.elemnexus.gadget.launcher.util.SafeLogger.event(
                com.elemnexus.gadget.launcher.util.SafeLogger.Event.BOOT_RECOVERY,
                outcome = "id_cache_reset"
            )
        }
    }

    private fun persist() {
        val root = JSONObject()
        for ((id, entry) in entries) {
            val obj = JSONObject()
                .put("command", entry.command)
                .put("state", entry.state)
                .put("claimed_at", entry.claimedAt)
            if (entry.envelope != null) obj.put("envelope", entry.envelope)
            root.put(id, obj)
        }
        try {
            CeFiles.atomicWriteText(file, root.toString(), 0b110000000)
        } catch (e: Exception) {
            // Honest limits (FIX-PASS-002, Meta N-09): the in-memory
            // map stays authoritative for THIS process, so same-
            // process retries still dedup. But if this persist fails
            // AND the process dies before a later persist succeeds,
            // the claim never reached disk, there is nothing to
            // reconcile at load, and a post-restart retry CAN
            // re-execute. The failure is logged, not hidden.
            com.elemnexus.gadget.launcher.util.SafeLogger.event(
                com.elemnexus.gadget.launcher.util.SafeLogger.Event.BOOT_RECOVERY,
                outcome = "id_cache_persist_failed"
            )
        }
    }

    companion object {
        const val MAX_TERMINAL_ENTRIES = 256
        const val RETENTION_MS = 24L * 60 * 60 * 1000

        /** FIX-PASS-003 (item 4): at most this many claims may be
         *  in-progress at once; new claims past the cap are refused
         *  by claim() instead of growing the cache without bound. */
        const val MAX_IN_PROGRESS_ENTRIES = 64

        /** FIX-PASS-003 (item 4): a claim older than this is
         *  abandoned, not live — the largest catalog timeout is
         *  30 s (elemlaunch.commands), so 10 minutes is 20x the
         *  longest any handler may legitimately run. Prune converts
         *  such claims to terminal COMMAND_OUTCOME_UNKNOWN; it never
         *  drops one silently and never touches a younger claim. */
        const val IN_PROGRESS_DEADLINE_MS = 10L * 60 * 1000

        /**
         * Structural validity of a cache entry (FIX-PASS-003,
         * item 7), pure and JVM-testable: the state is one of the
         * two known values, the envelope is present exactly for
         * terminal entries, and the command name is non-empty.
         * Anything else is corrupt and must be dropped, never used.
         */
        internal fun isValidEntry(entry: Entry): Boolean = when (entry.state) {
            "in_progress" -> entry.command.isNotEmpty() && entry.envelope == null
            "terminal" -> entry.command.isNotEmpty() && entry.envelope != null
            else -> false
        }

        /** The honest terminal envelope for a claim whose handler
         *  outcome will never be known (dead process at load, or
         *  abandoned past the in-progress deadline at prune). */
        internal fun outcomeUnknownEnvelope(id: String, entry: Entry): JSONObject =
            Envelope.error(
                id, entry.command,
                "COMMAND_OUTCOME_UNKNOWN",
                "the previous attempt's outcome is unknown",
                retryable = true
            )

        /**
         * The prune decision, pure and JVM-testable (FIX-PASS-002,
         * extended FIX-PASS-003): terminal entries expire by age
         * (24h) and then by count (eldest first, cap
         * [MAX_TERMINAL_ENTRIES]); in-progress entries are retained
         * while younger than [IN_PROGRESS_DEADLINE_MS], and older
         * ones are CONVERTED to terminal unknown-outcome entries
         * (which then fall under the terminal age/count rules) —
         * never silently dropped (Meta N-09 + BRIDGE-015 item 4).
         */
        internal fun prunedEntries(
            source: Map<String, Entry>,
            now: Long
        ): LinkedHashMap<String, Entry> {
            val cutoff = now - RETENTION_MS
            val inProgressDeadline = now - IN_PROGRESS_DEADLINE_MS
            val kept = LinkedHashMap<String, Entry>()
            for ((id, entry) in source) {
                when {
                    entry.state == "in_progress" && entry.claimedAt <= inProgressDeadline ->
                        kept[id] = entry.copy(
                            state = "terminal",
                            envelope = outcomeUnknownEnvelope(id, entry)
                        )
                    entry.state == "in_progress" -> kept[id] = entry
                    entry.claimedAt < cutoff -> continue
                    else -> kept[id] = entry
                }
            }
            var terminalCount = kept.values.count { it.state == "terminal" }
            val it = kept.entries.iterator()
            while (terminalCount > MAX_TERMINAL_ENTRIES && it.hasNext()) {
                if (it.next().value.state == "terminal") {
                    it.remove()
                    terminalCount--
                }
            }
            return kept
        }
    }
}
