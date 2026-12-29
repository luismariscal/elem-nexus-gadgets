package com.elemnexus.gadget.launcher.launch

import android.annotation.SuppressLint
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import com.elemnexus.gadget.launcher.places.PlacesStore
import org.json.JSONArray
import org.json.JSONObject

/** Validation failure with the spec's machine-readable error code. */
class LaunchValidationException(val code: String, message: String) : Exception(message)

/**
 * Builds the prospective launch intent for `navigate`, `open`, and
 * `intent` from validated command params (Spec Launcher §2). Used by
 * the command handlers AND by FallbackLaunchActivity, which rebuilds
 * the identical intent from the CE pending-launch record.
 *
 * Nothing built here is ever logged: destinations, URIs, and extras are
 * payloads (C1).
 */
object IntentSpecBuilder {

    const val MAPS_PACKAGE = "com.google.android.apps.maps"

    private val MAPS_HOSTS = setOf("www.google.com", "maps.google.com", "maps.app.goo.gl")
    private val OPEN_SCHEMES = setOf("http", "https", "tel", "mailto", "geo", "market")

    // ---------------------------------------------------------------
    // Strict param reads (FIX-PASS-001, A2-01): a present value of the
    // wrong JSON type is a validation error, never a coercion.
    // ---------------------------------------------------------------

    private fun reqString(
        params: JSONObject, key: String, code: String = "INVALID_PARAMS"
    ): String {
        if (!params.has(key)) throw LaunchValidationException(code, "missing param: $key")
        val value = params.get(key)
        if (value !is String) {
            throw LaunchValidationException(code, "param $key has the wrong type")
        }
        return value
    }

    private fun optString(
        params: JSONObject, key: String, code: String = "INVALID_PARAMS"
    ): String? {
        if (!params.has(key)) return null
        val value = params.get(key)
        if (value !is String) {
            throw LaunchValidationException(code, "param $key has the wrong type")
        }
        return value
    }

    // ---------------------------------------------------------------
    // navigate
    // ---------------------------------------------------------------

