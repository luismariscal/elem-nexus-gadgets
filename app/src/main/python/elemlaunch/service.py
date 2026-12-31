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

FIX-PASS-009 (LAUNCHER-011, PREMORTEM-001 PM-01 + PM-02):
- PM-01: elemlaunch.platform_shims.install_all() runs as the first
  labeled step of start() and again at the _run() prologue, so the
  pwd stub is in sys.modules before any musegadget.executor import
  (the shipped Chaquopy stdlib has no pwd; the vendored executor
  imports it at top level and the session thread died on device).
- PM-02: _run()'s whole prologue (imports, catalog replacement,
  identity load, executor/Service construction, pump creation) is
  wrapped by _run_prologue(): any exception there emits ONE
  label-only line and notifies the bridge "offline" before the
  thread exits. A pre-loop death is no longer silent (previously
  only a raw threading-excepthook traceback on stderr) and no
  longer leaves a stale state behind.

FIX-PASS-010 (LAUNCHER-012, META-BRIDGE-018):
- PM-02 labels split: the single "run_prologue" label is now
  three — "run_imports" (shims, upstream imports, catalog
  replacement), "run_identity" (identity load) and
  "run_construct" (executor/Service/pump construction) — so the
  next pre-loop death names its phase, not just its exception
  class. Each phase failure still emits exactly one label-only
  line and notifies the bridge "offline" exactly once.
- PM-04 observability (time-boxed accept): after Service
  construction, one label-only line —
  "ElemStart: sdk_token_present=true|false" — records whether
  the upstream Service got an SDK token, so the accepted PM-04
  posture (service runs with sdk_token=None; see PREMORTEM-001)
  is observable instead of silent. No behavior change; no token
  is persisted anywhere new.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading

from elemlaunch import env, platform_shims

BRIDGE = None

# FIX-PASS-008: step labels are internal constants; only these may
# ever appear in an ElemStart line. FIX-PASS-009 adds
# "platform_shims" (PM-01) and "run_prologue" (PM-02);
# FIX-PASS-010 splits "run_prologue" into the three phase labels
# "run_imports" / "run_identity" / "run_construct".
_START_STEPS = frozenset({
    "imports",
    "platform_shims",
    "env_setup",
    "cleanup_staging",
    "sanitize_endpoints",
    "arm_redaction",
    "invoke_patch",
    "run_imports",
    "run_identity",
    "run_construct",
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


def _emit_sdk_token_present(present: bool) -> None:
    """FIX-PASS-010 (PM-04 observability): one label-only line
    recording whether the constructed Service received an SDK
    token. A boolean only — never the token. Never raises."""
    try:
        print(
            f"ElemStart: sdk_token_present={'true' if present else 'false'}",
            file=sys.stderr,
            flush=True,
        )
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
    # FIX-PASS-009 (PM-01): platform shims FIRST — the pwd stub must
    # be in sys.modules before any musegadget.executor import can
    # happen in this process. Labeled like every other start step.
    _start_step("platform_shims", platform_shims.install_all)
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


class _PrologueAborted(Exception):
    """Internal control flow: a _run() prologue phase has already
    emitted its ElemStart line and notified the bridge "offline";
    _run() simply exits. Never escapes _run()."""


def _run_phase(step: str, bridge, fn, *args):
    """Run one labeled _run() prologue phase. On failure: emit the
    phase's one label-only ElemStart line, notify the bridge
    "offline" (exactly once — the notification must not mask or
    duplicate the failure report), and raise _PrologueAborted."""
    try:
        return fn(*args)
    except Exception as exc:
        _emit_start_failure(step, exc)
        try:
            bridge.notifySessionState("offline")
        except Exception:
            pass
        raise _PrologueAborted from exc


def _prologue_imports(bridge):
    """Phase run_imports: platform shims (PM-01's lazy install
    point — covers any entry that reaches _run() without going
    through start()), the upstream imports, and the catalog
    replacement with its C1-B01 assertion. Returns the imported
    modules as a tuple, or None when the catalog assertion aborted
    the start (the bridge has already been told "offline" on that
    path, exactly as before)."""
    platform_shims.install_all()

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
            return None
    return executor_mod, service_mod, config, identity, commands, compat, events


def _prologue_construct(state_dir: str, bridge, generation: int, mods, ident):
    """Phase run_construct: executor construction, the SDK-token
    read, Service construction (with the PM-04 observability line),
    _service publication, and event-pump creation."""
    global _service
    _executor_mod, service_mod, config, _identity, _commands, compat, events = mods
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
    # FIX-PASS-010 (PM-04 observability): the Service is built;
    # record whether it received an SDK token. Boolean only.
    _emit_sdk_token_present(sdk_token is not None)
    with _lock:
        if generation == _generation:
            _service = service

    queue_dir = os.path.join(os.path.dirname(state_dir.rstrip("/")), "event_queue")
    pump = events.EventPump(queue_dir, bridge)
    return service, pump


def _run_prologue(state_dir: str, bridge, generation: int):
    """Everything _run() needs before the service loop starts, in
    three labeled phases (FIX-PASS-010): run_imports (shims,
    upstream imports, catalog replacement), run_identity (identity
    load) and run_construct (executor/Service/pump construction).
    Returns (service, pump), or None when the catalog assertion
    aborted the start. A phase failure emits its ElemStart line,
    notifies the bridge, and raises _PrologueAborted."""
    mods = _run_phase("run_imports", bridge, _prologue_imports, bridge)
    if mods is None:
        return None  # Catalog assertion aborted; bridge notified.
    ident = _run_phase("run_identity", bridge, mods[3].load_or_create)
    return _run_phase(
        "run_construct",
        bridge,
        _prologue_construct,
        state_dir,
        bridge,
        generation,
        mods,
        ident,
    )


def _run(state_dir: str, bridge, generation: int) -> None:
    global _service, _loop
    # FIX-PASS-009 (PM-02) + FIX-PASS-010 label split: a prologue
    # failure used to kill this thread with only a raw traceback on
    # stderr — no ElemStart line, no bridge notification, and
    # Kotlin's next start attempt re-died the same way. Now the
    # failing phase emits one label-only line (phase + exception
    # class, never the message) and tells the bridge "offline"
    # before the thread exits (see _run_phase).
    try:
        prologue = _run_prologue(state_dir, bridge, generation)
    except _PrologueAborted:
        return  # Already emitted + notified by the failing phase.
    if prologue is None:
        return  # Catalog assertion aborted; bridge already notified.
    service, pump = prologue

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
