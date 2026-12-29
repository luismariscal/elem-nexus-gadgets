package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.places.SeedPlaces
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Step 1 regression guard (META-BRIDGE-010 P0): the seed places are
 * LABELS ONLY — six labels, no addresses compiled into the app.
 * Runs in CI via :launcher:testReleaseUnitTest.
 */
class SeedPlacesTest {

    @Test
    fun exactlyTheSixLabels() {
        assertEquals(
            listOf(
                "home", "work", "gym-rainbow", "gym-tropicana",
                "school", "exchange"
            ),
            SeedPlaces.LABELS
        )
    }

    @Test
    fun labelsLookLikeLabelsNotAddresses() {
        for (label in SeedPlaces.LABELS) {
            assertTrue(label.all { it.isLowerCase() || it.isDigit() || it == '-' })
        }
    }
}
