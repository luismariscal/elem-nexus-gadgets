package com.elemnexus.gadget.launcher.ui

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.widget.LinearLayout
import android.widget.TextView
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.pairing.OnboardingActivity
import com.elemnexus.gadget.launcher.pairing.PairingManager
import com.elemnexus.gadget.launcher.places.PlacesEditorActivity
import com.elemnexus.gadget.launcher.service.SessionService
import com.elemnexus.gadget.launcher.service.UnlockNoticePolicy
import com.elemnexus.gadget.launcher.util.LastCommandStore
import com.elemnexus.gadget.launcher.util.SettingsStore
import java.text.DateFormat
import java.util.Date

/**
 * Launcher home: pairing/session status and the L9 last-command
 * surface — command name, time, invoke ID, and result only, never
 * payload contents.
 */
class MainActivity : Activity() {

    private lateinit var statusText: TextView
    private lateinit var lastCommandText: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val scroll = Ui.root(this)
        val column = Ui.column(scroll)
        column.addView(Ui.title(this, "ELEM Launcher"))

        val statusCard = Ui.card(this)
        statusText = Ui.body(this, "")
        statusCard.addView(statusText)
        column.addView(statusCard)

        column.addView(Ui.heading(this, "Last command"))
        val lastCard = Ui.card(this)
        lastCommandText = Ui.body(this, "No commands yet")
        lastCard.addView(lastCommandText)
        column.addView(lastCard)

        val buttons = Ui.card(this)
        buttons.addView(Ui.button(this, "Set up / pairing") {
            startActivity(Intent(this, OnboardingActivity::class.java))
        })
        buttons.addView(Ui.button(this, "Places") {
            startActivity(Intent(this, PlacesEditorActivity::class.java))
        })
        buttons.addView(Ui.button(this, "Settings") {
            startActivity(Intent(this, SettingsActivity::class.java))
        })
        column.addView(buttons)

        if (!SettingsStore.onboardingComplete(this) && !PairingManager.isPaired(this)) {
            startActivity(Intent(this, OnboardingActivity::class.java))
        }
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    private fun refresh() {
        val paired = PairingManager.isPaired(this)
        if (paired) {
            SessionService.start(this)
        }
        val session = GadgetBridge.sessionState
        // F-01 (LAUNCHER-014), defensive arm: opening the app while
        // connected also clears BootReceiver's stale unlock notice
        // (the primary cancel is SessionService's, at the connected
        // transition itself).
        UnlockNoticePolicy.cancelIfStale(this, session)
        statusText.text = buildString {
            append(if (paired) "Paired with your Muse\n" else "Not paired yet\n")
            append("Session: ").append(session)
        }
        val last = LastCommandStore.load(this)
        lastCommandText.text = if (last == null) {
            "No commands yet"
        } else {
            val time = DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(last.ts))
            buildString {
                append(last.command).append(" · ").append(time).append(" · ")
                append(last.envelopeStatus)
                if (last.outcome != null) append(" · ").append(last.outcome)
                if (last.reason != null && last.reason != "none") {
                    append(" · ").append(last.reason)
                }
                // FIX-PASS-012 (Meta seam 1): the invoke ID, verbatim
                // — correlation evidence, never payload.
                if (last.invokeId != null) {
                    append("\ninvoke ID: ").append(last.invokeId)
                }
            }
        }
        val params = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        lastCommandText.layoutParams = params
    }
}
