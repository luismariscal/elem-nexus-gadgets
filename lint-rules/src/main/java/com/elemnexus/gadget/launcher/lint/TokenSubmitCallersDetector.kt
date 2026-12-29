package com.elemnexus.gadget.launcher.lint

import com.android.tools.lint.detector.api.Category
import com.android.tools.lint.detector.api.Context
import com.android.tools.lint.detector.api.Detector
import com.android.tools.lint.detector.api.Implementation
import com.android.tools.lint.detector.api.Issue
import com.android.tools.lint.detector.api.JavaContext
import com.android.tools.lint.detector.api.Scope
import com.android.tools.lint.detector.api.Severity
import com.android.tools.lint.detector.api.SourceCodeScanner
import com.intellij.psi.PsiMethod
import org.jetbrains.uast.UCallExpression
import org.jetbrains.uast.UClass
import org.jetbrains.uast.ULambdaExpression
import org.jetbrains.uast.getParentOfType

/**
 * L1 static check (Spec section 1, step 7): the ONLY permitted caller
 * of PairingManager.submitSdkToken is the onboarding token field's
 * submit callback. A call from anywhere else fails the build — the
 * token must never be submittable from another screen, a deep link, or
 * a test hook.
 *
 * FIX-PASS-001 (B-M04): strengthened from a per-call class check to a
 * project-wide invariant — ALL call sites are collected, and
 * afterCheckProject enforces (a) exactly ONE call site in the whole
 * project, (b) inside OnboardingActivity, (c) inside a callback
 * lambda (the button click handler), not a bare lifecycle-method
 * body. A second call site anywhere — even inside OnboardingActivity —
 * now fails the build.
 */
class TokenSubmitCallersDetector : Detector(), SourceCodeScanner {

    private data class Site(val context: JavaContext, val node: UCallExpression)

    private val sites = mutableListOf<Site>()

    override fun getApplicableMethodNames(): List<String> = listOf("submitSdkToken")

    override fun visitMethodCall(
        context: JavaContext,
        node: UCallExpression,
        method: PsiMethod
    ) {
        val evaluator = context.evaluator
        if (!evaluator.isMemberInClass(method, PAIRING_MANAGER)) return
        sites.add(Site(context, node))
    }

    override fun afterCheckProject(context: Context) {
        if (sites.size > 1) {
            for (site in sites) {
                site.context.report(
                    ISSUE,
                    site.node,
                    site.context.getLocation(site.node),
                    "submitSdkToken must have exactly ONE call site in the project " +
                        "(found ${sites.size}); the token must be submittable from nowhere else"
                )
            }
            return
        }
        val site = sites.singleOrNull() ?: return
        // getContainingUClass() is unresolved against lint-api 31.9.2's
        // bundled UAST (CI run 52632187390); walking to the nearest
        // containing UClass via getParentOfType is the same lookup.
        val enclosingClass = site.node.getParentOfType<UClass>(true)?.qualifiedName ?: ""
        val inLambda = site.node.getParentOfType<ULambdaExpression>(true) != null
        if (enclosingClass != ONBOARDING_ACTIVITY || !inLambda) {
            site.context.report(
                ISSUE,
                site.node,
                site.context.getLocation(site.node),
                "submitSdkToken may only be called from a callback inside OnboardingActivity"
            )
        }
    }

    companion object {
        private const val PAIRING_MANAGER =
            "com.elemnexus.gadget.launcher.pairing.PairingManager"
        private const val ONBOARDING_ACTIVITY =
            "com.elemnexus.gadget.launcher.pairing.OnboardingActivity"

        val ISSUE: Issue = Issue.create(
            id = "TokenSubmitCallers",
            briefDescription = "SDK token submitted outside onboarding",
            explanation = "PairingManager.submitSdkToken writes the SDK token to staging. " +
                "Its only permitted caller is the onboarding token field's submit callback, " +
                "and there must be exactly one such call site in the project.",
            category = Category.SECURITY,
            priority = 10,
            severity = Severity.ERROR,
            implementation = Implementation(
                TokenSubmitCallersDetector::class.java,
                Scope.JAVA_FILE_SCOPE
            )
        )
    }
}
