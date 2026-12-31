"""Gadget service assembly (Spec Launcher section 2).

Replaces the upstream COMMAND_SPECS with our six-command catalog in
BOTH upstream namespaces before registration (the executor module and
the service module each bind their own reference), builds the upstream
Service with our bridging executor, and runs the G7 event pump
alongside it. The vendored SDK files are never modified — the
replacement happens in memory at runtime.

FIX-PASS-001:
- C1-B01 residual: after replacement, BOTH bindings are asserted to
  equal exactly the six catalog names; a mismatch aborts service start
  loudly instead of registering a wrong catalog.
- C2-01: persisted pairing endpoints are sanitized against the
  SPEC-AMENDMENT-001 allowlist before the Service is constructed.
- Step 9: start/stop is generation-guarded; stop_and_wait() joins the
  service thread so pairing reset can wait for quiescence; when the
  service thread dies for any reason, the bridge is told "offline" so
  the UI never shows a stale running state.

FIX-PASS-002 (Meta N-02, N-03):
- stop_and_wait(timeout_s) takes ONLY the timeout (the Kotlin reset
  path previously passed the state dir as a first argument, the call
  raised, and the exception was swallowed — reset proceeded against a
  live service). The Kotlin caller now checks the returned Boolean
  and defers the reset when quiescence is not achieved.
- Generation discipline: _generation is bumped ONLY by start(), under
  _lock, when a new service thread is actually created. stop_and_wait
  no longer bumps it (the bump stranded the old run's cleanup, which
  skipped clearing _service/_loop on the mismatch). A finishing run
  clears the globals only when its generation is still current, i.e.
  no newer run has taken ownership.
- The event-pump task is cancelled AND awaited before the service
  loop unwinds, so no pump outlives its service.
- A1-01: the link invoke-ID correlation patch
  (elemlaunch.invoke_patch) is installed at start, before any
  LinkSession can dispatch.

FIX-PASS-008 (LAUNCHER-010): each synchronous step of start() is
labeled, and a failure emits ONE label-only stderr line —
"ElemStart: step=<label> exc=<ExceptionClassName>" — before the
exception propagates (start still fails loudly, exactly as
before). No exception message, value, or path is ever emitted:
the step label comes from a fixed allowlist and the exception
contributes only its class name. When every step succeeds, one
"ElemStart: steps_ok=true" line is emitted. Rationale: the
LAUNCHER-009 device failure (invoke_patch.install raising on
archive-loaded bytecode) surfaced in logcat only as a bare
PyException; any future device-only failure in this chain now
names its step in a single log line.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading

from elemlaunch import env

BRIDGE = None

# FIX-PASS-008: step labels are internal constants; only these may
# ever appear in an ElemStart line.
_START_STEPS = frozenset({
    "imports",
    "env_setup",
    "cleanup_staging",
    "sanitize_endpoints",
    "arm_redaction",
    "invoke_patch",
})
_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,48}")


def _emit_start_failure(step: str, exc: BaseException) -> None:
    """One label-only line naming the failed start step and the
    exception's CLASS NAME. Never raises; never emits the exception
    message or any value."""
    try:
        if step not in _START_STEPS:
            return
        name = type(exc).__name__
        if not _SAFE_TOKEN.fullmatch(name):
            name = "Exception"
        print(f"ElemStart: step={step} exc={name}", file=sys.stderr, flush=True)
    except Exception:
        pass  # Diagnostics must never break the flow they observe.


def _emit_start_ok() -> None:
    """One line confirming every synchronous start step succeeded.
    Never raises."""
    try:
        print("ElemStart: steps_ok=true", file=sys.stderr, flush=True)
    except Exception:
        pass


def _start_step(step: str, fn, *args):
    """Run one labeled start step. On failure, emit the step's
    ElemStart line and RE-RAISE — the loud-failure contract is
    unchanged; the line is evidence, not handling."""
    try:
        return fn(*args)
    except Exception as exc:
        _emit_start_failure(step, exc)
        raise

_service = None
_loop: asyncio.AbstractEventLoop | None = None
_thread: threading.Thread | None = None
_generation = 0
_lock = threading.Lock()


def start(state_dir: str, bridge) -> None:
    """Called from the Kotlin SessionService (background thread)."""
    global BRIDGE, _thread, _generation
    BRIDGE = bridge
    # FIX-PASS-008: every synchronous step is labeled; a failure
    # emits one ElemStart line (step + exception class only) and
    # propagates, unchanged.
    try:
        from elemlaunch import invoke_patch, pairing
    except Exception as exc:
        _emit_start_failure("imports", exc)
        raise

    _start_step("env_setup", env.setup, state_dir)
    _start_step("cleanup_staging", pairing.cleanup_staging, state_dir)
    _start_step(
        "sanitize_endpoints", pairing.sanitize_persisted_endpoints, state_dir
    )
    _start_step("arm_redaction", env.arm_redaction)
    # A1-01 (FIX-PASS-002): make the link layer's invoke ID reachable
    # by the executor BEFORE any session exists. Fails loudly if the
    # pinned _invoke shape has drifted.
    _start_step("invoke_patch", invoke_patch.install)
    _emit_start_ok()
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _generation += 1
        _thread = threading.Thread(
            target=_run, args=(state_dir, bridge, _generation),
            name="elemlaunch-service", daemon=True,
        )
        _thread.start()


def _run(state_dir: str, bridge, generation: int) -> None:
    global _service, _loop
    import musegadget.executor as executor_mod
    import musegadget.service as service_mod
    from musegadget import config, identity

    from elemlaunch import commands, compat, events

    # Catalog replacement BEFORE Service construction/registration,
    # with the C1-B01 assertion: both upstream bindings must end up
    # equal to exactly our six commands.
    executor_mod.COMMAND_SPECS = commands.CATALOG
    service_mod.COMMAND_SPECS = commands.CATALOG
    expected = set(commands.CATALOG)
    for binding in (executor_mod.COMMAND_SPECS, service_mod.COMMAND_SPECS):
        if set(binding) != expected:
            env.log_event("catalog_assertion_failed")
            try:
                bridge.notifySessionState("offline")
            except Exception:
                pass
            return

    ident = identity.load_or_create()
    executor = compat.ElemExecutor(compat.android_account(state_dir), bridge)
    try:
        sdk_token = config.sdk_token()
    except Exception:
        sdk_token = None
    service = service_mod.Service(
        identity=ident,
        executor=executor,
        sdk_token=sdk_token,
        display_name="ELEM Launcher",
    )
    with _lock:
        if generation == _generation:
            _service = service

    queue_dir = os.path.join(os.path.dirname(state_dir.rstrip("/")), "event_queue")
    pump = events.EventPump(queue_dir, bridge)

    async def _amain() -> None:
        global _loop
        with _lock:
            if generation == _generation:
                _loop = asyncio.get_running_loop()
        pump_task = asyncio.ensure_future(pump.run(service))
        try:
            await service.run()
        finally:
            # N-03: the pump is cancelled AND awaited — it must not
            # outlive the service loop it drains for.
            pump_task.cancel()
            try:
                await pump_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

    try:
        asyncio.run(_amain())
    except Exception:
        env.log_event("service_stopped_error")
    finally:
        with _lock:
            # Clear only our own run's globals; a newer generation
            # owns them now and must not be clobbered (N-03).
            if generation == _generation:
                _service = None
                _loop = None
        # Step 9: a dead service thread must never leave a stale
        # "running" state behind in the UI.
        try:
            bridge.notifySessionState("offline")
        except Exception:
            pass


def stop() -> None:
    """Orderly stop: upstream Service.stop() suppresses the abnormal-
    exit crash report; Kotlin marks the shutdown complete after the
    service thread winds down (Spec section 0.5)."""
    with _lock:
        service, loop = _service, _loop
    if service is not None and loop is not None and loop.is_running():
        loop.call_soon_threadsafe(service.stop)


def stop_and_wait(timeout_s: float = 10.0) -> bool:
    """Stop and JOIN the service thread: pairing reset waits for
    quiescence before it deletes pairing state. Returns True only
    when the thread has actually finished; False means the caller
    must NOT proceed (FIX-PASS-002, Meta N-02)."""
    with _lock:
        thread = _thread
    if thread is None:
        return True
    stop()
    thread.join(timeout_s)
    return not thread.is_alive()


def is_running() -> bool:
    with _lock:
        thread = _thread
    return thread is not None and thread.is_alive()
