package com.elemnexus.gadget.launcher.util

import android.content.Context

/**
 * CE settings/preferences (Spec §3): onboarding state, the five-item
 * grants checklist is computed live (not stored), and the revocable
 * arbitrary-intent consent (G6). Consent defaults to FALSE and is only
 * ever set by Luis's affirmative action in onboarding or Settings.
 */
object SettingsStore {

    private const val PREFS = "settings"

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun arbitraryIntentConsent(context: Context): Boolean =
        prefs(context).getBoolean("arbitrary_intent_consent", false)

    fun setArbitraryIntentConsent(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean("arbitrary_intent_consent", value).apply()
        SafeLogger.event(
            SafeLogger.Event.SETTINGS_CHANGED,
            outcome = if (value) "intent_consent_on" else "intent_consent_off"
        )
    }

    fun onboardingComplete(context: Context): Boolean =
        prefs(context).getBoolean("onboarding_complete", false)

    fun setOnboardingComplete(context: Context, value: Boolean) {
        prefs(context).edit().putBoolean("onboarding_complete", value).apply()
    }

    /** DE paired hint (§0.3): a Boolean only — never a token. */
    fun setPairedHint(context: Context, paired: Boolean) {
        CeFiles.deContext(context).getSharedPreferences("de_state", Context.MODE_PRIVATE)
            .edit().putBoolean("paired_hint", paired).apply()
    }

    fun pairedHint(context: Context): Boolean =
        try {
            CeFiles.deContext(context).getSharedPreferences("de_state", Context.MODE_PRIVATE)
                .getBoolean("paired_hint", false)
        } catch (_: Exception) {
            false
        }
}
