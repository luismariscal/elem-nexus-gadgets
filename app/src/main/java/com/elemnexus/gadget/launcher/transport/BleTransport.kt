package com.elemnexus.gadget.launcher.transport

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothGattServer
import android.bluetooth.BluetoothGattServerCallback
import android.bluetooth.BluetoothGattService
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.content.Context
import android.os.ParcelUuid
import android.util.Base64
import com.elemnexus.gadget.launcher.bridge.GadgetBridge
import com.elemnexus.gadget.launcher.bridge.PyCall
import com.elemnexus.gadget.launcher.util.SafeLogger
import java.util.UUID
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/**
 * Android BLE peripheral transport — OUR adaptation (Spec G2/C7),
 * replacing the pinned SDK's BlueZ/D-Bus GATT server, which cannot run
 * on Android. It exposes exactly the GATT service the pinned SDK
 * defines (sdk/linux/src/musegadget/ble_server.py):
 *
 *   service  7fdd3d1c-38ea-46cf-8b46-314ecf5f240c
 *   RX       4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01  (write / write-no-response)
 *   TX       d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c  (read / notify)
 *
 * Bytes are forwarded untouched to the Python pairing bridge
 * (elemlaunch.ble_bridge), which drives the SDK's own
 * ble_setup.SetupController through its Transport protocol; packets
 * coming back are notified on TX. Pairing cryptography stays upstream.
 *
 * This is the SECONDARY pairing path. Sign-in pairing (token + OTP ->
 * device-token mint) is primary: same-phone BLE scans do not reliably
 * surface the gadget in the Muse app (RESEARCH.md §1.3).
 *
 * FIX-PASS-001 step 8 — hardening and an explicit protocol limit:
 * - One bound central at a time: a second device is disconnected
 *   while a pairing session is bound to the first.
 * - Writes are forwarded to Python through ONE ordered, bounded
 *   queue (no thread-per-write); prepared writes and nonzero offsets
 *   are rejected explicitly instead of being silently mishandled.
 * - The adapter name set for advertising is restored on stop.
 * - PROTOCOL LIMIT (documented, not fixable app-side): the GATT
 *   characteristics use plain read/write permissions with no link-
 *   layer bonding/encryption requirement. That matches the pinned
 *   SDK's protocol design — the pairing session itself performs ECDH
 *   key agreement and encrypts provisioning payloads at the
 *   application layer (musegadget/pairing.py), and the Muse app peer
 *   does not bond. Requiring link-layer encryption would change the
 *   upstream protocol, which the vendored-SDK rule forbids.
 */
@SuppressLint("MissingPermission") // Callers gate on the Nearby Devices grant (checklist).
object BleTransport {

    val SERVICE_UUID: UUID = UUID.fromString("7fdd3d1c-38ea-46cf-8b46-314ecf5f240c")
    val RX_UUID: UUID = UUID.fromString("4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01")
    val TX_UUID: UUID = UUID.fromString("d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c")
    private val CCC_UUID: UUID = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")

    @Volatile
    private var server: BluetoothGattServer? = null

    @Volatile
    private var connectedDevice: BluetoothDevice? = null

    @Volatile
    private var txCharacteristic: BluetoothGattCharacteristic? = null

    @Volatile
    private var mtu: Int = 23

    @Volatile
    private var originalAdapterName: String? = null

    /**
     * Single-threaded, bounded forwarding queue: BLE writes reach the
     * Python protocol in arrival order, and a flood drops (with a log
     * event) instead of spawning unbounded threads.
     */
    private val writeQueue = ThreadPoolExecutor(
        1, 1, 0L, TimeUnit.MILLISECONDS,
        ArrayBlockingQueue(32),
        ThreadPoolExecutor.AbortPolicy()
    )

    private fun forwardToPython(task: () -> Unit) {
        try {
            writeQueue.execute { runCatching { task() } }
        } catch (e: Exception) {
            SafeLogger.event(
                SafeLogger.Event.TRANSPORT_STATE,
                outcome = "ble_write_dropped"
            )
        }
    }

    fun currentMtu(): Int = mtu

    fun isRunning(): Boolean = server != null

