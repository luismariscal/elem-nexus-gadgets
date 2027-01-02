package com.elemnexus.gadget.launcher.executor

import android.content.Context
import com.elemnexus.gadget.launcher.launch.IntentSpecBuilder
import com.elemnexus.gadget.launcher.launch.LaunchHelper
import com.elemnexus.gadget.launcher.launch.LaunchOutcome
import com.elemnexus.gadget.launcher.launch.LaunchValidationException
import com.elemnexus.gadget.launcher.places.PlacesStore
import com.elemnexus.gadget.launcher.util.SettingsStore
import org.json.JSONArray
import org.json.JSONObject

/** Handler result before G5 envelope wrapping. */
sealed class HandlerResult {
    data class Ok(val result: JSONObject) : HandlerResult()
    data class Error(
        val code: String,
        val message: String,
        val retryable: Boolean? = null,
        val result: JSONObject? = null
    ) : HandlerResult()

    data class Refused(val code: String, val message: String) : HandlerResult()
}

/** A param was present with the wrong JSON type (FIX-PASS-001, A2-01). */
private class ParamTypeException(val key: String) : Exception()

/**
 * The six launcher command handlers (Spec Launcher §2). Validation is
 * strict: unknown or mistyped params are errors, never guesses.
 * Payload values (addresses, queries, URIs, extras) are never logged.
 *
 * FIX-PASS-001 step 6:
 * - A2-01: params are read with STRICT typing — a value of the wrong
 *   JSON type (including a JSON null) is a validation error, never
 *   coerced with optString-style stringification.
 * - A2-02: undeclared params are rejected per command (PARAM_KEYS,
 *   kept in parity with the Python catalog by tests_python).
 * - A1-03: unexpected failures inside the launch handlers keep the
 *   typed failed-launch result instead of collapsing to a bare
 *   INTERNAL error.
 *
 * FIX-PASS-002 (Meta N-01/A1-03): the exception flow is coherent.
 * IntentSpecBuilder failures arrive ONLY as LaunchValidationException
 * and are mapped by validationFailure() to a typed validation-failure
 * Error carrying the failed-launch result. This class's private
 * ParamTypeException is thrown ONLY by this file's own strict readers
 * (optStrictString/reqStrictString, used by the intent handler's
 * own-package pre-check and the places handlers) — the navigate/open
 * handlers never see it, and their former dead catches are removed.
 * FIX-PASS-003: the equally dead ParamTypeException catch around
 * IntentSpecBuilder.buildIntent in intent() is also removed — the
 * builder cannot throw a type private to this file.
 */
class Commands(private val context: Context) {

