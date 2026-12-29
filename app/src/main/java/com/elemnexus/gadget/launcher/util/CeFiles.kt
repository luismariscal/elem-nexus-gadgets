package com.elemnexus.gadget.launcher.util

import android.content.Context
import android.os.Build
import android.system.Os
import java.io.File
import java.io.FileOutputStream

/**
 * Storage helpers for the FBE split (Spec §0.3).
 *
 * CE (credential-encrypted) storage is the default [Context] storage:
 * pairing credentials, places, settings, command-ID cache, run markers,
 * and crash/event payloads live there and are unavailable before the
 * first post-reboot unlock.
 *
 * DE (device-protected) storage holds only the minimum Direct Boot
 * state: schema version, a Boolean paired hint, and minimal boot
 * timestamps used by §0.5 correlation. Never a token.
 */
object CeFiles {

    fun ceFilesDir(context: Context): File = context.filesDir

    fun deContext(context: Context): Context =
        context.createDeviceProtectedStorageContext()

    fun deFilesDir(context: Context): File = deContext(context).filesDir

    /** SDK state dir (identity.json / pairing.json live here, upstream-owned). */
    fun musegadgetStateDir(context: Context): File =
        File(ceFilesDir(context), "musegadget").apply { mkdirs() }

    fun pairingDir(context: Context): File =
        File(ceFilesDir(context), "pairing").apply { mkdirs() }

    fun pairingPendingDir(context: Context): File =
        File(ceFilesDir(context), "pairing_pending").apply { mkdirs() }

    fun eventQueueDir(context: Context): File =
        File(ceFilesDir(context), "event_queue").apply { mkdirs() }

    fun crashPendingDir(context: Context): File =
        File(ceFilesDir(context), "crash_pending").apply { mkdirs() }

    /**
     * Atomic write: temp file in the same directory, fsync, rename.
     * The temp file is CREATED with the requested mode (default 0600)
     * via Os.open, so its contents are never briefly world-readable
     * under a permissive umask before a chmod lands (FIX-PASS-001,
     * B-04).
     */
    fun atomicWrite(file: File, bytes: ByteArray, mode: Int? = null) {
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, file.name + ".tmp-" + System.nanoTime())
        val fd = Os.open(
            tmp.absolutePath,
            android.system.OsConstants.O_WRONLY or
                android.system.OsConstants.O_CREAT or
                android.system.OsConstants.O_TRUNC,
            mode ?: 0b110000000
        )
        FileOutputStream(fd).use { out ->
            out.write(bytes)
            out.fd.sync()
        }
        if (!tmp.renameTo(file)) {
            // Same-directory rename is atomic on Android filesystems; a
            // failure here is a real storage problem, surfaced to caller.
            tmp.delete()
            throw IllegalStateException("atomic rename failed")
        }
    }

    fun atomicWriteText(file: File, text: String, mode: Int? = null) =
        atomicWrite(file, text.toByteArray(Charsets.UTF_8), mode)

    /** Best-effort secure delete: overwrite then unlink. */
    fun secureDelete(file: File) {
        try {
            if (file.exists()) {
                val len = file.length()
                if (len > 0) {
                    FileOutputStream(file).use { out ->
                        out.write(ByteArray(len.toInt().coerceAtMost(1 shl 20)))
                        out.fd.sync()
                    }
                }
                file.delete()
            }
        } catch (_: Exception) {
            try {
                file.delete()
            } catch (_: Exception) {
            }
        }
    }
}
