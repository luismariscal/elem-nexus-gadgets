package com.elemnexus.gadget.launcher.lint

import com.android.tools.lint.detector.api.Category
import com.android.tools.lint.detector.api.Detector
import com.android.tools.lint.detector.api.Implementation
import com.android.tools.lint.detector.api.Issue
import com.android.tools.lint.detector.api.JavaContext
import com.android.tools.lint.detector.api.Scope
import com.android.tools.lint.detector.api.Severity
import com.android.tools.lint.detector.api.SourceCodeScanner
import com.intellij.psi.PsiMethod
import org.jetbrains.uast.UCallExpression

/**
 * L1 static check (Spec section 1, step 7): BriefContentWriters.
 *
 * The launcher never receives brief content (scope limit: briefs are
 * the standby gadget's surface; elem supplies card content, never
 * brief text, to this app). Any write call whose receiver or argument
 * names reference brief content is flagged so a future feature cannot
 * quietly turn the launcher into a brief display. Tripwire, not a
 * security boundary.
 */
class BriefContentWritersDetector : Detector(), SourceCodeScanner {

    override fun getApplicableMethodNames(): List<String> = listOf(
        "writeText", "writeBytes", "write", "setText", "putString", "put"
    )

    override fun visitMethodCall(
        context: JavaContext,
        node: UCallExpression,
        method: PsiMethod
    ) {
        val text = node.asSourceString()
        if (BRIEF_NAME.containsMatchIn(text)) {
            context.report(
                ISSUE,
                node,
                context.getLocation(node),
                "Brief content must not be written by the launcher (scope limit: elem supplies card content, never brief text)"
            )
        }
    }

    companion object {
        private val BRIEF_NAME = Regex("(?i)brief(content|text|body)")

        val ISSUE: Issue = Issue.create(
            id = "BriefContentWriters",
            briefDescription = "Launcher writes brief content",
            explanation = "The launcher's scope limit: elem never supplies brief content to this app. " +
                "Writes referencing brief content are forbidden.",
            category = Category.CORRECTNESS,
            priority = 8,
            severity = Severity.ERROR,
            implementation = Implementation(
                BriefContentWritersDetector::class.java,
                Scope.JAVA_FILE_SCOPE
            )
        )
    }
}
