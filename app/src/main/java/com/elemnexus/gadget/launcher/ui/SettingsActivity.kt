package com.elemnexus.gadget.launcher.ui

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.places.PlacesEditorActivity
import com.elemnexus.gadget.launcher.service.SessionService
import com.elemnexus.gadget.launcher.bridge.PyCall
import com.elemnexus.gadget.launcher.util.CrashReporter
import com.elemnexus.gadget.launcher.util.ResetOutcomeStore
import com.elemnexus.gadget.launcher.util.SettingsStore

/**
 * Settings: the revocable arbitrary-intent consent (G6), the Places
 * editor entry, pairing reset, and the ONLY full-shutdown path in the
 * app (§0.5/N13 — no other UI, command, or code path requests one).
 */
class SettingsActivity : Activity() {

    private lateinit var resetStatus: TextView
    private lateinit var resetButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val scroll = Ui.root(this)
        val column = Ui.column(scroll)
        column.addView(Ui.title(this, "Settings"))

        column.addView(Ui.heading(this, "Arbitrary activity intents"))
        column.addView(
            Ui.body(
                this,
                "When on, elem can ask this gadget to open almost any screen or app on this phone with a raw Android intent. Broadcasts and service starts are not possible. You can turn this off at any time; the other commands keep working."
            )
        )
        val consent = Switch(this).apply {
            text = "Allow arbitrary intents"
            setTextColor(Ui.WHITE)
            isChecked = SettingsStore.arbitraryIntentConsent(this@SettingsActivity)
            setOnCheckedChangeListener { _, checked ->
                SettingsStore.setArbitraryIntentConsent(this@SettingsActivity, checked)
            }
        }
        column.addView(consent)

        column.addView(Ui.heading(this, "Places"))
        column.addView(Ui.button(this, "Open the Places editor") {
            startActivity(Intent(this, PlacesEditorActivity::class.java))
        })

        column.addView(Ui.heading(this, "Pairing"))
        // FIX-PASS-003 (META-BRIDGE-015 item 1): the reset outcome is
        // USER-VISIBLE. FIX-PASS-002 made the reset fail closed but
        // called finish() immediately, so a deferred reset looked
        // exactly like a completed one (the deferral was log-only).
        // Now the activity stays open, the button disables while the
        // reset runs, and a status line + Toast report the outcome:
        // reset done, or reset DEFERRED with pairing unchanged.
        //
        // FIX-PASS-012 (E4 pattern audit, E4-N01): the outcome is a
        // PERSISTED record (ResetOutcomeStore), written before any
        // display; this screen re-renders from the record in
        // renderResetOutcome(). Before this pass the outcome lived
        // only in the status view + Toast, so a rotation mid-reset
        // destroyed the only copy and the worker's report posted to
        // the dead activity was dropped — the outcome was lost.
        resetStatus = Ui.body(this, "")
        resetButton = Ui.button(this, "Reset pairing") {
            // Quiesced reset (FIX-PASS-001 step 9, FIX-PASS-002
            // Meta N-02): the session is stopped AND the Python
            // service thread is joined before the pairing is
            // deleted, so reset cannot race a live service into
            // recreating state. The join blocks, so the reset runs
            // off the UI thread. The stop_and_wait result is
            // CHECKED: when the service does not quiesce in time
            // (or the call itself fails), the reset is DEFERRED —
            // pairing state is left untouched and the deferral is
            // logged, never swallowed-and-proceeded. (Fail-closed
            // logic unchanged in FIX-PASS-003; only its visibility.)
            //
            // FIX-PASS-012: in_progress is persisted BEFORE the
            // worker starts, and the terminal outcome is persisted
            // BEFORE the UI is told — display always re-renders
            // from the record, so rotation or process death at any
            // point loses nothing.
            ResetOutcomeStore.save(this, ResetOutcomeStore.STATE_IN_PROGRESS)
            renderResetOutcome()
            Thread({
                SessionService.stop(this)
                var quiesced = true
                if (com.chaquo.python.Python.isStarted()) {
                    val result = runCatching {
                        PyCall.call("elemlaunch.service", "stop_and_wait", 10.0)
                    }
                    quiesced = result.getOrNull()
                        ?.let { (it as? com.chaquo.python.PyObject)?.toBoolean() }
                        ?: false
                }
                if (quiesced) {
                    PairingManager.resetPairing(this)
                } else {
                    com.elemnexus.gadget.launcher.util.SafeLogger.event(
                        com.elemnexus.gadget.launcher.util.SafeLogger.Event.PAIRING_STATE,
                        outcome = "reset_deferred_not_quiesced"
                    )
                }
                val done = quiesced
                ResetOutcomeStore.save(
                    this,
                    if (done) {
                        ResetOutcomeStore.STATE_DONE
                    } else {
                        ResetOutcomeStore.STATE_DEFERRED
                    }
                )
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        renderResetOutcome()
                        Toast.makeText(
                            this,
                            if (done) {
                                "Pairing reset"
                            } else {
                                "Pairing was not reset — try again"
                            },
                            Toast.LENGTH_LONG
                        ).show()
                    }
                }
            }, "elem-reset").start()
            // No finish() here (FIX-PASS-003): the activity remains
            // open until the worker reports the outcome above.
        }
        column.addView(resetButton)
        column.addView(resetStatus)
        renderResetOutcome()

        column.addView(Ui.heading(this, "Shut down"))
        column.addView(
            Ui.body(
                this,
                "Fully shuts the gadget app down in an orderly way. The session restarts on the next unlock after a reboot, or when you open the app again."
            )
        )
        column.addView(Ui.button(this, "Shut down") {
            // The sole orderly-shutdown requester in the app (§0.5).
            CrashReporter.requestOrderlyShutdown(this)
            SessionService.stop(this)
            finishAffinity()
        })
    }

    /**
     * Re-render the reset status line + button state FROM the
     * persisted outcome record (FIX-PASS-012). Called on create
     * (covers rotation and process-death recreation), on tap, and
     * when the worker lands — the view never holds the only copy
     * of the outcome.
     */
    private fun renderResetOutcome() {
        val display = ResetOutcomeStore.resolve(
            ResetOutcomeStore.load(this),
            System.currentTimeMillis(),
            PairingManager.isPaired(this)
        )
        when (display) {
            ResetOutcomeStore.Display.NONE -> {
                resetStatus.text = ""
                resetButton.isEnabled = true
            }
            ResetOutcomeStore.Display.IN_PROGRESS -> {
                resetStatus.text = "Resetting pairing…"
                resetButton.isEnabled = false
            }
            ResetOutcomeStore.Display.DONE -> {
                resetStatus.text =
                    "Pairing reset. Pair again from the onboarding screen."
                resetButton.isEnabled = true
            }
            ResetOutcomeStore.Display.DEFERRED -> {
                resetStatus.text =
                    "Pairing was NOT reset: the gadget session did not stop " +
                    "in time. Pairing is unchanged — try again."
                resetButton.isEnabled = true
            }
            ResetOutcomeStore.Display.INTERRUPTED -> {
                resetStatus.text =
                    "The last reset attempt did not report an outcome. " +
                    "Pairing is unchanged — you can try again."
                resetButton.isEnabled = true
            }
        }
    }
}
