package com.elemnexus.gadget.launcher.pairing

import android.app.Activity
import android.os.Bundle
import android.view.View
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.elemnexus.gadget.launcher.BuildConfig
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.bridge.PyCall
import com.elemnexus.gadget.launcher.places.PlaceEntity
import com.elemnexus.gadget.launcher.places.PlacesStore
import com.elemnexus.gadget.launcher.service.SessionService
import com.elemnexus.gadget.launcher.transport.BleTransport
import com.elemnexus.gadget.launcher.ui.Ui
import com.elemnexus.gadget.launcher.util.CeFiles
import com.elemnexus.gadget.launcher.util.SafeLogger
import com.elemnexus.gadget.launcher.util.SettingsStore
import java.util.concurrent.Executors

/**
 * First-run onboarding (Spec §1), in the spec's order:
 *   1. arbitrary-intent consent (unchecked until Luis enables it)
 *   2. the five-item grants checklist
 *   3. token pairing (paste-only SDK token, then sign-in mint — the
 *      certified pairing path; BLE pairing is experimental, disabled
 *      in the certified build, and not part of the certified claim)
 *   4. place review / seeding
 *
 * Pairing does not precede the checklist. The token field is a
 * password-style field; its submit callback is the ONLY caller of
 * PairingManager.submitSdkToken in the app (TokenSubmitCallers lint).
 */
class OnboardingActivity : Activity() {

    private val io = Executors.newSingleThreadExecutor()
    private lateinit var column: LinearLayout
    private lateinit var pairingStatus: TextView
    private lateinit var grantsColumn: LinearLayout

