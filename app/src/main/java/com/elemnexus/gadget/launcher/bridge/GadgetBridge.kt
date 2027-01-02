package com.elemnexus.gadget.launcher.bridge

import android.content.Context
import com.chaquo.python.Python
import com.elemnexus.gadget.launcher.executor.CommandExecutor
import com.elemnexus.gadget.launcher.executor.Envelope
import org.json.JSONObject

/**
 * The single Kotlin object the Python overlay talks to (Chaquopy).
 *
 * - [executeCommand] is the command path: JSON in, G5 envelope JSON
 *   out. All dispatch/refusal logic lives in [CommandExecutor].
 * - [recordOutcome] is the record-only path (FIX-PASS-013): the
 *   Python overlay reports terminal outcomes it decided itself
 *   (non-catalog refusals, INVALID_PARAMS rejections) so they reach
 *   the last-command card without being dispatched.
 * - [notifySessionState] receives coarse session states from the
 *   overlay (no payloads, ever).
 * - [bleNotify] carries BLE TX packets from the Python pairing bridge
 *   to the Android GATT server.
 *
 * There is deliberately NO token-related method here: the SDK token is
 * submitted only from the onboarding UI through PairingManager
 * (Spec L1, guarded by the TokenSubmitCallers lint rule).
 */
object GadgetBridge {

    @Volatile
    private var appContext: Context? = null

    @Volatile
    private var executor: CommandExecutor? = null

    @Volatile
    var sessionStateListener: ((String) -> Unit)? = null

    @Volatile
    var bleTxListener: ((ByteArray) -> Unit)? = null

    @Volatile
    var sessionState: String = "offline"
        private set

    fun init(context: Context) {
        appContext = context.applicationContext
        if (executor == null) {
            executor = CommandExecutor(context.applicationContext)
        }
    }

    /** Called from Python: {"id","invoke_id"?,"command","params"} ->
     *  G5 envelope JSON. Every reply — including bridge-level
     *  failures — is a COMPLETE G5 envelope (FIX-PASS-001, A1-02).
     *
     *  FIX-PASS-013 (META-BRIDGE-022 F1): "id" is the request /
     *  correlation ID (claim key, envelope ID); "invoke_id" is the
     *  link layer's invoke ID alone (JSON null or absent when the
     *  dispatch was uncorrelated) and is the only ID the executor
     *  may record as an invoke ID. The two are parsed separately —
     *  the request ID is never substituted for a missing invoke ID. */
    fun executeCommand(requestJson: String): String {
        val exec = executor ?: return Envelope.error(
            "", "", "INTERNAL", "bridge not initialized"
        ).toString()
        return try {
            val request = JSONObject(requestJson)
            val id = if (request.get("id") is String) request.getString("id") else ""
            val invokeId = parseInvokeId(request)
            val command =
                if (request.get("command") is String) request.getString("command") else ""
            val params = request.optJSONObject("params") ?: JSONObject()
            exec.execute(id, invokeId, command, params).toString()
        } catch (e: Exception) {
            Envelope.error("", "", "INTERNAL", "bad bridge request").toString()
        }
    }

    /**
     * The invoke ID of a bridge request, or null (FIX-PASS-013):
     * the request's "invoke_id" field ONLY, and only when it is a
     * non-empty string. The request "id" (a per-call UUID when
     * uncorrelated) is never read here. Pure — JVM-testable.
     */
    internal fun parseInvokeId(request: JSONObject): String? =
        // Total: opt() never throws (absent -> null); the type check
        // rejects mistyped values and JSONObject.NULL alike. (get()
        // threw JSONException on the absent case — CI run
        // 53344092138, InvokeIdThreadingTest line 43.)
        (request.opt("invoke_id") as? String)?.takeIf { it.isNotEmpty() }

    /** Called from Python (FIX-PASS-013): record a terminal outcome
     *  the overlay decided without dispatching — a non-catalog
     *  refusal or an INVALID_PARAMS rejection — on the last-command
     *  card. Input: {"command","invoke_id"?,"status","ts","outcome"?}
     *  where "invoke_id" is the link ID alone (null when
     *  uncorrelated) and "outcome" is the refusal category (the
     *  envelope's error code). Best-effort: malformed input is
     *  dropped, never thrown — recording must not break the refusal
     *  path that produced the outcome. */
    fun recordOutcome(outcomeJson: String) {
        val exec = executor ?: return
        try {
            val record = JSONObject(outcomeJson)
            val command =
                if (record.get("command") is String) record.getString("command") else ""
            if (command.isEmpty()) return
            exec.recordExternal(
                command = command,
                invokeId = parseInvokeId(record),
                ts = record.optLong("ts"),
                envelopeStatus = record.optString("status"),
                outcome = record.optString("outcome").takeIf { it.isNotEmpty() }
            )
        } catch (_: Exception) {
            // Drop: see doc comment.
        }
    }

    /** Coarse states only: connected | reconnecting | offline | locked_credentials. */
    fun notifySessionState(state: String) {
        val safe = when (state) {
            "connected", "reconnecting", "offline", "locked_credentials" -> state
            else -> "offline"
        }
        sessionState = safe
        sessionStateListener?.invoke(safe)
    }

    /** Python BLE bridge -> Android GATT TX characteristic. */
    fun bleNotify(packetBase64: String) {
        try {
            val bytes = android.util.Base64.decode(packetBase64, android.util.Base64.NO_WRAP)
            bleTxListener?.invoke(bytes)
        } catch (_: Exception) {
            // Malformed packet from our own overlay: drop, never log contents.
        }
    }

    fun bleMtu(): Int = com.elemnexus.gadget.launcher.transport.BleTransport.currentMtu()
}

/** Minimal Chaquopy call helper for UI -> Python calls. Call off the main thread. */
object PyCall {
    fun call(module: String, function: String, vararg args: Any?): Any? {
        val py = Python.getInstance()
        return py.getModule(module).callAttr(function, *args)
    }

    fun callString(module: String, function: String, vararg args: Any?): String {
        return call(module, function, *args)?.toString() ?: ""
    }
}
