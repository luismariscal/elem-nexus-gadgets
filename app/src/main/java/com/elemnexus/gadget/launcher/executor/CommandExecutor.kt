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
 * - FIX-PASS-013 (LAUNCHER-015, META-BRIDGE-022 F1): the bridge
 *   request now carries the two identifiers SEPARATELY — `id` is the
 *   request/correlation ID (the claim key and envelope ID; the
 *   invoke ID when correlated, else the overlay's per-call UUID) and
 *   `invoke_id` is the link layer's invoke ID alone, or null. Only
 *   `invoke_id` reaches the last-command record and the fallback
 *   notification; the request ID is never recorded as an invoke ID.
 *   When correlated the two are equal, so §0.1 claim dedup is
 *   unchanged. Python-side terminal outcomes (non-catalog refusals,
 *   INVALID_PARAMS rejections) never cross the bridge; the overlay
 *   reports them through [recordExternal] so they update the card
 *   too (INT-4).
 */
class CommandExecutor(context: Context) {

    private val appContext = context.applicationContext
    private val commands = Commands(appContext)
    private val idCache = CommandIdCache(appContext)

    val catalog: Set<String> = CATALOG

    /**
     * @param id the request/correlation ID — the §0.1 claim key and
     * the ID echoed in every envelope. Never recorded as an invoke ID.
     * @param invokeId the link layer's invoke ID alone, or null when
     * the dispatch was uncorrelated (FIX-PASS-013). The only ID that
     * reaches the last-command record and the fallback notification.
     */
    fun execute(id: String, invokeId: String?, command: String, params: JSONObject): JSONObject {
        SafeLogger.commandReceived(command)

        if (id.isEmpty()) {
            return dispatch(id, invokeId, command, params)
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
        val envelope = dispatch(id, invokeId, command, params)
        idCache.complete(id, envelope)
        return envelope
    }

    private fun dispatch(
        id: String,
        invokeId: String?,
        command: String,
        params: JSONObject
    ): JSONObject {
        if (command !in CATALOG) {
            SafeLogger.commandRefused(command)
            val env = Envelope.notInCatalog(id, command)
            recordLast(invokeId, command, env)
            return env
        }

        val result = try {
            when (command) {
                "navigate" -> commands.navigate(invokeId, params)
                "open" -> commands.open(invokeId, params)
                "intent" -> commands.intent(invokeId, params)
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
        recordLast(invokeId, command, envelope)
        SafeLogger.event(
            SafeLogger.Event.COMMAND_COMPLETED,
            outcome = envelope.optString("status")
        )
        return envelope
    }

    /**
     * L9: only safe fields ever reach the last-command surface.
     *
     * FIX-PASS-013 (LAUNCHER-015, META-BRIDGE-022 F1): the record
     * carries [invokeId] — the link layer's invoke ID alone, threaded
     * separately from the request/correlation ID. An uncorrelated
     * dispatch records null: the request ID (a per-call UUID minted
     * by the overlay) is NEVER written here, so no surrogate can be
     * labeled an invoke ID on the card. (FIX-PASS-012 threaded the
     * single conflated bridge ID; that was the F1 defect.)
     *
     * The recorded outcome is the result's outcome when the envelope
     * carries one; otherwise — refusals and result-less errors —
     * the envelope's error code, which is the refusal category
     * (NOT_IN_CATALOG, CONSENT_REQUIRED, INVALID_PARAMS, …), so a
     * refusal updates the card with its category (INT-4). Before
     * this pass refusal envelopes recorded a null outcome.
     *
     * This runs ONLY on a real dispatch: the claim early-returns in
     * execute() (cache hit, in-progress, reuse, busy) deliberately
     * do not re-record, so a duplicate delivery can never regress
     * the card to an older command (run-sheet CARD-4).
     */
    private fun recordLast(invokeId: String?, command: String, envelope: JSONObject) {
        LastCommandStore.save(
            appContext,
            LastCommandStore.Record(
                command = command,
                invokeId = invokeId,
                ts = envelope.optLong("ts"),
                envelopeStatus = envelope.optString("status"),
                outcome = outcomeOf(envelope),
                reason = envelope.optJSONObject("result")
                    ?.optString("reason")?.takeIf { it.isNotEmpty() }
            )
        )
    }

    /**
     * FIX-PASS-013: record a terminal outcome that was decided in
     * the Python overlay and never dispatched here (non-catalog
     * refusals, INVALID_PARAMS rejections), reported through
     * GadgetBridge.recordOutcome. Same record shape and the same
     * invoke-ID discipline as [recordLast]: [invokeId] is the link
     * ID alone or null — the overlay's request UUID never crosses
     * this hook. [outcome] is the refusal category (the envelope's
     * error code).
     */
    fun recordExternal(
        command: String,
        invokeId: String?,
        ts: Long,
        envelopeStatus: String,
        outcome: String?
    ) {
        LastCommandStore.save(
            appContext,
            LastCommandStore.Record(
                command = command,
                invokeId = invokeId,
                ts = ts,
                envelopeStatus = envelopeStatus,
                outcome = outcome,
                reason = null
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

        /**
         * The outcome a dispatch records on the last-command card
         * (FIX-PASS-013): the result's outcome when the envelope
         * carries one, else the envelope's error code — the refusal
         * category for refusals and result-less errors. Pure and
         * Context-free so the mapping is JVM-testable.
         */
        internal fun outcomeOf(envelope: JSONObject): String? =
            envelope.optJSONObject("result")
                ?.optString("outcome")?.takeIf { it.isNotEmpty() }
                ?: envelope.optJSONObject("error")
                    ?.optString("code")?.takeIf { it.isNotEmpty() }
    }
}