    fun navigate(invokeId: String?, params: JSONObject): HandlerResult {
        undeclared(params, "navigate")?.let { return it }
        val built = try {
            IntentSpecBuilder.buildNavigate(context, params)
        } catch (e: LaunchValidationException) {
            return validationFailure(e)
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        val outcome = try {
            LaunchHelper.launch(context, built, invokeId = invokeId)
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        return when (outcome) {
            is LaunchOutcome.Completed -> {
                val result = outcome.result
                result.put(
                    "destination_kind",
                    when {
                        params.has("place_label") -> "place_label"
                        params.has("query") -> "query"
                        else -> "uri"
                    }
                )
                if (params.has("place_label")) {
                    result.put("place_label", params.getString("place_label"))
                }
                HandlerResult.Ok(result)
            }
            is LaunchOutcome.Failed -> HandlerResult.Error(
                outcome.code, outcome.message,
                result = LaunchHelper.failedResultJson(outcome.reason, outcome.locked)
            )
            LaunchOutcome.RefusedOwnPackage ->
                HandlerResult.Error("INTERNAL", "unexpected own-package navigation target")
        }
    }

    fun open(invokeId: String?, params: JSONObject): HandlerResult {
        undeclared(params, "open")?.let { return it }
        val built = try {
            IntentSpecBuilder.buildOpen(context, params)
        } catch (e: LaunchValidationException) {
            return validationFailure(e)
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        val outcome = try {
            LaunchHelper.launch(context, built, invokeId = invokeId)
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        return when (outcome) {
            is LaunchOutcome.Completed -> {
                val result = outcome.result
                if (params.has("package")) {
                    result.put("resolved", "package")
                    result.put("package", params.getString("package"))
                } else {
                    result.put("resolved", "uri")
                }
                HandlerResult.Ok(result)
            }
            is LaunchOutcome.Failed -> HandlerResult.Error(
                outcome.code, outcome.message,
                result = LaunchHelper.failedResultJson(outcome.reason, outcome.locked)
            )
            LaunchOutcome.RefusedOwnPackage ->
                HandlerResult.Error("INTERNAL", "unexpected own-package open target")
        }
    }

    fun intent(invokeId: String?, params: JSONObject): HandlerResult {
        undeclared(params, "intent")?.let { return it }
        // G6: consent is the gate. Without Luis's affirmative,
        // revocable consent, ONLY this command is refused — always as a
        // refusal, never as an error-status launch failure.
        if (!SettingsStore.arbitraryIntentConsent(context)) {
            return HandlerResult.Refused(
                "CONSENT_REQUIRED", "arbitrary intents are not enabled on this device"
            )
        }
        // Explicit own-package checks happen BEFORE any launch or
        // fallback payload is created (§1 step 2), with strict typing.
        val own = context.packageName
        try {
            val pkg = optStrictString(params, "package")
            if (pkg != null && pkg == own) {
                return HandlerResult.Refused(
                    "OWN_PACKAGE_TARGET", "intent targets this app itself"
                )
            }
            if (params.has("component")) {
                val comp = params.get("component")
                if (comp !is JSONObject) throw ParamTypeException("component")
                val compPkg = optStrictString(comp, "package")
                if (compPkg != null && compPkg == own) {
                    return HandlerResult.Refused(
                        "OWN_PACKAGE_TARGET", "intent targets this app itself"
                    )
                }
            }
        } catch (e: ParamTypeException) {
            return invalidType(e)
        }
        val built = try {
            IntentSpecBuilder.buildIntent(context, params)
        } catch (e: LaunchValidationException) {
            return when (e.code) {
                "INVALID_EXTRAS" -> HandlerResult.Refused("INVALID_EXTRAS", e.message ?: "invalid extras")
                else -> HandlerResult.Refused("INVALID_INTENT", e.message ?: "invalid intent")
            }
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        // No ParamTypeException catch around buildIntent (FIX-PASS-003,
        // Meta §5 residue): the catch that stood here could never
        // fire. ParamTypeException is private to THIS file and the
        // builder (a different file) cannot throw it — it fails only
        // with LaunchValidationException. The reachable
        // ParamTypeException catch for this handler is the one around
        // the strict readers in the own-package pre-check above.
        val outcome = try {
            LaunchHelper.launch(context, built, refuseOwnPackage = true, invokeId = invokeId)
        } catch (e: Exception) {
            return internalLaunchFailure()
        }
        return when (outcome) {
            is LaunchOutcome.Completed -> HandlerResult.Ok(outcome.result)
            is LaunchOutcome.Failed -> HandlerResult.Error(
                outcome.code, outcome.message,
                result = LaunchHelper.failedResultJson(outcome.reason, outcome.locked)
            )
            LaunchOutcome.RefusedOwnPackage -> HandlerResult.Refused(
                "OWN_PACKAGE_TARGET", "intent resolves to this app itself"
            )
        }
    }

    fun placesList(params: JSONObject): HandlerResult {
        undeclared(params, "places_list")?.let { return it }
        val configured = JSONArray(PlacesStore.listConfiguredLabels(context))
        val unconfigured = JSONArray(PlacesStore.listUnconfiguredLabels(context))
        return HandlerResult.Ok(
            JSONObject()
                .put("labels", configured)
                .put("unconfigured_labels", unconfigured)
        )
    }

    fun placesSet(params: JSONObject): HandlerResult {
        undeclared(params, "places_set")?.let { return it }
        val label: String
        val address: String
        try {
            label = reqStrictString(params, "label")
            address = reqStrictString(params, "address")
        } catch (e: ParamTypeException) {
            return invalidType(e)
        }
        if (!LABEL_REGEX.matches(label)) {
            return HandlerResult.Error("INVALID_LABEL", "label must match ^[a-z0-9-]{1,32}$")
        }
        if (address.isEmpty() || address.length > 300) {
            return HandlerResult.Error("INVALID_PARAMS", "address must be 1..300 chars")
        }
        // Rate/size discipline (FIX-PASS-001 step 10): new labels are
        // capped; replacing an existing label is always allowed.
        if (PlacesStore.get(context, label) == null &&
            PlacesStore.dao(context).count() >= PlacesStore.MAX_PLACES
        ) {
            return HandlerResult.Error(
                "PLACES_LIMIT", "too many saved places (max ${PlacesStore.MAX_PLACES})"
            )
        }
        PlacesStore.set(context, label, address)
        // The address is the payload of this command; it is not echoed.
        return HandlerResult.Ok(JSONObject().put("label", label).put("configured", true))
    }

    fun placesDelete(params: JSONObject): HandlerResult {
        undeclared(params, "places_delete")?.let { return it }
        val label: String
        try {
            label = reqStrictString(params, "label")
        } catch (e: ParamTypeException) {
            return invalidType(e)
        }
        if (!LABEL_REGEX.matches(label)) {
            return HandlerResult.Error("INVALID_LABEL", "label must match ^[a-z0-9-]{1,32}$")
        }
        val existed = PlacesStore.delete(context, label)
        return HandlerResult.Ok(JSONObject().put("label", label).put("existed", existed))
    }

    // ---------------------------------------------------------------
    // Strict param access (A2-01) and contract surface (A2-02)
    // ---------------------------------------------------------------

    private fun undeclared(params: JSONObject, command: String): HandlerResult.Error? {
        val allowed = PARAM_KEYS.getValue(command)
        val keys = params.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            if (key !in allowed) {
                return HandlerResult.Error("INVALID_PARAMS", "undeclared param: $key")
            }
        }
        return null
    }

    private fun invalidType(e: ParamTypeException): HandlerResult.Error =
        HandlerResult.Error("INVALID_PARAMS", "param ${e.key} has the wrong type")

    /**
     * Builder validation failure (FIX-PASS-002, Meta N-01): the
     * builder's code and message are preserved, and the result keeps
     * the typed failed-launch shape (A1-03) instead of collapsing to
     * a bare INTERNAL error.
     */
    private fun validationFailure(e: LaunchValidationException): HandlerResult.Error =
        validationFailureResult(e.code, e.message, LaunchHelper.isLocked(context))

    private fun internalLaunchFailure(): HandlerResult.Error =
        HandlerResult.Error(
            "INTERNAL", "internal error",
            result = LaunchHelper.failedResultJson(
                "internal", LaunchHelper.isLocked(context)
            )
        )

    companion object {
        val LABEL_REGEX = Regex("^[a-z0-9-]{1,32}$")

        /**
         * The validation-failure mapping, kept Context-free so the
         * G5 error shape is unit-testable on the JVM (FIX-PASS-002).
         */
        internal fun validationFailureResult(
            code: String,
            message: String?,
            locked: Boolean
        ): HandlerResult.Error =
            HandlerResult.Error(
                code, message ?: "invalid params",
                result = LaunchHelper.failedResultJson("validation_failed", locked)
            )

        /**
         * Declared params per command (required + optional). Kept in
         * parity with elemlaunch/commands.py CATALOG by the catalog
         * parity test in tests_python/.
         */
        val PARAM_KEYS: Map<String, Set<String>> = mapOf(
            "navigate" to setOf("place_label", "query", "uri"),
            "open" to setOf("package", "uri"),
            "intent" to setOf(
                "action", "uri", "mime_type", "package",
                "component", "categories", "flags", "extras"
            ),
            "places_list" to setOf(),
            "places_set" to setOf("label", "address"),
            "places_delete" to setOf("label")
        )
    }
}

/** Strict string read: null when absent, throws when present-but-not-a-string. */
internal fun optStrictString(params: JSONObject, key: String): String? {
    if (!params.has(key)) return null
    val value = params.get(key)
    if (value !is String) throw ParamTypeException(key)
    return value
}

/** Strict string read for required params. */
internal fun reqStrictString(params: JSONObject, key: String): String =
    optStrictString(params, key) ?: throw ParamTypeException(key)
