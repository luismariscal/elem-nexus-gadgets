"""Executor bridge to Kotlin, plus the upstream drift guard.

The catalog Muse registers contains only our six commands
(elemlaunch.service replaces COMMAND_SPECS before registration). This
executor is the second line of defence: it forwards catalog commands
to the single Kotlin CommandExecutor — the one dispatch and G5
envelope implementation — and never touches upstream's built-in
handlers. If an SDK bump renames or drops one of the four refused
built-ins, import fails loudly instead of drifting silently.

FIX-PASS-001 steps 5+6 (A1-01, A1-02, C1-B01..C1-M05):

- Catalog membership is decided HERE, before any param validation:
  the four named upstream built-ins and every other non-catalog string
  are refused BY NAME from Python too (C1-M02), with a complete G5
  refusal envelope — they are never forwarded.
- Only the exact transport ack ``crash.report.ack`` is special; any
  other ``*.ack`` command string is a non-catalog refusal (C1-M01).
- Param validation failures REJECT with a G5 error envelope; invalid
  params are never forwarded (C1-M04). The 128 KiB cap is enforced on
  the serialized request before dispatch.
- EVERY outcome — including a native-bridge failure or a malformed
  bridge reply — is a complete G5 envelope (A1-02). The upstream
  ``ok()`` wrapper only ever carries that envelope as its payload.
- Command IDs: FIX-PASS-002 (A1-01) — the pinned SDK's run()
  signature receives no link invoke id, but the ID is present in
  LinkSession._invoke before dispatch and that method is
  runtime-patchable. elemlaunch.invoke_patch mirrors _invoke with a
  thread-local correlation wrapper, so run() now keys its envelope
  and bridge request on the REAL inbound invoke ID whenever one is
  being dispatched; the Kotlin claim-cache then dedups transport
  retries exactly as §0.1 requires. Outside a correlated dispatch
  (no ID reachable) run() still mints a per-call UUID. See
  A1-01-INVESTIGATION.md.
- FIX-PASS-003 (META-BRIDGE-015 item 5): invoke_patch.current_
  invoke_id() enforces the ID shape policy (string, 1..128 chars);
  empty, non-string, or oversized inbound IDs never become cache
  keys — run() takes the per-call UUID path for them.
- FIX-PASS-013 (LAUNCHER-015, META-BRIDGE-022 F1): the two
  identifiers are SEPARATED. ``request_id`` (the link invoke ID when
  correlated, else a per-call UUID) is the bridge/result correlation
  value ONLY: it keys the bridge request and the G5 envelopes this
  module mints. ``invoke_id`` is invoke_patch.current_invoke_id()
  alone — possibly None — and is the only value that may be labeled
  an invoke ID downstream: it travels in the bridge request as its
  own field and is what the Kotlin executor records on the
  last-command card and the fallback notification. Before this pass
  the single conflated ``command_id`` let a minted UUID reach those
  surfaces labeled as the invoke ID. Python-side terminal outcomes
  that never cross the bridge (non-catalog refusals, INVALID_PARAMS
  rejections) are now also reported to the bridge's recordOutcome
  hook so they update the last-command card (INT-4); recording is
  best-effort and can never change the returned envelope.
"""

from __future__ import annotations

import json
import os
import time
import uuid

from musegadget.executor import Executor as UpstreamExecutor
from musegadget.executor import ok

from elemlaunch import invoke_patch
from elemlaunch.commands import CATALOG, MAX_PARAMS_BYTES, validate

# Upstream built-ins this gadget must NEVER expose (Spec section 0.1).
REFUSED_UPSTREAM_COMMANDS = frozenset(
    {"system.run", "file.read", "file.write", "device.health"}
)

# The one transport-level acknowledgment routed outside the executor
# by elemlaunch.events; accepted here only as a no-op (G7).
TRANSPORT_ACK = "crash.report.ack"


def check_upstream_commands(specs=None) -> None:
    from musegadget.executor import COMMAND_SPECS

    specs = COMMAND_SPECS if specs is None else specs
    missing = REFUSED_UPSTREAM_COMMANDS - set(specs)
    if missing:
        raise RuntimeError(
            "upstream dropped commands we refuse by name: "
            f"{sorted(missing)}; review elemlaunch.compat before "
            "updating the vendored SDK"
        )


check_upstream_commands()


def android_account(home: str):
    """The app's own identity. No pwd lookup, no demotion: everything
    already runs as the app UID, which is exactly the sandbox we want.
    (Upstream's Executor only stores the account; our run() never uses
    its shell/file handlers.)"""
    from musegadget.executor import Account

    return Account(name="app", uid=os.getuid(), gid=os.getgid(), home=home)


def _g5(command: str, status: str, code: str | None = None,
        message: str | None = None, retryable: bool = False,
        refused: str | None = None, result=None, command_id: str = "") -> dict:
    """A complete G5 envelope, mirroring the Kotlin Envelope shape."""
    envelope = {
        "id": command_id,
        "command": command,
        "status": status,
        "ts": int(time.time() * 1000),
    }
    if result is not None:
        envelope["result"] = result
    if refused is not None:
        envelope["refused"] = refused
    if code is not None:
        envelope["error"] = {
            "code": code,
            "message": message or "",
            "retryable": retryable,
        }
    return envelope


