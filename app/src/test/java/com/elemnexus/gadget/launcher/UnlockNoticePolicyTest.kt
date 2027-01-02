package com.elemnexus.gadget.launcher

import com.elemnexus.gadget.launcher.service.UnlockNoticePolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * FIX-PASS-012 (F-01): BootReceiver's "Unlock once to reconnect
 * elem" notice must be cancelled exactly when the session reaches
 * connected — and never in a state where the notice is either not
 * posted yet or still telling the truth.
 */
class UnlockNoticePolicyTest {

    @Test
    fun notificationIdMatchesBootReceiversNotice() {
        // SessionService cancels by this ID; BootReceiver posts by
        // it. 4101 is the shipped ID from the original build.
        assertEquals(4101, UnlockNoticePolicy.NOTIFICATION_ID)
    }

    @Test
    fun connectedCancels() {
        assertTrue(UnlockNoticePolicy.shouldCancel("connected"))
    }

    @Test
    fun otherStatesDoNotCancel() {
        assertFalse(UnlockNoticePolicy.shouldCancel("reconnecting"))
        assertFalse(UnlockNoticePolicy.shouldCancel("offline"))
        assertFalse(UnlockNoticePolicy.shouldCancel("locked_credentials"))
        assertFalse(UnlockNoticePolicy.shouldCancel(""))
    }
}
