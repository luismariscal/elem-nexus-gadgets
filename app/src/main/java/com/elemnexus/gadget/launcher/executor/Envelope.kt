package com.elemnexus.gadget.launcher.executor

import org.json.JSONObject

/**
 * The G5 command result envelope (Spec §0 G5):
 * `{id, command, status:"ok"|"error"|"refused", result?, error?, refused?, ts}`.
 *
 * `id` is the inbound command ID, `command` the received command name,
 * `ts` the envelope completion time in epoch milliseconds. The
 * envelope's `status` is the only field named `status`; nested command
 * states use `outcome`. Non-catalog refusals carry
 * `refused:"<name>"` and `error.code:"NOT_IN_CATALOG"`.
 */
object Envelope {

    fun ok(id: String, command: String, result: JSONObject?): JSONObject {
        val env = base(id, command, "ok")
        if (result != null) env.put("result", result)
        return env
    }

    fun error(
        id: String,
        command: String,
        code: String,
        message: String,
        retryable: Boolean? = null,
        result: JSONObject? = null
    ): JSONObject {
        val env = base(id, command, "error")
        if (result != null) env.put("result", result)
        env.put("error", errorObject(code, message, retryable))
        return env
    }

    fun refused(
        id: String,
        command: String,
        refusedName: String,
        code: String,
        message: String
    ): JSONObject {
        val env = base(id, command, "refused")
        env.put("refused", refusedName)
        env.put("error", errorObject(code, message, false))
        return env
    }

    fun notInCatalog(id: String, command: String): JSONObject =
        refused(id, command, command, "NOT_IN_CATALOG", "command not in catalog")

    private fun base(id: String, command: String, status: String): JSONObject =
        JSONObject()
            .put("id", id)
            .put("command", command)
            .put("status", status)
            .put("ts", System.currentTimeMillis())

    private fun errorObject(code: String, message: String, retryable: Boolean?): JSONObject {
        val err = JSONObject()
            .put("code", code)
            .put("message", message)
        if (retryable != null) err.put("retryable", retryable)
        return err
    }
}
