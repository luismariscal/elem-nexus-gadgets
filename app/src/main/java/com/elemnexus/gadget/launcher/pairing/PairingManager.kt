package com.elemnexus.gadget.launcher.pairing

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import com.elemnexus.gadget.launcher.util.CeFiles
import com.elemnexus.gadget.launcher.util.SafeLogger
import com.elemnexus.gadget.launcher.util.SettingsStore
import java.io.File

/**
 * Pairing state ownership (Spec Launcher §1 pairing flow, L1, C2).
 *
 * The SDK token enters the device through exactly one method —
 * [submitSdkToken] — called only from the onboarding token field's
 * submit callback (enforced by the TokenSubmitCallers lint rule and by
 * the L1 acceptance grep). There is no file-import, content-provider,
 * broadcast, ADB, or synced-folder token path in this app.
 *
 * The token is staged at CE filesDir/pairing_pending/sdk_token (0600)
 * for the Python pairing flow, and is securely deleted on success,
 * failure, cancellation, timeout, or stale-staging recovery. The
 * minted pairing (identity.json / pairing.json) is owned by the
 * upstream SDK in its state dir.
 */
object PairingManager {

    private const val TOKEN_FILE = "sdk_token"

    fun tokenStagingFile(context: Context): File =
        File(CeFiles.pairingPendingDir(context), TOKEN_FILE)

    /**
     * THE token-submit method. Validates shape only loosely here (the
     * Python pairing flow validates against upstream's own token
     * pattern); writes the staging file atomically at mode 0600,
     * clears the input's clipboard residue on a best-effort basis, and
     * never logs or returns the token.
     */
    fun submitSdkToken(context: Context, token: String): Boolean {
        val trimmed = token.trim()
        if (trimmed.isEmpty() || trimmed.length > 512) return false
        CeFiles.atomicWriteText(tokenStagingFile(context), trimmed, 0b110000000)
        clearClipboardIfToken(context, trimmed)
        SafeLogger.event(SafeLogger.Event.PAIRING_STATE, outcome = "token_staged")
        return true
    }

    fun hasStagedToken(context: Context): Boolean = tokenStagingFile(context).exists()

    fun wipeStaging(context: Context) {
        CeFiles.secureDelete(tokenStagingFile(context))
        // Remove any partial staging companions as well.
        CeFiles.pairingPendingDir(context).listFiles()?.forEach { CeFiles.secureDelete(it) }
    }

    fun isPaired(context: Context): Boolean {
        // Contents-validated (FIX-PASS-001 step 9): a corrupt or empty
        // pairing.json does NOT count as paired.
        val file = File(CeFiles.musegadgetStateDir(context), "pairing.json")
        if (!file.exists()) return false
        return try {
            val record = org.json.JSONObject(file.readText())
            val token = record.optString("access_token")
            token.length >= 16 && record.optString("token_type") == "device"
        } catch (_: Exception) {
            false
        }
    }

    /** Unpair: deletes pairing.json and wipes token staging
     *  (FIX-PASS-001, B-03 — reset previously left staging behind). */
    fun resetPairing(context: Context) {
        File(CeFiles.musegadgetStateDir(context), "pairing.json").delete()
        wipeStaging(context)
        SettingsStore.setPairedHint(context, false)
        SafeLogger.event(SafeLogger.Event.PAIRING_STATE, outcome = "unpaired")
    }

    /**
     * Stale-staging recovery (§1 step 6): on startup, staging that
     * outlived the 15-minute pairing window — or that survives a
     * completed pairing — is wiped.
     */
    fun recoverStaging(context: Context) {
        val f = tokenStagingFile(context)
        if (!f.exists()) return
        val stale = System.currentTimeMillis() - f.lastModified() > 15 * 60 * 1000
        if (stale || isPaired(context)) {
            wipeStaging(context)
            SafeLogger.event(SafeLogger.Event.PAIRING_STATE, outcome = "staging_wiped")
        }
    }

    private fun clearClipboardIfToken(context: Context, token: String) {
        try {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            val clip = cm.primaryClip
            if (clip != null && clip.itemCount > 0) {
                val text = clip.getItemAt(0)?.text?.toString()
                if (text == token) {
                    cm.setPrimaryClip(ClipData.newPlainText("", ""))
                }
            }
        } catch (_: Exception) {
            // OEM clipboard history cannot be guaranteed erasable; the
            // onboarding UI warns Luis about this (Spec §1 step 3).
        }
    }
}
