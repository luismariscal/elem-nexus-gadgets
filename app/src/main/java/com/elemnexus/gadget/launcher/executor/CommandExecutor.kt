package com.elemnexus.gadget.launcher.executor

import android.content.Context
import org.json.JSONObject
import com.elemnexus.gadget.launcher.util.LastCommandStore
import com.elemnexus.gadget.launcher.util.SafeLogger

/**
 * CommandExecutor — dispatch table for exactly the six launcher
 * catalog commands, plus refusal handling (Spec §0.1, §2).
 *
 * - Upstream built-ins are never registered and never dispatched here:
 *   every non-catalog command string — including `system.run`,
 *   `file.read`, `file.write`, and `device.health` — is refused BY NAME
 *   with the full G5 refusal envelope.
 * - Transport-level `*.ack` messages never reach this executor; the
 *   Python transport layer routes them to the event queue (G7).
 * - FIX-PASS-001 (A1-04): the §0.1 command-ID claim happens BEFORE the
 *   catalog check, so refusals are claimed and cached exactly like
 *   every other terminal outcome — a retried refusal is answered from
 *   the cache, never re-decided. An empty inbound ID cannot be claimed
 *   (all empty IDs would collide in one cache slot), so it executes
 *   uncached.
 * - FIX-PASS-002 (A1-01): the Python overlay now forwards the link
 *   layer's real invoke ID as the bridge request ID
 *   (elemlaunch.invoke_patch), so transport retries of one invocation
 *   claim the same cache entry and dedup here exactly as §0.1
 *   requires. Requests without a reachable invoke ID still carry a
 *   per-call UUID from the overlay and execute uncached-by-transport
 *   (no retry can present their ID twice).
 */
class CommandExecutor(context: Context) {

    private val appContext = context.applicationContext
    private val commands = Commands(appContext)
    private val idCache = CommandIdCache(appContext)

    val catalog: Set<String> = CATALOG

    fun execute(id: String, command: String, params: JSONObject): JSONObject {
        SafeLogger.commandReceived(command)

        if (id.isEmpty()) {
            return dispatch(id, command, params)
        }
        when (val claim = idCache.claim(id, command)) {
            is CommandIdCache.Claim.Terminal -> return claim.envelope
            CommandIdCache.Claim.InProgress -> return Envelope.error(
                id, command, "COMMAND_IN_PROGRESS",
                "this command is already in progress", retryable = true
            )
            CommandIdCache.Claim.ReusedOtherCommand -> return Envelope.error(
                id, command, "COMMAND_ID_REUSED",
                "command id was already used for a different command", retryable = false
            )
            // FIX-PASS-003 (META-BRIDGE-015 item 4): the in-progress
            // cap is full — this NEW claim is refused retryable; no
            // live claim was evicted to make room for it.
            CommandIdCache.Claim.TooManyInProgress -> return Envelope.error(
                id, command, "COMMAND_CACHE_BUSY",
                "too many commands already in progress", retryable = true
            )
            CommandIdCache.Claim.New -> Unit
        }
        val envelope = dispatch(id, command, params)
        idCache.complete(id, envelope)
        return envelope
    }

    private fun dispatch(id: String, command: String, params: JSONObject): JSONObject {
        if (command !in CATALOG) {
            SafeLogger.commandRefused(command)
            val env = Envelope.notInCatalog(id, command)
            recordLast(id, command, env)
            return env
        }

        val result = try {
            when (command) {
                "navigate" -> commands.navigate(id, params)
                "open" -> commands.open(id, params)
                "intent" -> commands.intent(id, params)
                "places_list" -> commands.placesList(params)
                "places_set" -> commands.placesSet(params)
                "places_delete" -> commands.placesDelete(params)
                else -> throw IllegalStateException("catalog dispatch mismatch")
            }
        } catch (e: Exception) {
            // Never leak exception text (it can contain payloads, C1).
            HandlerResult.Error("INTERNAL", "internal error")
        }

        val envelope = when (result) {
            is HandlerResult.Ok -> Envelope.ok(id, command, result.result)
            is HandlerResult.Error -> Envelope.error(
                id, command, result.code, result.message, result.retryable, result.result
            )
            is HandlerResult.Refused -> Envelope.refused(
                id, command, command, result.code, result.message
            )
        }
        recordLast(id, command, envelope)
        SafeLogger.event(
            SafeLogger.Event.COMMAND_COMPLETED,
            outcome = envelope.optString("status")
        )
        return envelope
    }

    /**
     * L9: only safe fields ever reach the last-command surface.
     *
     * FIX-PASS-012 (LAUNCHER-014, Meta seam 1): the record carries
     * the invoke ID — the [id] this dispatch was claimed under,
     * which is the link layer's invoke ID forwarded by the overlay
     * (FIX-PASS-002) — verbatim. An empty ID (unclaimable, uncached)
     * records as null: no surrogate is ever minted for the card.
     * This runs ONLY on a real dispatch: the claim early-returns in
     * execute() (cache hit, in-progress, reuse, busy) deliberately
     * do not re-record, so a duplicate delivery can never regress
     * the card to an older command (run-sheet CARD-4).
     */
    private fun recordLast(id: String, command: String, envelope: JSONObject) {
        val result = envelope.optJSONObject("result")
        LastCommandStore.save(
            appContext,
            LastCommandStore.Record(
                command = command,
                invokeId = id.takeIf { it.isNotEmpty() },
                ts = envelope.optLong("ts"),
                envelopeStatus = envelope.optString("status"),
                outcome = result?.optString("outcome")?.takeIf { it.isNotEmpty() },
                reason = result?.optString("reason")?.takeIf { it.isNotEmpty() }
            )
        )
    }

    companion object {
        val CATALOG: Set<String> = setOf(
            "navigate", "open", "intent",
            "places_list", "places_set", "places_delete"
        )

        /** Named refusals the spec calls out explicitly (§0.1, §2). */
        val NAMED_REFUSALS: Set<String> = setOf(
            "system.run", "file.read", "file.write", "device.health"
        )
    }
}
