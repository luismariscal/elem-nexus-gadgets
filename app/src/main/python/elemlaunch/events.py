"""Reliable device-to-elem event delivery (G7) for the launcher.

The launcher's only event type is crash.report (section 0.5 reports,
persisted by Kotlin CrashReporter into the CE event queue). Records
are sent over the live link session as link.event messages, in order,
and deleted ONLY after the matching transport-level acknowledgment
(``crash.report.ack`` carrying the record's event_id). Delivery is
at-least-once; elem deduplicates by event_id / report_id.

Acknowledgments are transport-level messages, NOT commands: this pump
wraps the session's inbound handler to intercept the ONE transport ack
(``crash.report.ack``) before the SDK's own handling, and it never
reaches the command executor. FIX-PASS-001 (C1-M01): no other ``*.ack``
event is treated as an acknowledgment — an arbitrary ack-named event
can no longer delete a crash record by ID.
"""

from __future__ import annotations

import asyncio
import json
import os

from elemlaunch import env

TRANSPORT_ACK = "crash.report.ack"


class EventPump:
    def __init__(self, queue_dir: str, bridge) -> None:
        self._queue_dir = queue_dir
        self._bridge = bridge
        self._sent_ids: set[str] = set()
        self._wrapped_session = None
        self._last_state = None

    # -- ack routing ---------------------------------------------------

    def _wrap_session(self, session) -> None:
        if self._wrapped_session is session:
            return
        self._wrapped_session = session
        self._sent_ids = set()
        original = session._handle
        pump = self

        def handle(message):
            try:
                event = message.get("event") if isinstance(message, dict) else None
                if event == TRANSPORT_ACK:
                    pump._on_ack(message)
                    return None
            except Exception:
                pass
            return original(message)

        session._handle = handle

    def _on_ack(self, message: dict) -> None:
        event_id = message.get("event_id")
        if not event_id:
            data = message.get("data")
            if isinstance(data, dict):
                event_id = data.get("event_id")
        if not event_id:
            return
        self._sent_ids.discard(event_id)
        self._delete_record(event_id)

    # -- queue files ----------------------------------------------------

    def _records(self):
        try:
            names = sorted(os.listdir(self._queue_dir))
        except OSError:
            return
        for name in names:
            if not name.endswith(".json"):
                continue
            path = os.path.join(self._queue_dir, name)
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    record = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(record, dict) and record.get("event_id"):
                yield path, record

    def _delete_record(self, event_id: str) -> None:
        for path, record in list(self._records()):
            if record.get("event_id") == event_id:
                try:
                    os.unlink(path)
                except OSError:
                    pass
                return

    # -- pump loop --------------------------------------------------------

    async def run(self, service) -> None:
        while True:
            try:
                session = getattr(service, "_current", None)
                if session is not None:
                    self._wrap_session(session)
                    registered = getattr(session, "registered_at", None)
                    state = "connected" if registered else "reconnecting"
                    if state != self._last_state:
                        self._last_state = state
                        self._bridge.notifySessionState(state)
                    if registered:
                        await self._drain(session)
                else:
                    if self._last_state != "offline":
                        self._last_state = "offline"
                        self._bridge.notifySessionState("offline")
            except asyncio.CancelledError:
                raise
            except Exception:
                # The pump must never take the session down with it.
                env.log_event("event_pump_failed")
            await asyncio.sleep(2)

    async def _drain(self, session) -> None:
        for _path, record in self._records():
            event_id = record["event_id"]
            if event_id in self._sent_ids:
                continue
            await session.send({"method": "link.event", "event": record})
            self._sent_ids.add(event_id)