    fun buildNavigate(context: Context, params: JSONObject): BuiltLaunch {
        val hasLabel = params.has("place_label")
        val hasQuery = params.has("query")
        val hasUri = params.has("uri")
        if (listOf(hasLabel, hasQuery, hasUri).count { it } != 1) {
            throw LaunchValidationException(
                "INVALID_PARAMS", "exactly one of place_label, query, uri is required"
            )
        }
        if (mapsDefinitivelyMissing(context)) {
            throw LaunchValidationException("MAPS_MISSING", "Google Maps is unavailable")
        }
        val intent: Intent
        when {
            hasLabel -> {
                val label = reqString(params, "place_label")
                val row = PlacesStore.get(context, label)
                    ?: throw LaunchValidationException("UNKNOWN_PLACE", "unknown place label")
                if (!row.configured) {
                    throw LaunchValidationException(
                        "PLACE_UNCONFIGURED", "place label is not configured"
                    )
                }
                intent = navigationIntent(row.address!!)
            }
            hasQuery -> {
                val query = reqString(params, "query")
                if (query.length > 300) {
                    throw LaunchValidationException("INVALID_PARAMS", "query too long")
                }
                intent = navigationIntent(query)
            }
            else -> {
                val uri = reqString(params, "uri")
                if (uri.length > 2000) {
                    throw LaunchValidationException("INVALID_PARAMS", "uri too long")
                }
                if (!isAllowedNavigateUri(uri)) {
                    throw LaunchValidationException("INVALID_URI", "uri is not an allowed Maps form")
                }
                intent = Intent(Intent.ACTION_VIEW, Uri.parse(uri))
                    .setPackage(MAPS_PACKAGE)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
        }
        return BuiltLaunch(intent, "navigate", params)
    }

    private fun navigationIntent(destination: String): Intent =
        Intent(Intent.ACTION_VIEW, Uri.parse("google.navigation:q=" + Uri.encode(destination)))
            .setPackage(MAPS_PACKAGE)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    private fun isAllowedNavigateUri(uri: String): Boolean {
        if (uri.startsWith("google.navigation:")) return true
        val parsed = try {
            Uri.parse(uri)
        } catch (_: Exception) {
            return false
        }
        if (!"https".equals(parsed.scheme, ignoreCase = true)) return false
        val host = parsed.host?.lowercase() ?: return false
        if (host == "maps.app.goo.gl") return true
        if (host !in MAPS_HOSTS) return false
        val path = parsed.path ?: return false
        return path.startsWith("/maps/")
    }

    /**
     * Definitive Maps absence only (§0.2): the package is not installed
     * (or not visible under the declared <queries> entry), or it is
     * disabled. A merely null activity resolution is NOT this.
     */
    fun mapsDefinitivelyMissing(context: Context): Boolean {
        val pm = context.packageManager
        return try {
            val enabled = pm.getApplicationEnabledSetting(MAPS_PACKAGE)
            enabled == PackageManager.COMPONENT_ENABLED_STATE_DISABLED ||
                enabled == PackageManager.COMPONENT_ENABLED_STATE_DISABLED_USER
        } catch (_: IllegalArgumentException) {
            true // package not found
        } catch (_: Exception) {
            false
        }
    }

    // ---------------------------------------------------------------
    // open
    // ---------------------------------------------------------------

    fun buildOpen(context: Context, params: JSONObject): BuiltLaunch {
        val hasPackage = params.has("package")
        val hasUri = params.has("uri")
        if (hasPackage == hasUri) {
            throw LaunchValidationException(
                "INVALID_PARAMS", "exactly one of package, uri is required"
            )
        }
        val intent: Intent
        if (hasPackage) {
            val pkg = reqString(params, "package")
            if (pkg.length > 200) {
                throw LaunchValidationException("INVALID_PARAMS", "package too long")
            }
            // Package-existence check (§0.2): on Android 11+ a
            // name-not-found result means "not found or not visible"
            // (N11) and is reported as PACKAGE_NOT_FOUND.
            try {
                context.packageManager.getPackageInfo(pkg, 0)
            } catch (_: PackageManager.NameNotFoundException) {
                throw LaunchValidationException(
                    "PACKAGE_NOT_FOUND", "package not found or not visible"
                )
            }
            intent = context.packageManager.getLaunchIntentForPackage(pkg)
                ?: Intent(Intent.ACTION_MAIN)
                    .addCategory(Intent.CATEGORY_LAUNCHER)
                    .setPackage(pkg)
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        } else {
            val uri = reqString(params, "uri")
            if (uri.length > 2000) {
                throw LaunchValidationException("INVALID_PARAMS", "uri too long")
            }
            val scheme = try {
                Uri.parse(uri).scheme?.lowercase()
            } catch (_: Exception) {
                null
            }
            if (scheme == null || scheme !in OPEN_SCHEMES) {
                throw LaunchValidationException(
                    "SCHEME_NOT_ALLOWLISTED", "uri scheme is not allowlisted"
                )
            }
            intent = Intent(Intent.ACTION_VIEW, Uri.parse(uri))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        return BuiltLaunch(intent, "open", params)
    }

    // ---------------------------------------------------------------
    // intent — arbitrary raw activity intents (Q4, decided)
    // ---------------------------------------------------------------

    fun buildIntent(context: Context, params: JSONObject): BuiltLaunch {
        val hasAction = params.has("action")
        val hasComponent = params.has("component")
        if (!hasAction && !hasComponent) {
            throw LaunchValidationException(
                "INVALID_INTENT", "an action or an explicit component is required"
            )
        }
        val intent = Intent()
        if (hasComponent) {
            val compRaw = params.get("component")
            if (compRaw !is JSONObject) {
                throw LaunchValidationException("INVALID_INTENT", "component has the wrong type")
            }
            val comp = compRaw
            val pkg = reqString(comp, "package", "INVALID_INTENT")
            var cls = reqString(comp, "class", "INVALID_INTENT")
            if (pkg.isEmpty() || cls.isEmpty()) {
                throw LaunchValidationException("INVALID_INTENT", "component needs package and class")
            }
            if (cls.startsWith(".")) cls = pkg + cls
            intent.component = ComponentName(pkg, cls)
        }
        if (hasAction) {
            val action = reqString(params, "action", "INVALID_INTENT")
            if (action.length > 300) {
                throw LaunchValidationException("INVALID_INTENT", "action too long")
            }
            intent.action = action
        }
        val uri = optString(params, "uri", "INVALID_INTENT")
        if (uri != null && uri.length > 4000) {
            throw LaunchValidationException("INVALID_INTENT", "uri too long")
        }
        val mime = optString(params, "mime_type", "INVALID_INTENT")
        if (mime != null && mime.length > 128) {
            throw LaunchValidationException("INVALID_INTENT", "mime_type too long")
        }
        if (uri != null && mime != null) {
            intent.setDataAndType(Uri.parse(uri), mime)
        } else if (uri != null) {
            intent.data = Uri.parse(uri)
        } else if (mime != null) {
            intent.type = mime
        }
        if (params.has("package")) {
            val pkg = reqString(params, "package", "INVALID_INTENT")
            if (pkg.length > 200) {
                throw LaunchValidationException("INVALID_INTENT", "package too long")
            }
            intent.setPackage(pkg)
        }
        if (params.has("categories")) {
            val catsRaw = params.get("categories")
            if (catsRaw !is JSONArray) {
                throw LaunchValidationException("INVALID_INTENT", "categories has the wrong type")
            }
            val cats = catsRaw
            if (cats.length() > 16) {
                throw LaunchValidationException("INVALID_INTENT", "too many categories")
            }
            for (i in 0 until cats.length()) {
                val cat = cats.get(i)
                if (cat !is String) {
                    throw LaunchValidationException("INVALID_INTENT", "category has the wrong type")
                }
                intent.addCategory(cat)
            }
        }
        if (params.has("flags")) {
            applyFlags(intent, params.get("flags"))
        }
        if (params.has("extras")) {
            val extrasRaw = params.get("extras")
            if (extrasRaw !is JSONObject) {
                throw LaunchValidationException("INVALID_EXTRAS", "extras has the wrong type")
            }
            applyExtras(intent, extrasRaw)
        }
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return BuiltLaunch(intent, "intent", params)
    }

    private val FLAG_NAMES: Map<String, Int> = mapOf(
        "FLAG_ACTIVITY_NEW_TASK" to Intent.FLAG_ACTIVITY_NEW_TASK,
        "FLAG_ACTIVITY_CLEAR_TOP" to Intent.FLAG_ACTIVITY_CLEAR_TOP,
        "FLAG_ACTIVITY_SINGLE_TOP" to Intent.FLAG_ACTIVITY_SINGLE_TOP,
        "FLAG_ACTIVITY_NO_HISTORY" to Intent.FLAG_ACTIVITY_NO_HISTORY,
        "FLAG_ACTIVITY_CLEAR_TASK" to Intent.FLAG_ACTIVITY_CLEAR_TASK,
        "FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS" to Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS,
        "FLAG_ACTIVITY_BROUGHT_TO_FRONT" to Intent.FLAG_ACTIVITY_BROUGHT_TO_FRONT,
        "FLAG_ACTIVITY_REORDER_TO_FRONT" to Intent.FLAG_ACTIVITY_REORDER_TO_FRONT,
        "FLAG_ACTIVITY_TASK_ON_HOME" to Intent.FLAG_ACTIVITY_TASK_ON_HOME,
        "FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY" to Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY,
        "FLAG_ACTIVITY_RESET_TASK_IF_NEEDED" to Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED,
        "FLAG_ACTIVITY_NO_ANIMATION" to Intent.FLAG_ACTIVITY_NO_ANIMATION,
        "FLAG_ACTIVITY_MULTIPLE_TASK" to Intent.FLAG_ACTIVITY_MULTIPLE_TASK,
        "FLAG_ACTIVITY_FORWARD_RESULT" to Intent.FLAG_ACTIVITY_FORWARD_RESULT,
        "FLAG_ACTIVITY_PREVIOUS_IS_TOP" to Intent.FLAG_ACTIVITY_PREVIOUS_IS_TOP,
        "FLAG_ACTIVITY_NEW_DOCUMENT" to Intent.FLAG_ACTIVITY_NEW_DOCUMENT,
        "FLAG_ACTIVITY_LAUNCH_ADJACENT" to Intent.FLAG_ACTIVITY_LAUNCH_ADJACENT,
        "FLAG_GRANT_READ_URI_PERMISSION" to Intent.FLAG_GRANT_READ_URI_PERMISSION,
        "FLAG_GRANT_WRITE_URI_PERMISSION" to Intent.FLAG_GRANT_WRITE_URI_PERMISSION
    )

    /** Union of every allowlisted flag bit (step 7 mask). */
    private val ALLOWED_FLAG_MASK: Int =
        FLAG_NAMES.values.fold(0) { acc, bit -> acc or bit }

    // WrongConstant is suppressed ONLY here: lint cannot see that
    // `bits` is validated against ALLOWED_FLAG_MASK immediately before
    // assignment (every set bit is a genuine Intent flag constant from
    // FLAG_NAMES), and named flags resolve through that same map.
    @SuppressLint("WrongConstant")
    private fun applyFlags(intent: Intent, flags: Any) {
        when (flags) {
            is Number -> {
                // Numeric flags get NO raw assignment (FIX-PASS-001
                // step 7): the value must be integral and every set
                // bit must be in the same allowlist as named flags.
                val d = flags.toDouble()
                if (d != Math.floor(d) || d < 0 || d > Int.MAX_VALUE) {
                    throw LaunchValidationException("INVALID_INTENT", "flags out of range")
                }
                val bits = d.toInt()
                if (bits and ALLOWED_FLAG_MASK.inv() != 0) {
                    throw LaunchValidationException(
                        "INVALID_INTENT", "flag bits outside the allowlist"
                    )
                }
                intent.flags = bits
            }
            is JSONArray -> {
                for (i in 0 until flags.length()) {
                    val rawName = flags.get(i)
                    if (rawName !is String) {
                        throw LaunchValidationException(
                            "INVALID_INTENT", "flag name has the wrong type"
                        )
                    }
                    val name = rawName
                    val value = FLAG_NAMES[name]
                        ?: throw LaunchValidationException(
                            "INVALID_INTENT", "unknown flag name"
                        )
                    intent.addFlags(value)
                }
            }
            else -> throw LaunchValidationException("INVALID_INTENT", "flags must be int or name array")
        }
    }

    private fun applyExtras(intent: Intent, extras: JSONObject) {
        if (extras.length() > 64) {
            throw LaunchValidationException("INVALID_EXTRAS", "too many extras")
        }
        if (extras.toString().length > 64 * 1024) {
            throw LaunchValidationException("INVALID_EXTRAS", "extras too large")
        }
        val keys = extras.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            if (key.length > 128) {
                throw LaunchValidationException("INVALID_EXTRAS", "extra key too long")
            }
            putExtra(intent, null, key, extras.get(key), depth = 0)
        }
    }

    /**
     * Typed extras (Spec §2): scalars, homogeneous arrays, and nested
     * bundles to depth 2. Unsupported shapes are rejected, never guessed.
     * When [bundle] is null the value goes on the intent; otherwise into
     * the bundle.
     */
    private fun putExtra(intent: Intent, bundle: Bundle?, key: String, value: Any, depth: Int) {
        when (value) {
            is String -> if (bundle == null) intent.putExtra(key, value) else bundle.putString(key, value)
            is Boolean -> if (bundle == null) intent.putExtra(key, value) else bundle.putBoolean(key, value)
            is Number -> putNumber(intent, bundle, key, value)
            is JSONArray -> putArray(intent, bundle, key, value)
            is JSONObject -> {
                if (depth >= 2) {
                    throw LaunchValidationException("INVALID_EXTRAS", "extras nested too deep")
                }
                val child = Bundle()
                if (value.length() > 64) {
                    throw LaunchValidationException("INVALID_EXTRAS", "too many nested extras")
                }
                val keys = value.keys()
                while (keys.hasNext()) {
                    val k = keys.next()
                    if (k.length > 128) {
                        throw LaunchValidationException("INVALID_EXTRAS", "extra key too long")
                    }
                    putExtra(intent, child, k, value.get(k), depth + 1)
                }
                if (bundle == null) intent.putExtra(key, child) else bundle.putBundle(key, child)
            }
            else -> throw LaunchValidationException("INVALID_EXTRAS", "unsupported extra value")
        }
    }

    private fun putNumber(intent: Intent, bundle: Bundle?, key: String, value: Number) {
        val d = value.toDouble()
        if (d == Math.floor(d) && !d.isInfinite()) {
            val l = value.toLong()
            if (l in Int.MIN_VALUE..Int.MAX_VALUE) {
                if (bundle == null) intent.putExtra(key, l.toInt()) else bundle.putInt(key, l.toInt())
            } else {
                if (bundle == null) intent.putExtra(key, l) else bundle.putLong(key, l)
            }
        } else {
            if (bundle == null) intent.putExtra(key, d) else bundle.putDouble(key, d)
        }
    }

    private fun putArray(intent: Intent, bundle: Bundle?, key: String, array: JSONArray) {
        if (array.length() == 0) {
            if (bundle == null) intent.putExtra(key, emptyArray<String>()) else bundle.putStringArray(key, emptyArray())
            return
        }
        val first = array.get(0)
        when (first) {
            is String -> {
                val arr = Array(array.length()) { i ->
                    (array.get(i) as? String)
                        ?: throw LaunchValidationException("INVALID_EXTRAS", "mixed array")
                }
                if (bundle == null) intent.putExtra(key, arr) else bundle.putStringArray(key, arr)
            }
            is Boolean -> {
                val arr = BooleanArray(array.length()) { i ->
                    (array.get(i) as? Boolean)
                        ?: throw LaunchValidationException("INVALID_EXTRAS", "mixed array")
                }
                if (bundle == null) intent.putExtra(key, arr) else bundle.putBooleanArray(key, arr)
            }
            is Number -> {
                val allInt = (0 until array.length()).all { i ->
                    val n = array.get(i) as? Number
                    n != null && n.toDouble() == Math.floor(n.toDouble())
                }
                if (allInt) {
                    val arr = IntArray(array.length()) { i -> (array.get(i) as Number).toInt() }
                    if (bundle == null) intent.putExtra(key, arr) else bundle.putIntArray(key, arr)
                } else {
                    val arr = DoubleArray(array.length()) { i -> (array.get(i) as Number).toDouble() }
                    if (bundle == null) intent.putExtra(key, arr) else bundle.putDoubleArray(key, arr)
                }
            }
            else -> throw LaunchValidationException("INVALID_EXTRAS", "unsupported array element")
        }
    }

    fun build(context: Context, command: String, params: JSONObject): BuiltLaunch =
        when (command) {
            "navigate" -> buildNavigate(context, params)
            "open" -> buildOpen(context, params)
            "intent" -> buildIntent(context, params)
            else -> throw LaunchValidationException("INVALID_PARAMS", "not a launch command")
        }
}