    fun start(context: Context, bleName: String) {
        if (server != null) return
        val manager = context.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
        val adapter = manager.adapter ?: return
        val gattServer = manager.openGattServer(context, callback) ?: return
        server = gattServer

        val tx = BluetoothGattCharacteristic(
            TX_UUID,
            BluetoothGattCharacteristic.PROPERTY_READ or BluetoothGattCharacteristic.PROPERTY_NOTIFY,
            BluetoothGattCharacteristic.PERMISSION_READ
        )
        tx.addDescriptor(
            BluetoothGattDescriptor(
                CCC_UUID,
                BluetoothGattDescriptor.PERMISSION_READ or BluetoothGattDescriptor.PERMISSION_WRITE
            )
        )
        val rx = BluetoothGattCharacteristic(
            RX_UUID,
            BluetoothGattCharacteristic.PROPERTY_WRITE or
                BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE,
            BluetoothGattCharacteristic.PERMISSION_WRITE
        )
        val service = BluetoothGattService(SERVICE_UUID, BluetoothGattService.SERVICE_TYPE_PRIMARY)
        service.addCharacteristic(rx)
        service.addCharacteristic(tx)
        txCharacteristic = tx
        gattServer.addService(service)

        GadgetBridge.bleTxListener = { packet -> notifyTx(packet) }

        val advertiser = adapter.bluetoothLeAdvertiser
        if (advertiser != null) {
            try {
                if (originalAdapterName == null) {
                    originalAdapterName = adapter.name
                }
                adapter.setName(bleName)
            } catch (_: Exception) {
            }
            val settings = AdvertiseSettings.Builder()
                .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
                .setConnectable(true)
                .build()
            val data = AdvertiseData.Builder()
                .addServiceUuid(ParcelUuid(SERVICE_UUID))
                .setIncludeDeviceName(true)
                .build()
            advertiser.startAdvertising(settings, data, advertiseCallback)
        }
        SafeLogger.event(SafeLogger.Event.TRANSPORT_STATE, outcome = "ble_advertising")
    }

    fun stop(context: Context) {
        try {
            val manager = context.getSystemService(Context.BLUETOOTH_SERVICE) as BluetoothManager
            manager.adapter?.bluetoothLeAdvertiser?.stopAdvertising(advertiseCallback)
            // Restore the adapter name advertising overwrote (step 8).
            val original = originalAdapterName
            if (original != null) {
                try {
                    manager.adapter?.setName(original)
                } catch (_: Exception) {
                }
                originalAdapterName = null
            }
        } catch (_: Exception) {
        }
        try {
            server?.close()
        } catch (_: Exception) {
        }
        server = null
        connectedDevice = null
        GadgetBridge.bleTxListener = null
        SafeLogger.event(SafeLogger.Event.TRANSPORT_STATE, outcome = "ble_stopped")
    }

    private fun notifyTx(packet: ByteArray) {
        val device = connectedDevice ?: return
        val tx = txCharacteristic ?: return
        val srv = server ?: return
        tx.value = packet
        try {
            val sent = srv.notifyCharacteristicChanged(device, tx, false)
            if (!sent) {
                SafeLogger.event(
                    SafeLogger.Event.TRANSPORT_STATE,
                    outcome = "ble_notify_failed"
                )
            }
        } catch (e: Exception) {
            SafeLogger.event(
                SafeLogger.Event.TRANSPORT_STATE,
                outcome = "ble_notify_failed",
                reason = e.javaClass.simpleName.take(40)
            )
        }
    }

    private val advertiseCallback = object : AdvertiseCallback() {
        override fun onStartFailure(errorCode: Int) {
            SafeLogger.event(
                SafeLogger.Event.TRANSPORT_STATE,
                outcome = "ble_advertise_failed",
                count = errorCode
            )
        }
    }

    private val callback = object : BluetoothGattServerCallback() {
        override fun onConnectionStateChange(device: BluetoothDevice, status: Int, newState: Int) {
            if (newState == BluetoothGatt.STATE_CONNECTED) {
                val bound = connectedDevice
                if (bound != null && bound.address != device.address) {
                    // Single-device binding (step 8): one pairing
                    // session at a time; extras are disconnected, the
                    // bound device is never silently replaced.
                    try {
                        server?.cancelConnection(device)
                    } catch (_: Exception) {
                    }
                    SafeLogger.event(
                        SafeLogger.Event.TRANSPORT_STATE,
                        outcome = "ble_extra_device_rejected"
                    )
                    return
                }
                connectedDevice = device
            } else if (newState == BluetoothGatt.STATE_DISCONNECTED) {
                if (connectedDevice?.address == device.address) {
                    connectedDevice = null
                }
                forwardToPython { PyCall.call("elemlaunch.ble_bridge", "on_disconnect") }
            }
        }

        override fun onMtuChanged(device: BluetoothDevice, newMtu: Int) {
            mtu = newMtu
        }

        override fun onCharacteristicWriteRequest(
            device: BluetoothDevice,
            requestId: Int,
            characteristic: BluetoothGattCharacteristic,
            preparedWrite: Boolean,
            responseNeeded: Boolean,
            offset: Int,
            value: ByteArray
        ) {
            // Prepared writes and offsets are rejected EXPLICITLY
            // (step 8): the framing protocol has no use for them, and
            // silently ignoring them corrupted stream assembly.
            val unsupported = preparedWrite || offset != 0
            if (characteristic.uuid == RX_UUID && !unsupported) {
                val encoded = Base64.encodeToString(value, Base64.NO_WRAP)
                forwardToPython { PyCall.call("elemlaunch.ble_bridge", "on_write", encoded) }
            }
            if (responseNeeded) {
                try {
                    server?.sendResponse(
                        device, requestId,
                        if (unsupported) {
                            BluetoothGatt.GATT_REQUEST_NOT_SUPPORTED
                        } else {
                            BluetoothGatt.GATT_SUCCESS
                        },
                        offset, null
                    )
                } catch (_: Exception) {
                }
            }
        }
    }
}
