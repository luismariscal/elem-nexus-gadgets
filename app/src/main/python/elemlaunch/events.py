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

FIX-PASS-009 (PREMORTEM-001 PM-03): the pump is the one place that
knows the link outcome class (connected / reconnecting / offline),
and upstream log text is redacted by design (C1), so a stuck
reconnect loop was indistinguishable from the outside. On every
CLASS CHANGE the pump now also emits one label-only stderr line —
"ElemLink: state=<class>", plus "fails=<n>" for the reconnecting
class, where n counts consecutive pump cycles spent reconnecting
since the last connected cycle. Labels and a count only; no message
text, no change to the C1 redaction rule.

FIX-PASS-010 (META-BRIDGE-018, PM-03 amendment): the reconnecting
line also carries "elapsed_bucket=<bucket>" — how long the current
reconnecting EPISODE has lasted, bucketed as lt30s / 30to120s /
gt120s. The episode clock starts when the class is entered and,
like the fails count, is NOT reset by an intervening offline
cycle — only a connected cycle ends the episode. (The pump cannot
see upstream's internal backoff delay; elapsed-in-class is the
honest observable, hence the field name.) A stuck loop now shows
whether it has been stuck for seconds or minutes in one line.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from elemlaunch import env

TRANSPORT_ACK = "crash.report.ack"

# FIX-PASS-009 (PM-03): the only class labels an ElemLink line may
# ever carry — the same three states the pump reports to the bridge.
_LINK_STATES = frozenset({"connected", "reconnecting", "offline"})

# FIX-PASS-010: the only elapsed buckets an ElemLink line may carry.
_LINK_BUCKETS = frozenset({"lt30s", "30to120s", "gt120s"})


def _elapsed_bucket(elapsed_s: float) -> str:
    """Bucket an elapsed-in-class duration. Boundaries: under 30 s
    is lt30s, under 120 s is 30to120s, anything longer is gt120s."""
    if elapsed_s < 30:
        return "lt30s"
    if elapsed_s < 120:
        return "30to120s"
    return "gt120s"


def _emit_link_state(state: str, fails: int, elapsed_bucket: str = "lt30s") -> None:
    """One label-only line naming the link outcome class (and, for
    reconnecting, the consecutive-failure count and the elapsed
    bucket). Never raises; never emits anything but fixed labels
    and an integer."""
    try:
        if state not in _LINK_STATES:
            return
        if state == "reconnecting":
            if elapsed_bucket not in _LINK_BUCKETS:
                elapsed_bucket = "lt30s"
            line = (
                f"ElemLink: state=reconnecting fails={max(0, int(fails))} "
                f"elapsed_bucket={elapsed_bucket}"
            )
        else:
            line = f"ElemLink: state={state}"
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass  # Diagnostics must never break the flow they observe.


class EventPump:
    def __init__(self, queue_dir: str, bridge) -> None:
        self._queue_dir = queue_dir
        self._bridge = bridge
        self._sent_ids: set[str] = set()
        self._wrapped_session = None
        self._last_state = None
        # FIX-PASS-009 (PM-03): consecutive pump cycles spent in the
        # reconnecting class since the last connected cycle.
        self._consec_fails = 0
        # FIX-PASS-010: monotonic timestamp when the current
        # reconnecting episode began (first reconnecting cycle since
        # the last connected cycle), or None outside an episode.
        self._reconnect_since = None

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
                await self._cycle(service)
            except asyncio.CancelledError:
                raise
            except Exception:
                # The pump must never take the session down with it.
                env.log_event("event_pump_failed")
            await asyncio.sleep(2)

    async def _cycle(self, service) -> None:
        session = getattr(service, "_current", None)
        if session is not None:
            self._wrap_session(session)
            registered = getattr(session, "registered_at", None)
            state = "connected" if registered else "reconnecting"
        else:
            state = "offline"
        self._note_state(state)
        if session is not None and state == "connected":
            await self._drain(session)

    def _note_state(self, state: str) -> None:
        """Track the link outcome class for one pump cycle. On a
        class change, emit the PM-03 ElemLink line and notify the
        bridge — the same single transition point the bridge
        notification has always used, so the two can never drift
        apart."""
        now = time.monotonic()
        if state == "reconnecting":
            self._consec_fails += 1
            if self._reconnect_since is None:
                self._reconnect_since = now
        elif state == "connected":
            self._consec_fails = 0
            self._reconnect_since = None
        if state == self._last_state:
            return
        self._last_state = state
        if state == "reconnecting" and self._reconnect_since is not None:
            bucket = _elapsed_bucket(now - self._reconnect_since)
        else:
            bucket = "lt30s"
        _emit_link_state(state, self._consec_fails, bucket)
        self._bridge.notifySessionState(state)

    async def _drain(self, session) -> None:
        for _path, record in self._records():
            event_id = record["event_id"]
            if event_id in self._sent_ids:
                continue
            await session.send({"method": "link.event", "event": record})
            self._sent_ids.add(event_id)
