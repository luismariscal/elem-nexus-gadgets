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

FIX-PASS-008 (LAUNCHER-010): the shipped APK contains no .py files
— Chaquopy packs every module as .pyc inside assets/chaquopy/*.imy
archives, so on device inspect.getsource(LinkSession._invoke)
raises and install() propagated, refusing service start even
though the pinned shape was intact (device logcat: SESSION_START
then start_failed reason=PyException). install() gained a
code-object fallback (verify_invoke_shape_code) used only when
the source could not be retrieved.

FIX-PASS-010 (LAUNCHER-012, META-BRIDGE-018 Q4 + Q2): runtime
verification is now BYTECODE-ONLY. install() always runs
verify_invoke_shape_code on the function object and never touches
inspect.getsource — the verifier that runs on device is the same
one the tests exercise, so the two can no longer drift apart.
verify_invoke_shape (the source-marker check) survives ONLY as a
pin-provenance test, run against the vendored SDK source file on
disk at test time (tests_python/test_fix_pass_002.py), where
sources actually exist. The bytecode verifier is strengthened per
Q2: the coupled markers (message.get("id"), self._invokes,
self._run_command, self.send) are checked by INSTRUCTION
ADJACENCY via the dis module, not mere name presence, and
structural checks (qualname, module, coroutine, signature) are
added. The loud-failure contract is unchanged: an unverifiable
or drifted shape still raises and the service refuses to start.
"""

from __future__ import annotations

import asyncio
import dis
import logging
import threading
import types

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
    every structural marker the mirror depends on.

    FIX-PASS-010: this source-text check is NO LONGER on the
    runtime path. It is the pin-provenance check, exercised by the
    test suite against the vendored SDK source file on disk
    (tests_python/test_fix_pass_002.py), where sources exist. The
    runtime verifier is verify_invoke_shape_code below — one
    verifier, identical on desktop and device (META-BRIDGE-018 Q4).
    """
    missing = [marker for marker in _REQUIRED_MARKERS if marker not in source]
    if missing:
        raise RuntimeError(
            "pinned LinkSession._invoke has drifted; refusing to "
            f"patch (missing markers: {missing}). Review "
            "elemlaunch.invoke_patch against the new SDK pin."
        )


# FIX-PASS-010: the runtime verifier. Bytecode equivalents of
# _REQUIRED_MARKERS, in two layers:
#
# Presence layer (aggregated over the function and every code
# object reachable from it — see _function_code_objects):
#   '"link.result"'   -> "link.result" in co_consts
#   "run_in_executor" -> "run_in_executor" in co_names
#
# Adjacency layer (META-BRIDGE-018 Q2): the coupled markers are
# checked by instruction adjacency via dis, because bare name
# presence decouples receiver, method and argument:
#   'message.get("id")' -> LOAD 'message', then (within the next
#       3 instructions) an attribute load of "get", then
#       LOAD_CONST "id"
#   "self._invokes" / "self._run_command" / "self.send" ->
#       LOAD 'self', then (within the next 2 instructions) an
#       attribute load of the respective name
# Adjacency is evaluated per code object (a pattern split across
# two scopes is not a pattern), over every walked code object.
#
# Structural layer: the function must BE the pinned method —
# __qualname__ ends with "LinkSession._invoke", __module__ is
# "musegadget.link_client", it is a coroutine function, and its
# parameters are exactly (self, message), which the mirror's
# call convention assumes.
_RECEIVER_LOAD_OPS = frozenset({
    "LOAD_FAST",
    "LOAD_FAST_CLASS",
    # A receiver captured by a nested scope (the mirror's markers
    # used inside a nested def) loads via DEREF; it is still the
    # same variable, so the coupling the adjacency check protects
    # holds. Without these, a nested-scope variant of the pinned
    # shape would false-fail.
    "LOAD_DEREF",
    "LOAD_CLASSDEREF",
})
_ATTR_LOAD_OPS = frozenset({"LOAD_METHOD", "LOAD_ATTR"})
# inspect.CO_COROUTINE, spelled as the flag bit so the runtime
# path does not import inspect at all (FIX-PASS-010).
_CO_COROUTINE = 0x80
_SELF_ATTR_MARKERS = (
    # (attribute name, source marker it stands for, window)
    ("_invokes", "self._invokes", 2),
    ("_run_command", "self._run_command", 2),
    ("send", "self.send", 2),
)


def _walk_code_objects(code):
    """Yield `code` and every code object nested in its co_consts,
    recursively."""
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _walk_code_objects(const)


def _function_code_objects(fn):
    """Every code object the verifier must consider for `fn`: its
    own __code__ (recursing into nested co_consts), PLUS code
    objects reachable from __defaults__, __kwdefaults__ and
    __closure__ cells (META-BRIDGE-018 recursion caveat — a marker
    the mirror depends on could live in a default or a closure
    cell's function, and the walk must not miss it)."""
    roots = []

    def _add(value):
        if isinstance(value, types.CodeType):
            roots.append(value)
        elif isinstance(value, types.FunctionType):
            roots.append(value.__code__)

    _add(fn.__code__)
    for value in fn.__defaults__ or ():
        _add(value)
    for value in (fn.__kwdefaults__ or {}).values():
        _add(value)
    for cell in fn.__closure__ or ():
        try:
            _add(cell.cell_contents)
        except ValueError:
            continue  # Empty cell: nothing reachable from it.
    seen = set()
    for root in roots:
        for code in _walk_code_objects(root):
            if id(code) not in seen:
                seen.add(id(code))
                yield code


def _instructions(code):
    """The code object's instructions with CACHE entries removed,
    so adjacency windows count real instructions on every Python
    version the pin runs (3.11 device, 3.12 host)."""
    return [
        ins for ins in dis.get_instructions(code) if ins.opname != "CACHE"
    ]


def _adjacent_attr(instrs, receiver: str, attr: str, window: int) -> bool:
    """True when a load of `receiver` is followed, within the next
    `window` instructions, by an attribute load of `attr`."""
    for idx, ins in enumerate(instrs):
        if ins.opname in _RECEIVER_LOAD_OPS and ins.argval == receiver:
            for nxt in instrs[idx + 1: idx + 1 + window]:
                if nxt.opname in _ATTR_LOAD_OPS and nxt.argval == attr:
                    return True
    return False


def _adjacent_message_get_id(instrs) -> bool:
    """True for the coupled pattern message.get("id"): a load of
    `message`, an attribute load of "get" within the next 3
    instructions, and LOAD_CONST "id" immediately after it."""
    for idx, ins in enumerate(instrs):
        if ins.opname in _RECEIVER_LOAD_OPS and ins.argval == "message":
            for j in range(idx + 1, min(idx + 4, len(instrs))):
                nxt = instrs[j]
                if nxt.opname in _ATTR_LOAD_OPS and nxt.argval == "get":
                    if (
                        j + 1 < len(instrs)
                        and instrs[j + 1].opname == "LOAD_CONST"
                        and instrs[j + 1].argval == "id"
                    ):
                        return True
    return False


def verify_invoke_shape_code(fn) -> None:
    """Raise unless `fn` (the LinkSession._invoke function object)
    IS the pinned method and carries, in its bytecode, every
    structural marker the mirror depends on.

    This is THE runtime verifier (FIX-PASS-010): install() runs it
    on desktop and device alike; the source-text twin
    (verify_invoke_shape) is a test-time pin check only. Any failed
    check raises the same style of RuntimeError naming the failed
    markers — verification is never skipped or softened."""
    code = getattr(fn, "__code__", None)
    if code is None:
        raise RuntimeError(
            "pinned LinkSession._invoke cannot be verified: no "
            "code object; refusing to patch. Review "
            "elemlaunch.invoke_patch against the new SDK pin."
        )

    structural = []
    qualname = getattr(fn, "__qualname__", "")
    if not (isinstance(qualname, str) and qualname.endswith("LinkSession._invoke")):
        structural.append("__qualname__ is not LinkSession._invoke")
    if getattr(fn, "__module__", None) != "musegadget.link_client":
        structural.append("__module__ is not musegadget.link_client")
    if not code.co_flags & _CO_COROUTINE:
        structural.append("not a coroutine function")
    params = code.co_varnames[: code.co_argcount]
    if params != ("self", "message"):
        structural.append("parameters are not (self, message)")

    consts: set = set()
    names: set = set()
    per_code_instrs = []
    for item in _function_code_objects(fn):
        consts.update(c for c in item.co_consts if isinstance(c, str))
        names.update(item.co_names)
        per_code_instrs.append(_instructions(item))

    missing = []
    if "link.result" not in consts:
        missing.append('"link.result"')
    if "run_in_executor" not in names:
        missing.append("run_in_executor")
    if not any(_adjacent_message_get_id(i) for i in per_code_instrs):
        missing.append('message.get("id")')
    for attr, marker, window in _SELF_ATTR_MARKERS:
        if attr not in names or not any(
            _adjacent_attr(i, "self", attr, window) for i in per_code_instrs
        ):
            missing.append(marker)

    if missing or structural:
        parts = []
        if missing:
            parts.append(f"missing markers: {missing}")
        if structural:
            parts.append(f"structural failures: {structural}")
        raise RuntimeError(
            "pinned LinkSession._invoke has drifted; refusing to "
            f"patch ({'; '.join(parts)}). Review "
            "elemlaunch.invoke_patch against the new SDK pin."
        )


def install(module=None) -> None:
    """Replace LinkSession._invoke with the correlated mirror.

    Idempotent. `module` is injectable for tests; production callers
    pass nothing and the real musegadget.link_client is imported.

    Failure is LOUD by design (META-BRIDGE-015 item 5c): if the
    pinned _invoke has drifted, verify_invoke_shape_code raises and
    the caller (service.start) propagates — the service refuses to
    start rather than run unpatched and silently lose §0.1 dedup.

    FIX-PASS-003 (E3-N02): idempotence is keyed on the identity of
    the class attribute itself, not only the module global below —
    if link_client were ever reloaded fresh in this process, the
    NEW LinkSession class is patched too.

    FIX-PASS-010: verification is bytecode-only, at runtime and in
    tests alike. install() never reads source text (the shipped
    APK has none to read); the source-marker check survives only
    as the test-time pin-provenance check.
    """
    global _original_invoke
    if module is None:
        from musegadget import link_client as module
    if module.LinkSession._invoke is _invoke_with_correlation:
        return
    fn = module.LinkSession._invoke
    if getattr(fn, "__code__", None) is None:
        raise RuntimeError(
            "pinned LinkSession._invoke cannot be verified: no "
            "code object; refusing to patch. Review "
            "elemlaunch.invoke_patch against the new SDK pin."
        )
    verify_invoke_shape_code(fn)
    _original_invoke = fn
    module.LinkSession._invoke = _invoke_with_correlation
