"""BLE setup bridge (Spec Launcher section 1, step 3b; secondary path).

The primary pairing path is the SDK-token sign-in (hatch_login). This
module wires the upstream BLE SetupController to the Kotlin GATT
server instead of the Linux BlueZ server: Kotlin owns the radio
(GadgetBridge.bleNotify / bleMtu), this module owns the protocol.
Provisioning reuses the upstream CLI's own verify-and-save, unmodified.
"""

from __future__ import annotations

import base64
import socket
import threading

_controller = None
_started = False
_lock = threading.Lock()


class _KotlinTransport:
    """SetupController Transport over the Kotlin GATT server."""

    def __init__(self, bridge) -> None:
        self._bridge = bridge

    def send_packets(self, packets) -> None:
        for packet in packets:
            self._bridge.bleNotify(base64.b64encode(bytes(packet)).decode("ascii"))

    def mtu(self) -> int:
        try:
            value = int(self._bridge.bleMtu())
            return value if value > 0 else 23
        except Exception:
            return 23

    def disconnect(self, delay: float = 0.0) -> None:
        # The Kotlin GATT server manages connection lifetime; there is
        # no imperative disconnect exposed to the overlay.
        return None


class _Network:
    """SetupController Network. A phone has no Wi-Fi connection entry
    to provision; connectivity is a plain reachability check."""

    @staticmethod
    def is_online() -> bool:
        try:
            with socket.create_connection(("api.muse.ai", 443), timeout=3):
                return True
        except OSError:
            return False

    @staticmethod
    def current_connection_entry():
        return {}


def start(state_dir: str, bridge) -> bool:
    """Open BLE setup. Returns False if the SDK token is missing or
    setup is already running."""
    global _controller, _started
    with _lock:
        if _started:
            return True
        from elemlaunch import env

        env.setup(state_dir)
        from musegadget import __version__, cli, config, identity
        from musegadget.ble_setup import SetupController
        from musegadget.pairing import PairingSession

        try:
            sdk_token = config.sdk_token()
        except Exception:
            sdk_token = None
        if not sdk_token:
            return False
        ident = identity.load_or_create()
        pairing = PairingSession(
            node_id=ident.node_id,
            device_id=ident.device_id,
            mac=ident.mac,
            firmware_version=__version__,
            sdk_token=sdk_token,
        )
        _controller = SetupController(
            pairing=pairing,
            identity=ident,
            version=__version__,
            transport=_KotlinTransport(bridge),
            network=_Network(),
            provision=cli._verify_and_save,
            on_complete=lambda: stop(),
        )
        _controller.start()
        _started = True
        return True


def on_write(data_b64: str) -> None:
    controller = _controller
    if controller is None:
        return
    try:
        controller.on_write(base64.b64decode(data_b64))
    except Exception:
        pass


def on_disconnect() -> None:
    controller = _controller
    if controller is not None:
        try:
            controller.on_disconnect()
        except Exception:
            pass


def stop() -> None:
    global _controller, _started
    with _lock:
        controller, _controller = _controller, None
        _started = False
    if controller is not None:
        try:
            controller.stop()
        except Exception:
            pass