def _refusal(command: str, command_id: str = "") -> dict:
    return _g5(
        command, "refused", code="NOT_IN_CATALOG",
        message="command not in catalog", refused=command,
        command_id=command_id,
    )


def _envelope_complete(envelope, command: str) -> bool:
    if not isinstance(envelope, dict):
        return False
    if envelope.get("command") != command:
        return False
    if envelope.get("status") not in ("ok", "error", "refused"):
        return False
    if not isinstance(envelope.get("id"), str):
        return False
    if not isinstance(envelope.get("ts"), (int, float)):
        return False
    if envelope["status"] in ("error", "refused"):
        error = envelope.get("error")
        if not isinstance(error, dict) or not isinstance(error.get("code"), str):
            return False
    return True


class ElemExecutor(UpstreamExecutor):
    """Membership, validation, and forwarding to the Kotlin executor."""

    def __init__(self, account, bridge=None) -> None:
        super().__init__(account)
        self._bridge = bridge

    def run(self, command: str, params: dict, timeout_ms: int | None = None) -> dict:
        # FIX-PASS-013 (F1): the two identifiers, kept separate.
        # invoke_id is the link layer's ID alone (None outside a
        # correlated dispatch); request_id is the correlation value
        # for the bridge request and the envelopes minted here — the
        # invoke ID when there is one, else a per-call UUID. Only
        # invoke_id is ever labeled an invoke ID downstream.
        invoke_id = invoke_patch.current_invoke_id()
        request_id = invoke_id or uuid.uuid4().hex
        # Transport ack (G7): routed by elemlaunch.events and never
        # dispatched. Accepted here only as a side-effect-free no-op.
        if command == TRANSPORT_ACK:
            return ok({"ack": True})
        # Membership BEFORE params (step 6): any other *.ack, the four
        # named built-ins, and every non-catalog string are refused by
        # name from Python as well (C1-M01, C1-M02).
        if (
            not isinstance(command, str)
            or command.endswith(".ack")
            or command in REFUSED_UPSTREAM_COMMANDS
            or command not in CATALOG
        ):
            envelope = _refusal(
                command if isinstance(command, str) else "", request_id
            )
            self._record(envelope, invoke_id)
            return ok(envelope)
        # Contract validation REJECTS; invalid params never forward.
        problem = validate(command, params)
        if problem is not None:
            envelope = _g5(
                command, "error", code="INVALID_PARAMS", message=problem,
                command_id=request_id,
            )
            self._record(envelope, invoke_id)
            return ok(envelope)
        if self._bridge is None:
            return ok(_g5(
                command, "error", code="INTERNAL",
                message="native bridge unavailable", command_id=request_id,
            ))
        request = json.dumps(
            {
                "id": request_id,
                "invoke_id": invoke_id,
                "command": command,
                "params": params,
            }
        )
        if len(request.encode("utf-8")) > MAX_PARAMS_BYTES + 512:
            envelope = _g5(
                command, "error", code="INVALID_PARAMS",
                message="params too large", command_id=request_id,
            )
            self._record(envelope, invoke_id)
            return ok(envelope)
        try:
            raw = self._bridge.executeCommand(request)
            envelope = json.loads(raw)
        except Exception:
            return ok(_g5(
                command, "error", code="INTERNAL",
                message="native bridge failed", command_id=request_id,
            ))
        if not _envelope_complete(envelope, command):
            # A1-02: a malformed bridge reply never passes as a result;
            # elem still receives exactly one complete G5 envelope.
            return ok(_g5(
                command, "error", code="INTERNAL",
                message="native bridge returned a malformed envelope",
                command_id=request_id,
            ))
        return ok(envelope)

    def _record(self, envelope: dict, invoke_id: str | None) -> None:
        """FIX-PASS-013: report a Python-side terminal outcome to the
        bridge's recordOutcome hook so the last-command card updates
        (INT-4) even though the command never crossed the bridge.

        The record carries invoke_id ONLY — never request_id — so an
        uncorrelated refusal records a null invoke ID, not the minted
        UUID (F1 invariant). The recorded outcome is the envelope's
        error code (the refusal category). Best-effort by design: a
        missing or failing hook never changes the envelope run()
        returns, and a bridge that predates the hook is skipped.
        """
        if self._bridge is None:
            return
        record_outcome = getattr(self._bridge, "recordOutcome", None)
        if record_outcome is None:
            return
        error = envelope.get("error")
        record = {
            "command": envelope.get("command", ""),
            "invoke_id": invoke_id,
            "status": envelope.get("status", ""),
            "ts": envelope.get("ts", 0),
            "outcome": error.get("code") if isinstance(error, dict) else None,
        }
        try:
            record_outcome(json.dumps(record))
        except Exception:
            pass
