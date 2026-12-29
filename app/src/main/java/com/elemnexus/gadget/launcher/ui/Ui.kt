package com.elemnexus.gadget.launcher.ui

import android.app.Activity
import android.graphics.Color
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * Tiny programmatic UI helpers. C4: every background is true black
 * (#000000), foregrounds high-contrast, no light theme anywhere.
 */
object Ui {
    const val BLACK = Color.BLACK
    const val WHITE = Color.WHITE
    const val MUTED = 0xFFB8B8B8.toInt()
    const val ACCENT = 0xFF8AB4FF.toInt()
    const val CARD = 0xFF101010.toInt()

    fun dp(activity: Activity, value: Int): Int =
        (value * activity.resources.displayMetrics.density).toInt()

    fun root(activity: Activity): ScrollView {
        val scroll = ScrollView(activity).apply { setBackgroundColor(BLACK) }
        val column = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(activity, 20), dp(activity, 20), dp(activity, 20), dp(activity, 20))
            tag = "column"
        }
        scroll.addView(column)
        activity.setContentView(scroll)
        return scroll
    }

    fun column(scroll: ScrollView): LinearLayout = scroll.findViewWithTag("column")

    fun title(activity: Activity, text: String): TextView = TextView(activity).apply {
        this.text = text
        setTextColor(WHITE)
        textSize = 24f
        setPadding(0, 0, 0, dp(activity, 12))
    }

    fun heading(activity: Activity, text: String): TextView = TextView(activity).apply {
        this.text = text
        setTextColor(WHITE)
        textSize = 18f
        setPadding(0, dp(activity, 20), 0, dp(activity, 6))
    }

    fun body(activity: Activity, text: String): TextView = TextView(activity).apply {
        this.text = text
        setTextColor(MUTED)
        textSize = 15f
    }

    fun card(activity: Activity): LinearLayout = LinearLayout(activity).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundColor(CARD)
        setPadding(dp(activity, 16), dp(activity, 16), dp(activity, 16), dp(activity, 16))
        val params = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        params.setMargins(0, dp(activity, 8), 0, dp(activity, 8))
        layoutParams = params
    }

    fun button(activity: Activity, text: String, onClick: (View) -> Unit): Button =
        Button(activity).apply {
            this.text = text
            setTextColor(WHITE)
            setBackgroundColor(0xFF1C1C1C.toInt())
            setOnClickListener(onClick)
        }

    fun field(activity: Activity, hint: String, password: Boolean = false): EditText =
        EditText(activity).apply {
            this.hint = hint
            setTextColor(WHITE)
            setHintTextColor(MUTED)
            setBackgroundColor(0xFF1A1A1A.toInt())
            if (password) {
                inputType = android.text.InputType.TYPE_CLASS_TEXT or
                    android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
            }
            setPadding(dp(activity, 12), dp(activity, 12), dp(activity, 12), dp(activity, 12))
        }

    fun row(activity: Activity): LinearLayout = LinearLayout(activity).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
    }
}
