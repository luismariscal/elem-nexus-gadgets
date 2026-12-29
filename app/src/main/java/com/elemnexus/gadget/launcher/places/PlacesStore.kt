package com.elemnexus.gadget.launcher.places

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase

/**
 * PlacesStore — app-private CE Room store for place labels and their
 * addresses/query text (Spec §1, §3). Onboarding, the places commands,
 * and the Places editor all go through this one store.
 *
 * An unconfigured label is a row with address == null (a skipped seed,
 * or a label added without an address). Deleting removes the row
 * entirely; deleted labels are never reseeded after onboarding.
 */
@Entity(tableName = "places")
data class PlaceEntity(
    @PrimaryKey val label: String,
    val address: String?,
    val seedVersion: Int
) {
    val configured: Boolean get() = address != null
}

@Dao
interface PlaceDao {
    @Query("SELECT * FROM places ORDER BY label ASC")
    fun getAll(): List<PlaceEntity>

    @Query("SELECT * FROM places WHERE label = :label")
    fun get(label: String): PlaceEntity?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun upsert(place: PlaceEntity)

    @Query("DELETE FROM places WHERE label = :label")
    fun delete(label: String): Int

    @Query("SELECT COUNT(*) FROM places")
    fun count(): Int
}

@Database(entities = [PlaceEntity::class], version = 1, exportSchema = false)
abstract class PlacesDatabase : RoomDatabase() {
    abstract fun placeDao(): PlaceDao
}

object PlacesStore {

    /** Rate/size discipline (FIX-PASS-001 step 10): hard cap on the
     *  number of saved places; enforced by every write path that adds
     *  a NEW label (commands and the Places editor). */
    const val MAX_PLACES = 64

    @Volatile
    private var db: PlacesDatabase? = null

    private fun database(context: Context): PlacesDatabase {
        return db ?: synchronized(this) {
            db ?: Room.databaseBuilder(
                context.applicationContext,
                PlacesDatabase::class.java,
                "places.db"
            ).build().also { db = it }
        }
    }

    fun dao(context: Context): PlaceDao = database(context).placeDao()

    /**
     * Seeds the six labels exactly once. The seeded flag lives in CE
     * preferences; once set, no seed row is ever recreated (deletions
     * and unconfigures are permanent until Luis changes them).
     */
    fun seedIfNeeded(context: Context) {
        val prefs = context.getSharedPreferences("places_meta", Context.MODE_PRIVATE)
        if (prefs.getBoolean("seeded_v${SeedPlaces.SEED_VERSION}", false)) return
        val dao = dao(context)
        if (dao.count() == 0) {
            // Labels only, unconfigured (FIX-PASS-001 step 1): no
            // destination value is seeded; Luis configures each label
            // during setup or in the Places editor.
            for (label in SeedPlaces.LABELS) {
                dao.upsert(PlaceEntity(label, null, SeedPlaces.SEED_VERSION))
            }
        }
        prefs.edit().putBoolean("seeded_v${SeedPlaces.SEED_VERSION}", true).apply()
    }

    fun listConfiguredLabels(context: Context): List<String> =
        dao(context).getAll().filter { it.configured }.map { it.label }

    fun listUnconfiguredLabels(context: Context): List<String> =
        dao(context).getAll().filter { !it.configured }.map { it.label }

    fun get(context: Context, label: String): PlaceEntity? = dao(context).get(label)

    fun set(context: Context, label: String, address: String) {
        dao(context).upsert(PlaceEntity(label, address, SeedPlaces.SEED_VERSION))
    }

    /** Skip/unconfigure: keep the label, clear and overwrite the address. */
    fun unconfigure(context: Context, label: String) {
        val dao = dao(context)
        if (dao.get(label) != null) {
            dao.upsert(PlaceEntity(label, null, SeedPlaces.SEED_VERSION))
        }
    }

    fun addUnconfigured(context: Context, label: String) {
        dao(context).upsert(PlaceEntity(label, null, SeedPlaces.SEED_VERSION))
    }

    /** Returns true if a row existed. */
    fun delete(context: Context, label: String): Boolean =
        dao(context).delete(label) > 0
}
