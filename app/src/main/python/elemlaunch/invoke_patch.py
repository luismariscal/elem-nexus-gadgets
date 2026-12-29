"""A1-01 (FIX-PASS-002): make the link layer's invoke ID reach the
executor, WITHOUT editing the vendored SDK.

Investigation (A1-01-INVESTIGATION.md) established, from the pinned
source (sdk/linux/src/musegadget/link_client.py, pin b1a3822):

- The invoke ID IS present before dispatch: LinkSession._invoke
  extracts it (``invoke_id = message.get("id")``) and echoes it in
  the link.result reply — it is simply never passed to
  ``run_command(command, params, timeout_ms)``.
- Dispatch is NOT synchronous: _handle spawns _invoke as an asyncio
  task (up to 4 concurrent, semaphore-gated) and _invoke runs
  run_command in a thread-pool executor. A context set in the event
  loop therefore cannot be trusted to reach the executor thread.
- LinkSession._invoke IS runtime-patchable from the overlay: it is a
  plain class attribute, and runtime replacement is this overlay's
  established pattern (COMMAND_SPECS replacement in service.py,
  session._handle wrapping in events.py). No SDK file is edited.

This module replaces _invoke with a line-for-line mirror of the
pinned original whose ONLY change is wrapping the run_command call:
the wrapper sets the invoke ID in a thread-local INSIDE the worker
thread that actually calls run_command, and clears it afterwards.
ElemExecutor.run reads that thread-local and keys its G5 envelope
and bridge request on the real inbound ID, so a transport retry of
the same invocation presents the same ID to the Kotlin claim-cache
and is answered from the cache instead of executing twice (§0.1).

Drift guard: install() verifies the pinned _invoke source still
contains every structural marker the mirror depends on and raises
loudly otherwise — a pin bump that changes _invoke fails service
start instead of silently desynchronising the mirror.

FIX-PASS-003 (META-BRIDGE-015 item 5 + elem E3-N01/E3-N02):
- Invoke-ID policy: an inbound ID is used as the executor/cache key
  ONLY when it is a string of 1..MAX_INVOKE_ID_LENGTH characters.
  Empty, non-string, or oversized IDs are NOT used as cache keys —
  the dispatch proceeds uncorrelated (per-call UUID in compat) so a
  hostile or malformed ID cannot bloat the persisted Kotlin cache
  or collide claims. The link.result reply still carries the
  original ID; only the correlation is dropped, and the drop is
  logged with a fixed payload-free line.
- _correlated_call saves and restores the PREVIOUS thread-local
  value instead of clearing to None, so a future nested dispatch on
  one thread cannot silently drop an outer invoke's ID (E3-N01).
- install() idempotence is keyed on the identity of the class
  attribute itself, so a reloaded link_client module in the same
  process is still patched (E3-N02).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading

log = logging.getLogger("musegadget.link_client")

_state = threading.local()

# Structural markers of the pinned LinkSession._invoke (b1a3822) that
# the mirror below depends on. All must be present in the source of
# the method being replaced.
_REQUIRED_MARKERS = (
    'message.get("id")',
    "run_in_executor",
    '"link.result"',
    "self._invokes",
    "self._run_command",
    "self.send",
)

_original_invoke = None

# FIX-PASS-003 (META-BRIDGE-015 item 5): the invoke-ID shape policy.
# Real link invoke IDs are short opaque tokens; 128 chars is far
# above any legitimate ID and far below anything that could bloat
# the persisted claim cache (whose whole file is rewritten on every
# claim/complete, keyed by these IDs).
MAX_INVOKE_ID_LENGTH = 128


def is_usable_invoke_id(value) -> bool:
    """True only for IDs allowed to key the executor/cache: a string
    of 1..MAX_INVOKE_ID_LENGTH characters. Everything else (None,
    empty, non-string, oversized) must take the uncorrelated path."""
    return isinstance(value, str) and 1 <= len(value) <= MAX_INVOKE_ID_LENGTH


def current_invoke_id() -> str | None:
    """The inbound link invoke ID for the command executing on THIS
    thread, or None outside a correlated dispatch — and None when
    the dispatched ID fails the shape policy above, so no caller can
    accidentally key on an unusable ID."""
    value = getattr(_state, "invoke_id", None)
    return value if is_usable_invoke_id(value) else None


def _correlated_call(run_command, invoke_id, command, params, timeout_ms):
    """Runs run_command with the invoke ID visible as a thread-local
    for exactly the duration of the call, in the worker thread.

    FIX-PASS-003 (E3-N01): the previous thread-local value is saved
    and RESTORED afterwards (not cleared to None), so a nested
    dispatch on the same thread returns the outer invoke's ID to it.
    """
    previous = getattr(_state, "invoke_id", None)
    _state.invoke_id = invoke_id
    try:
        return run_command(command, params, timeout_ms)
    finally:
        _state.invoke_id = previous


async def _invoke_with_correlation(self, message):
    """Mirror of the pinned LinkSession._invoke — identical control
    flow, identical reply shape; only the run_command call is wrapped
    in _correlated_call."""
    invoke_id = message.get("id")
    command = message.get("command") or ""
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    timeout_ms = message.get("timeout_ms") or None
    if not invoke_id:
        return
    log.info("invoke %s", command)
    # FIX-PASS-003 (META-BRIDGE-015 item 5): only a policy-conforming
    # ID is correlated into the executor. A malformed/oversized ID
    # still gets its command executed and its link.result reply
    # under the original ID — it simply does not become a cache key;
    # the executor falls back to a per-call UUID for it.
    correlation_id = invoke_id if is_usable_invoke_id(invoke_id) else None
    if correlation_id is None:
        log.info("invoke id not usable for correlation; uncorrelated dispatch")
    async with self._invokes:
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            _correlated_call,
            self._run_command,
            correlation_id,
            command,
            params,
            timeout_ms,
        )
    await self.send({"method": "link.result", "id": invoke_id, **result})


def verify_invoke_shape(source: str) -> None:
    """Raise unless `source` (the text of LinkSession._invoke) has
    every structural marker the mirror depends on."""
    missing = [marker for marker in _REQUIRED_MARKERS if marker not in source]
    if missing:
        raise RuntimeError(
            "pinned LinkSession._invoke has drifted; refusing to "
            f"patch (missing markers: {missing}). Review "
            "elemlaunch.invoke_patch against the new SDK pin."
        )


def install(module=None) -> None:
    """Replace LinkSession._invoke with the correlated mirror.

    Idempotent. `module` is injectable for tests; production callers
    pass nothing and the real musegadget.link_client is imported.

    Failure is LOUD by design (META-BRIDGE-015 item 5c): if the
    pinned _invoke has drifted, verify_invoke_shape raises and the
    caller (service.start) propagates — the service refuses to
    start rather than run unpatched and silently lose §0.1 dedup.

    FIX-PASS-003 (E3-N02): idempotence is keyed on the identity of
    the class attribute itself, not only the module global below —
    if link_client were ever reloaded fresh in this process, the
    NEW LinkSession class is patched too.
    """
    global _original_invoke
    if module is None:
        from musegadget import link_client as module
    if module.LinkSession._invoke is _invoke_with_correlation:
        return
    verify_invoke_shape(inspect.getsource(module.LinkSession._invoke))
    _original_invoke = module.LinkSession._invoke
    module.LinkSession._invoke = _invoke_with_correlation
