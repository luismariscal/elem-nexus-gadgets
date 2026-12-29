package com.elemnexus.gadget.launcher.places

/**
 * The six seed place LABELS (Spec Launcher §2 / Requirements L6).
 *
 * FIX-PASS-001 step 1 (META-BRIDGE-010 finding P0): seed destinations
 * are NO LONGER compiled into source or the APK. Earlier builds
 * hardcoded real destination values here; anyone holding the source
 * packet or the APK could extract them, and unconfiguring a place in
 * the app did not remove the compiled copy. The labels now ship
 * UNCONFIGURED (no address at all); Luis enters each address during
 * setup or later in the Places editor, and values exist only in
 * app-private CE storage on the device (Spec G3). Logs and command
 * results reference places by label only.
 */
object SeedPlaces {

    const val SEED_VERSION = 1

    /** Labels only — never addresses. Order is the onboarding order. */
    val LABELS: List<String> = listOf(
        "home",
        "work",
        "gym-rainbow",
        "gym-tropicana",
        "school",
        "exchange"
    )
}