    // FIX-PASS-004: the pairing status line is owned by
    // PairingStatusState — an action's result text persists across
    // resumes until the next action or a real pairing-state change
    // (previously renderPairingStatus overwrote it in the same
    // instant it was set). currentAttemptId joins this UI's events
    // to the Python layer's ElemSignin events for one flow.
    private val statusState = PairingStatusState()
    private var currentAttemptId: String? = null
    private var displayedStatus: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Token/contact/code screens never appear in screenshots or
        // the recents preview (FIX-PASS-001 step 10, P2).
        window.setFlags(
            android.view.WindowManager.LayoutParams.FLAG_SECURE,
            android.view.WindowManager.LayoutParams.FLAG_SECURE
        )
        val scroll = Ui.root(this)
        column = Ui.column(scroll)
        column.addView(Ui.title(this, "Set up ELEM Launcher"))
        buildConsentSection()
        buildGrantsSection()
        buildPairingSection()
        buildPlacesSection()
        buildDoneSection()
        io.execute { PlacesStore.seedIfNeeded(this) }
    }

    override fun onResume() {
        super.onResume()
        renderGrants()
        renderPairingStatus("resume")
    }

    override fun onDestroy() {
        BleTransport.stop(this)
        io.execute { runCatching { PyCall.call("elemlaunch.ble_bridge", "stop") } }
        io.shutdown()
        super.onDestroy()
    }

    // ---------------------------------------------------------------
    // 1. Consent
    // ---------------------------------------------------------------

    private fun buildConsentSection() {
        column.addView(Ui.heading(this, "1 · Arbitrary intents"))
        column.addView(
            Ui.body(
                this,
                "With your OK, elem can open almost any screen or app on this phone using raw Android intents — the most powerful command this gadget has. It is off until you turn it on, and you can revoke it in Settings at any time. Leaving it off does not block pairing or the other commands."
            )
        )
        val check = CheckBox(this).apply {
            text = "Enable arbitrary activity intents"
            setTextColor(Ui.WHITE)
            isChecked = SettingsStore.arbitraryIntentConsent(this@OnboardingActivity)
            setOnCheckedChangeListener { _, checked ->
                SettingsStore.setArbitraryIntentConsent(this@OnboardingActivity, checked)
            }
        }
        column.addView(check)
    }

    // ---------------------------------------------------------------
    // 2. Grants checklist
    // ---------------------------------------------------------------

    private fun buildGrantsSection() {
        column.addView(Ui.heading(this, "2 · Permissions"))
        column.addView(
            Ui.body(this, "Five grants the gadget needs. Each row says what it is for.")
        )
        grantsColumn = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        column.addView(grantsColumn)
    }

    private fun renderGrants() {
        if (!::grantsColumn.isInitialized) return
        grantsColumn.removeAllViews()
        for (item in GrantsChecklist.build(this)) {
            val cardView = Ui.card(this)
            cardView.addView(Ui.heading(this, item.label))
            cardView.addView(Ui.body(this, item.justification))
            cardView.addView(
                Ui.body(this, if (item.granted) "Granted" else "Missing")
            )
            if (!item.granted) {
                cardView.addView(Ui.button(this, "Grant") {
                    GrantsChecklist.act(this, item, REQUEST_GRANT)
                })
            }
            grantsColumn.addView(cardView)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        renderGrants()
    }

    // ---------------------------------------------------------------
    // 3. Pairing
    // ---------------------------------------------------------------

    private fun buildPairingSection() {
        column.addView(Ui.heading(this, "3 · Pair with your Muse"))
        pairingStatus = Ui.body(this, "")
        column.addView(pairingStatus)

        val cardView = Ui.card(this)
        cardView.addView(
            Ui.body(
                this,
                "Step 1: create an SDK token at gadgets.muse.ai on another screen, then paste it here. The token is stored only on this phone and is never logged. Tip: your keyboard's clipboard history may keep a copy of what you paste — typing the token by hand avoids that."
            )
        )
        val tokenField = Ui.field(this, "SDK token", password = true)
        cardView.addView(tokenField)
        cardView.addView(Ui.button(this, "Save token on this device") {
            val token = tokenField.text.toString()
            // The one and only token-submit call site in the app. The
            // field is cleared in a finally path (B-M03): even a
            // throwing submit must not leave the token on screen.
            var saved = false
            try {
                saved = PairingManager.submitSdkToken(this, token)
            } finally {
                tokenField.text.clear()
            }
            if (saved) {
                applyActionStatus(
                    "Token saved on this device. Now sign in below.",
                    "token_saved", "default"
                )
            } else {
                applyActionStatus(
                    "That token looks empty or too long — try again.",
                    "token_rejected", "default"
                )
            }
        })
        column.addView(cardView)

        val signInCard = Ui.card(this)
        signInCard.addView(
            Ui.body(
                this,
                "Step 2: sign in with the email or phone on your Muse account. The code we send is used once, in this app, and is never stored."
            )
        )
        val contactField = Ui.field(this, "Email or phone")
        signInCard.addView(contactField)
        signInCard.addView(Ui.button(this, "Send sign-in code") {
            val attemptId = newAttemptId()
            currentAttemptId = attemptId
            val contact = contactField.text.toString().trim()
            SafeLogger.event(
                SafeLogger.Event.UI_SEND_TAP,
                outcome = if (contact.isEmpty()) "empty" else "entered",
                attemptId = attemptId
            )
            if (contact.isEmpty()) {
                // FIX-PASS-004: an empty field used to return silently
                // — no status, no log, no network — indistinguishable
                // from a server that never replied. It now says so.
                applyActionStatus(
                    "Enter your email or phone first, then tap Send.",
                    "empty_contact", "send"
                )
                return@button
            }
            SafeLogger.event(
                SafeLogger.Event.BRIDGE_SEND_ENTERED, attemptId = attemptId
            )
            runPython("Signing in…", "working", "send") {
                PyCall.callString(
                    "elemlaunch.hatch_login", "begin_sign_in",
                    stateDir(), contact, attemptId
                )
            }
        })
        val codeField = Ui.field(this, "Sign-in code")
        signInCard.addView(codeField)
        signInCard.addView(Ui.button(this, "Confirm code") {
            val code = codeField.text.toString().trim()
            SafeLogger.event(
                SafeLogger.Event.UI_CONFIRM_TAP,
                outcome = if (code.isEmpty()) "empty" else "entered",
                attemptId = currentAttemptId
            )
            if (code.isEmpty()) {
                applyActionStatus(
                    "Enter the sign-in code first, then tap Confirm.",
                    "empty_code", "confirm"
                )
                return@button
            }
            codeField.text.clear()
            runPython("Confirming…", "working", "confirm") {
                PyCall.callString(
                    "elemlaunch.hatch_login", "submit_code",
                    stateDir(), code, currentAttemptId ?: ""
                )
            }
        })
        val twoFactorField = Ui.field(this, "Two-factor code (if asked)")
        signInCard.addView(twoFactorField)
        signInCard.addView(Ui.button(this, "Send two-factor code") {
            runPython("Sending two-factor code…", "working", "send") {
                PyCall.callString(
                    "elemlaunch.hatch_login", "send_two_factor", stateDir(), 0
                )
            }
        })
        signInCard.addView(Ui.button(this, "Confirm two-factor code") {
            val code = twoFactorField.text.toString().trim()
            if (code.isEmpty()) {
                applyActionStatus(
                    "Enter the two-factor code first, then tap Confirm.",
                    "empty_code", "confirm"
                )
                return@button
            }
            twoFactorField.text.clear()
            runPython("Confirming…", "working", "confirm") {
                PyCall.callString(
                    "elemlaunch.hatch_login", "finish_two_factor",
                    stateDir(), code, currentAttemptId ?: ""
                )
            }
        })
        column.addView(signInCard)

        val bleCard = Ui.card(this)
        // FIX-PASS-002 (META-BRIDGE-014 §4): BLE pairing is cut from
        // the certifiable surface. In the certified build
        // (BuildConfig.BLE_PAIRING_ENABLED=false, a build-time
        // constant — not an in-app toggle) the card carries NO start
        // path at all: Bluetooth pairing is experimental, is not
        // part of the certified pairing claim, and the certified
        // path is the token + sign-in flow above.
        bleCard.addView(
            Ui.body(
                this,
                if (BuildConfig.BLE_PAIRING_ENABLED) {
                    "Alternative: pair from the Muse app (Settings → Devices → Add Device) over Bluetooth. Sign-in above is the reliable path on this phone."
                } else {
                    "Bluetooth pairing is experimental and is disabled in this build; it is not part of this app's certified pairing. Use the token and sign-in flow above."
                }
            )
        )
        if (BuildConfig.BLE_PAIRING_ENABLED) {
        bleCard.addView(Ui.button(this, "Start Bluetooth pairing") {
            io.execute {
                ensurePython()
                // Controller BEFORE radio (FIX-PASS-001 step 8): the
                // GATT server must not advertise until the Python
                // SetupController exists and reports ready; a failed
                // controller start is surfaced, never ignored.
                val started = runCatching {
                    PyCall.call("elemlaunch.ble_bridge", "start", stateDir(), GadgetBridge)
                }.getOrNull()
                val ready = started == true || started?.toString() == "true"
                if (!ready) {
                    runOnUiThread {
                        applyActionStatus(
                            "Bluetooth pairing could not start — the SDK token may be missing. Use sign-in above, or save the token first.",
                            "ble_unavailable", "default"
                        )
                    }
                    return@execute
                }
                val name = runCatching {
                    PyCall.callString("elemlaunch.pairing", "get_ble_name", stateDir())
                }.getOrDefault("ELEM Launcher")
                runOnUiThread { BleTransport.start(this, name) }
            }
        })
        bleCard.addView(Ui.button(this, "Stop Bluetooth pairing") {
            BleTransport.stop(this)
            io.execute { runCatching { PyCall.call("elemlaunch.ble_bridge", "stop") } }
        })
        }
        column.addView(bleCard)
    }

    /**
     * FIX-PASS-004 status ownership. [applyActionStatus] is how an
     * action reports its result: the text is recorded as the status
     * override (so resumes re-display IT, not the default) and shown
     * immediately. [renderPairingStatus] only reconciles the line
     * with the REAL pairing state — it shows the paired text (and
     * starts the session) when actually paired, and otherwise shows
     * whatever PairingStatusState resolves, which is the last
     * action's result until a real state change clears it.
     */
    private fun applyActionStatus(text: String, label: String, source: String) {
        statusState.onActionResult(text, label)
        showStatus(text, label, source)
    }

    private fun showStatus(text: String, label: String, source: String) {
        if (displayedStatus == text) return
        displayedStatus = text
        if (::pairingStatus.isInitialized) pairingStatus.text = text
        SafeLogger.event(
            SafeLogger.Event.UI_STATUS_SET,
            outcome = label, reason = source, attemptId = currentAttemptId
        )
    }

    private fun renderPairingStatus(source: String) {
        if (!::pairingStatus.isInitialized) return
        val paired = PairingManager.isPaired(this)
        val text = statusState.resolve(paired)
        if (paired) {
            SettingsStore.setPairedHint(this, true)
            SessionService.start(this)
        }
        val label = when {
            paired -> "paired"
            statusState.overrideLabel != null -> statusState.overrideLabel
            else -> "not_paired"
        }
        showStatus(text, label ?: "not_paired", source)
    }

    private fun newAttemptId(): String =
        java.util.UUID.randomUUID().toString().substring(0, 8)

    // ---------------------------------------------------------------
    // 4. Places review
    // ---------------------------------------------------------------

    private fun buildPlacesSection() {
        column.addView(Ui.heading(this, "4 · Your places"))
        column.addView(
            Ui.body(
                this,
                "These labels ship empty. Type the address for each one, or Skip to leave it unset until you configure it later. Addresses stay on this phone."
            )
        )
        val placesColumn = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        column.addView(placesColumn)
        io.execute {
            PlacesStore.seedIfNeeded(this)
            val rows = PlacesStore.dao(this).getAll()
            runOnUiThread {
                for (row in rows) placesColumn.addView(placeRow(row))
            }
        }
    }

    private fun placeRow(row: PlaceEntity): View {
        val cardView = Ui.card(this)
        cardView.addView(Ui.heading(this, row.label))
        val field = Ui.field(this, "address or search text")
        field.setText(row.address ?: "")
        cardView.addView(field)
        val actions = Ui.row(this)
        actions.addView(Ui.button(this, "Save") {
            val address = field.text.toString().trim()
            if (address.isEmpty() || address.length > 300) return@button
            io.execute { PlacesStore.set(this, row.label, address) }
        })
        actions.addView(Ui.button(this, "Skip") {
            field.text.clear()
            io.execute { PlacesStore.unconfigure(this, row.label) }
        })
        cardView.addView(actions)
        return cardView
    }

    // ---------------------------------------------------------------
    // Done
    // ---------------------------------------------------------------

    private fun buildDoneSection() {
        column.addView(Ui.heading(this, "Finish"))
        column.addView(Ui.button(this, "Done") {
            SettingsStore.setOnboardingComplete(this, true)
            SafeLogger.event(SafeLogger.Event.ONBOARDING, outcome = "complete")
            if (PairingManager.isPaired(this)) SessionService.start(this)
            finish()
        })
    }

    // ---------------------------------------------------------------
    // Python plumbing
    // ---------------------------------------------------------------

    private fun stateDir(): String = CeFiles.musegadgetStateDir(this).absolutePath

    private fun ensurePython() {
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        PyCall.call("elemlaunch.env", "setup", stateDir())
    }

    private fun runPython(
        workingText: String,
        workingLabel: String,
        source: String,
        block: () -> String
    ) {
        applyActionStatus(workingText, workingLabel, source)
        io.execute {
            val result = runCatching {
                ensurePython()
                block()
            }.getOrElse { "error:network" }
            runOnUiThread {
                val (text, label) = describePairingResult(result)
                // The result is recorded as the status override FIRST;
                // the render that follows reconciles with the real
                // pairing state and can no longer erase it
                // (FIX-PASS-004 — this ordering was the proven bug).
                applyActionStatus(text, label, source)
                renderPairingStatus(source)
            }
        }
    }

    /** Result text + its UI_STATUS_SET label. The error label carries
     *  the flow's own error kind (an internal constant, never a
     *  server message), so the kind is visible in the log even though
     *  the user-facing text stays generic. */
    private fun describePairingResult(result: String): Pair<String, String> = when {
        result == "otp_sent" -> "Code sent. Enter it below." to "code_sent"
        result == "two_factor_required" -> Pair(
            "Your account asked for a second factor — use the two-factor fields below.",
            "two_factor_required"
        )
        result == "paired" ->
            PairingStatusState.PAIRED_TEXT to "paired"
        result.startsWith("error") -> {
            val kind = result.removePrefix("error:").removePrefix("error")
            val label = if (kind.matches(Regex("[a-z_]{1,32}"))) {
                "error_$kind"
            } else {
                "error"
            }
            "That did not work — check the entry and try again." to label
        }
        else -> result to "result"
    }

    companion object {
        private const val REQUEST_GRANT = 7001
    }
}
