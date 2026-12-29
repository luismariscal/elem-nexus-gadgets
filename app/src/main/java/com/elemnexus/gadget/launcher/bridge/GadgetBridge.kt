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

    /** Called from Python: {"id","command","params"} -> G5 envelope JSON.
     *  Every reply — including bridge-level failures — is a COMPLETE
     *  G5 envelope (FIX-PASS-001, A1-02). */
    fun executeCommand(requestJson: String): String {
        val exec = executor ?: return Envelope.error(
            "", "", "INTERNAL", "bridge not initialized"
        ).toString()
        return try {
            val request = JSONObject(requestJson)
            val id = if (request.get("id") is String) request.getString("id") else ""
            val command =
                if (request.get("command") is String) request.getString("command") else ""
            val params = request.optJSONObject("params") ?: JSONObject()
            exec.execute(id, command, params).toString()
        } catch (e: Exception) {
            Envelope.error("", "", "INTERNAL", "bad bridge request").toString()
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
