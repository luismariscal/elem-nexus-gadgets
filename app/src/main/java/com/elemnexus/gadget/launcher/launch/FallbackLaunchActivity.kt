package com.elemnexus.gadget.launcher.launch

import android.app.Activity
import android.app.KeyguardManager
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import com.elemnexus.gadget.launcher.util.SettingsStore

/**
 * Lock-screen fallback target (Spec §1). Retrieves the CE pending
 * launch and starts it ONLY on an explicit tap (FIX-PASS-001 step 7):
 * the full-screen intent may bring this screen forward, but nothing
 * executes until Luis taps "Open". At execution time the launch is
 * re-validated against CURRENT state — arbitrary-intent consent and
 * the own-package exclusion are re-checked, because either may have
 * changed since the pending launch was stored.
 *
 * On a secure lock screen it shows "Unlock to continue" and RESUMES
 * to the confirm screen when the activity comes back after unlock —
 * it never strands the user and never auto-executes. The payload is
 * never displayed, and the already-returned command result is never
 * rewritten by what happens here.
 *
 * FIX-PASS-002 (Meta N-08): the confirm screen names the payload-free
 * command CLASS (Maps / an app / an arbitrary intent), and the lock
 * state is rechecked at tap time, not only at render time.
 */
class FallbackLaunchActivity : Activity() {

    companion object {
        const val EXTRA_LAUNCH_ID = "launch_id"
    }

    private var launchId: String? = null
    private var awaitingUnlock = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        launchId = intent.getStringExtra(EXTRA_LAUNCH_ID)
        if (launchId == null) {
            finish()
            return
        }
        render()
    }

    override fun onResume() {
        super.onResume()
        if (awaitingUnlock) render()
    }

    private fun render() {
        val id = launchId ?: return
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        if (km.isKeyguardLocked && km.isKeyguardSecure) {
            awaitingUnlock = true
            showMessage("Unlock to continue")
            return
        }
        awaitingUnlock = false
        if (PendingLaunchStore.peek(this, id) == null) {
            showMessage("This launch has expired")
            return
        }
        showConfirm(id)
    }

    private fun attemptLaunch(id: String) {
        // Lock-state recheck AT TAP TIME (FIX-PASS-002, Meta N-08):
        // the device may have re-locked securely between the confirm
        // screen rendering and the tap. The pending launch is NOT
        // consumed in that case — the user unlocks and resumes.
        val km = getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager
        if (km.isKeyguardLocked && km.isKeyguardSecure) {
            awaitingUnlock = true
            showMessage("Unlock to continue")
            return
        }
        val pending = PendingLaunchStore.peek(this, id)
        if (pending == null) {
            showMessage("This launch has expired")
            return
        }
        val (command, params) = pending
        // Consent recheck at execution time (step 7): consent revoked
        // since the launch was stored means the launch dies here.
        if (command == "intent" && !SettingsStore.arbitraryIntentConsent(this)) {
            discard(id)
            showMessage("This launch is no longer permitted")
            return
        }
        try {
            val built = IntentSpecBuilder.build(this, command, params)
            // Own-package recheck at execution time (step 7).
            val explicitPkg = built.intent.component?.packageName ?: built.intent.`package`
            val resolvedPkg = try {
                packageManager.resolveActivity(built.intent, PackageManager.MATCH_DEFAULT_ONLY)
                    ?.activityInfo?.packageName
            } catch (_: Exception) {
                null
            }
            if (explicitPkg == packageName || resolvedPkg == packageName) {
                discard(id)
                showMessage("Unable to open target")
                return
            }
            startActivity(built.intent)
            discard(id)
            finish()
        } catch (e: Exception) {
            // Actual no-handler / security / validation failure at tap
            // time: generic UI only, no payload, no result rewrite.
            showMessage("Unable to open target")
        }
    }

    private fun discard(id: String) {
        PendingLaunchStore.consume(this, id)
        FallbackNotifier.cancel(this, id)
    }

    private fun baseLayout(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER
        setBackgroundColor(Color.BLACK)
        setPadding(64, 64, 64, 64)
    }

    private fun messageView(text: String): TextView = TextView(this).apply {
        this.text = text
        setTextColor(Color.WHITE)
        textSize = 20f
        gravity = Gravity.CENTER
    }

    private fun showMessage(text: String) {
        val layout = baseLayout()
        layout.addView(messageView(text))
        setContentView(layout)
    }

    private fun showConfirm(id: String) {
        val layout = baseLayout()
        // Payload-free command CLASS (FIX-PASS-002, Meta N-08): the
        // user can tell a Maps navigation from an app open from a
        // raw arbitrary intent before tapping Open — without any
        // destination, URI, or other payload being displayed.
        val command = PendingLaunchStore.peek(this, id)?.first
        layout.addView(
            messageView(
                when (command) {
                    "navigate" -> "elem asked to open Maps."
                    "open" -> "elem asked to open an app."
                    "intent" -> "elem asked to run an arbitrary intent."
                    else -> "elem asked to open something."
                }
            )
        )
        val open = Button(this).apply {
            text = "Open"
            setOnClickListener { attemptLaunch(id) }
        }
        val dismiss = Button(this).apply {
            text = "Not now"
            setOnClickListener {
                discard(id)
                finish()
            }
        }
        layout.addView(open)
        layout.addView(dismiss)
        setContentView(layout)
    }
}
