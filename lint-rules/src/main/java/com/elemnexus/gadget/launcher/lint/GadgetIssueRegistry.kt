package com.elemnexus.gadget.launcher.lint

import com.android.tools.lint.client.api.IssueRegistry
import com.android.tools.lint.client.api.Vendor
import com.android.tools.lint.detector.api.CURRENT_API

/**
 * Registers the launcher's static checks (Spec section 1, step 7).
 * Referenced from the jar manifest's Lint-Registry-v2 attribute.
 */
class GadgetIssueRegistry : IssueRegistry() {
    override val issues = listOf(
        TokenSubmitCallersDetector.ISSUE,
        BriefContentWritersDetector.ISSUE,
    )

    override val api: Int = CURRENT_API

    override val vendor = Vendor(
        vendorName = "ELEM Gadget",
        feedbackUrl = "https://github.com/luismariscal/elem-nexus-gadgets",
        contact = "elem",
    )
}
