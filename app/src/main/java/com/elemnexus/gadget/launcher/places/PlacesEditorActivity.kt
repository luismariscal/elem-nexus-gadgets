package com.elemnexus.gadget.launcher.places

import android.app.Activity
import android.app.AlertDialog
import android.os.Bundle
import android.widget.EditText
import android.widget.LinearLayout
import com.elemnexus.gadget.launcher.executor.Commands
import com.elemnexus.gadget.launcher.ui.Ui
import java.util.concurrent.Executors

/**
 * PlacesEditorActivity (Spec §1/§2): the non-exported, true-black
 * in-app editor, reachable from launcher home and Settings. Lists
 * configured/unconfigured labels; supports edit, add, delete, and
 * skip/unconfigure — all through PlacesStore, the same write path as
 * the places commands.
 *
 * Addresses are visible ONLY inside this explicit private editor —
 * never in command results, logs, notifications, or the home screen.
 */
class PlacesEditorActivity : Activity() {

    private val io = Executors.newSingleThreadExecutor()
    private lateinit var column: LinearLayout

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val scroll = Ui.root(this)
        column = Ui.column(scroll)
        column.addView(Ui.title(this, "Places"))
        column.addView(
            Ui.body(this, "Saved places elem can navigate to by label. Addresses stay on this phone.")
        )
        refresh()
    }

    override fun onDestroy() {
        io.shutdown()
        super.onDestroy()
    }

    private fun refresh() {
        io.execute {
            PlacesStore.seedIfNeeded(this)
            val rows = PlacesStore.dao(this).getAll()
            runOnUiThread { render(rows) }
        }
    }

    private fun render(rows: List<PlaceEntity>) {
        // Remove everything after the two header views.
        while (column.childCount > 2) column.removeViewAt(2)
        for (row in rows) {
            val cardView = Ui.card(this)
            cardView.addView(Ui.heading(this, row.label))
            cardView.addView(
                Ui.body(this, if (row.configured) row.address!! else "Not configured")
            )
            val actions = Ui.row(this)
            actions.addView(Ui.button(this, "Edit") { editAddress(row) })
            if (row.configured) {
                actions.addView(Ui.button(this, "Unconfigure") {
                    io.execute {
                        PlacesStore.unconfigure(this, row.label)
                        refresh()
                    }
                })
            }
            actions.addView(Ui.button(this, "Delete") { confirmDelete(row) })
            cardView.addView(actions)
            column.addView(cardView)
        }

        val addCard = Ui.card(this)
        addCard.addView(Ui.heading(this, "Add a place"))
        val labelField = Ui.field(this, "label (a-z, 0-9, -)")
        val addressField = Ui.field(this, "address or search text")
        addCard.addView(labelField)
        addCard.addView(addressField)
        addCard.addView(Ui.button(this, "Add") {
            val label = labelField.text.toString().trim()
            val address = addressField.text.toString().trim()
            if (!Commands.LABEL_REGEX.matches(label) || address.isEmpty() || address.length > 300) {
                showMessage("A label is lowercase letters, digits, and dashes (max 32). An address is up to 300 characters.")
                return@button
            }
            io.execute {
                // Same cap as the places_set command (FIX-PASS-001 step 10).
                if (PlacesStore.get(this, label) == null &&
                    PlacesStore.dao(this).count() >= PlacesStore.MAX_PLACES
                ) {
                    runOnUiThread {
                        showMessage("Too many saved places (max ${PlacesStore.MAX_PLACES}). Delete one first.")
                    }
                    return@execute
                }
                PlacesStore.set(this, label, address)
                refresh()
            }
        })
        column.addView(addCard)
    }

    private fun editAddress(row: PlaceEntity) {
        val field = EditText(this).apply {
            setText(row.address ?: "")
            hint = "address or search text"
        }
        AlertDialog.Builder(this)
            .setTitle(row.label)
            .setView(field)
            .setPositiveButton("Save") { _, _ ->
                val address = field.text.toString().trim()
                if (address.isEmpty() || address.length > 300) {
                    showMessage("An address is 1 to 300 characters.")
                    return@setPositiveButton
                }
                io.execute {
                    PlacesStore.set(this, row.label, address)
                    refresh()
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun confirmDelete(row: PlaceEntity) {
        AlertDialog.Builder(this)
            .setTitle("Delete ${row.label}?")
            .setMessage("The label is removed and is not restored automatically.")
            .setPositiveButton("Delete") { _, _ ->
                io.execute {
                    PlacesStore.delete(this, row.label)
                    refresh()
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showMessage(text: String) {
        AlertDialog.Builder(this).setMessage(text).setPositiveButton("OK", null).show()
    }
}
