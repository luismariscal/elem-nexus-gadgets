package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.launch.FallbackNotifier
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * FIX-PASS-012 (Meta seam 1): the L7 fallback notification carries
 * the invoke ID + outcome category as its sub-text — verbatim, and
 * nothing else about the command.
 */
class FallbackNotifierSubTextTest {

    @Test
    fun outcomeAndInvokeId() {
        assertEquals(
            "fallback_notification · invoke ID abc-123",
            FallbackNotifier.subText("abc-123", "fallback_notification")
        )
    }

    @Test
    fun invokeIdOnly() {
        assertEquals(
            "invoke ID abc-123",
            FallbackNotifier.subText("abc-123", null)
        )
    }

    @Test
    fun outcomeOnly() {
        assertEquals(
            "fallback_notification",
            FallbackNotifier.subText(null, "fallback_notification")
        )
    }

    @Test
    fun neitherIsNull() {
        assertNull(FallbackNotifier.subText(null, null))
        assertNull(FallbackNotifier.subText("", ""))
    }
}
