"""FIX-PASS-011 regression tests (LAUNCHER-013, META-BRIDGE-019).

Meta AI's Q2 pass/fail case suite for the bytecode invoke
verifier, received 2026-12-31 via Luis relay and saved verbatim
at ~/workspace/nexus-gadget/META-BRIDGE-019-q2-cases.py, turned
into a real test module. Every case ID and every case SOURCE is
Meta's, verbatim; only the harness is adapted:

- the verifier entry point is verify_invoke_shape_code (Meta's
  suite assumed a `verify_invoke_shape` import);
- pytest.mark.parametrize becomes unittest subTest loops, and
  pytest.mark.xfail(strict=True) becomes
  unittest.expectedFailure — same strict semantics: an
  unexpected PASS of a residual test FAILS this suite.

elem's adjudication (PIN-STRICT — the runtime verifier certifies
the pinned SDK shape; alternate forms force review on refactor),
applied on top of Meta's expectations:

- P2-self-loop-receiver: Meta PASS -> adjudicated FAIL. The
  pinned receiver is the get_running_loop() call chain (or a
  loop variable); self._loop arrives via an attribute load, not
  a variable load, and is rejected.
- P8-send-referenced: Meta PASS -> adjudicated FAIL. The pinned
  form is the direct self.send(...) call; referencing the method
  and calling it through a variable is rejected.
- P3 (the pinned receiver form) and P4 (nested _run_command
  capture) stay PASS.
- F5-link-result-dead-branch: classified by the actual compile
  (see test_F5 below), and the classification is INTERPRETER-
  DEPENDENT — measured, not assumed: CPython 3.12 (elem's host)
  eliminates the `if False:` branch (no "link.result" const
  survives -> F5 is a CORE fail there), while CPython 3.11
  (CI + the Chaquopy device runtime) KEEPS the branch (consts
  include "link.result" -> the verifier accepts the shape and
  F5 is a RESIDUAL there, exactly Meta's predicted outcome for
  the 3.11 build). The test asserts whichever behavior the
  running interpreter's compile implies, so the suite is green
  and honest on both; the DEVICE classification is RESIDUAL.
- R2-send-referenced-not-called: PROMOTED from residual to core
  FAIL. Meta left it residual on the assumption that catching it
  needs dataflow analysis; it does not — the pin-strict call-form
  rule (a CALL must follow the self.send load before the loaded
  method is stored/popped) catches it directly. R1, R3, R4 and
  the closure residual genuinely need dataflow and stay strict
  expected-failures.
"""

import _bootstrap  # noqa: F401

import os
import textwrap
import types
import unittest

from _bootstrap import LAUNCHER_DIR

from elemlaunch import invoke_patch
from elemlaunch.invoke_patch import verify_invoke_shape_code as verify


def assert_pass(fn):
    verify(fn)


def assert_fail(fn):
    try:
        verify(fn)
    except Exception:
        return
    raise AssertionError("expected verifier failure")


# Meta's fixture, verbatim.
BASE = '''
async def _invoke(self, message):
    invoke_id = message.get("id")
    self._invokes[invoke_id] = None
    result = await loop.run_in_executor(None, self._run_command, message)
    await self.send({"method": "link.result", "id": invoke_id, "result": result})
    return result
'''


def make_invoke(source):
    namespace = {}
    body = textwrap.indent(textwrap.dedent(source).strip(), "    ")
    exec("class LinkSession:\n" + body, namespace)
    fn = namespace["LinkSession"]._invoke
    fn.__module__ = "musegadget.link_client"
    return fn


def variant(old, new):
    assert old in BASE, old
    return BASE.replace(old, new)


# Meta's CASES, verbatim except the two adjudicated expectation
# flips (P2, P8 — marked inline) and the promoted R2 appended at
# the end as a core case under its original ID.
CASES = [
    ("P0-baseline", True, BASE),
    ("P1-get-default", True, variant('message.get("id")', 'message.get("id", None)')),
    # ADJUDICATED (pin-strict): Meta expected PASS; self._loop is
    # an attribute receiver and fails the receiver rule.
    ("P2-self-loop-receiver", False, variant("loop.run_in_executor", "self._loop.run_in_executor")),
    ("P3-get-running-loop-receiver", True, variant("loop.run_in_executor", "asyncio.get_running_loop().run_in_executor")),
    ("P4-nested-lambda-run-command", True, variant("loop.run_in_executor(None, self._run_command, message)", "loop.run_in_executor(None, lambda: self._run_command(message))")),
    ("P5-nested-helper-message", True, '''
async def _invoke(self, message):
    async def read_id():
        return message.get("id")
    invoke_id = await read_id()
    self._invokes[invoke_id] = None
    result = await loop.run_in_executor(None, self._run_command, message)
    await self.send({"method": "link.result", "id": invoke_id, "result": result})
    return result
'''),
    ("P6-comprehension-invokes", True, variant("self._invokes[invoke_id] = None", "_ = [self._invokes[k] for k in ()]")),
    ("P7-folded-link-result", True, variant('"link.result"', '"link" + ".result"')),
    # ADJUDICATED (pin-strict): Meta expected PASS; the pinned
    # form is the direct self.send(...) call.
    ("P8-send-referenced", False, variant("await self.send({", "sender = self.send\n    await sender({")),

    ("F1-link-result-docstring", False, variant('invoke_id = message.get("id")', '"""Handles link.result."""\n    invoke_id = message.get("id")').replace('"link.result"', '"link.done"')),
    ("F2-link-result-join", False, variant('"link.result"', '".".join(("link", "result"))')),
    ("F3-link-result-fstring", False, variant('invoke_id = message.get("id")', 'kind = "result"\n    invoke_id = message.get("id")').replace('"link.result"', 'f"link.{kind}"')),
    ("F4-link-result-larger-const", False, variant('"link.result"', '"link.result.v2"')),
    # F5 lives in its own test below (classification guard).

    ("F6-other-get-id", False, variant('invoke_id = message.get("id")', 'kind = message["kind"]\n    invoke_id = other.get("id")')),
    ("F7-message-get-name-id-elsewhere", False, variant('invoke_id = message.get("id")', 'invoke_id = message.get("name")\n    key = "id"\n    invoke_id = message[key]')),
    ("F8-message-pop-config-get", False, variant('invoke_id = message.get("id")', 'config.get("x")\n    invoke_id = message.pop("id")')),
    ("F9-getter-decoupled", False, variant('invoke_id = message.get("id")', 'getter = message.get\n    invoke_id = getter("id")')),
    ("F10-message-other-get", False, variant('message.get("id")', 'message.other.get("id")')),
    ("F11-getattr-message-get", False, variant('message.get("id")', 'getattr(message, "get")("id")')),

    ("F12-other-invokes", False, variant("self._invokes[invoke_id] = None", "other._invokes[invoke_id] = None")),
    ("F13-self-other-invokes", False, variant("self._invokes[invoke_id] = None", "self.other._invokes[invoke_id] = None")),
    ("F14-other-run-command", False, variant("self._run_command", "other._run_command")),
    ("F15-self-other-run-command", False, variant("self._run_command", "self.other._run_command")),
    ("F16-other-send", False, variant("await self.send(", "await other.send(")),
    ("F17-self-other-send", False, variant("await self.send(", "await self.other.send(")),
    ("F18-getattr-self-invokes", False, variant("self._invokes[invoke_id] = None", 'getattr(self, "_invokes")[invoke_id] = None')),
    ("F19-getattr-self-send", False, variant("await self.send(", 'await getattr(self, "send")(')),

    ("F20-executor-receiver", False, variant("result = await loop.run_in_executor", "_ = loop\n    result = await executor.run_in_executor")),
    ("F21-self-executor-receiver", False, variant("loop.run_in_executor", "self._executor.run_in_executor")),
    ("F22-bare-run-in-executor", False, variant("result = await loop.run_in_executor", "_ = loop\n    result = await run_in_executor")),
    ("F23-getattr-run-in-executor", False, variant("loop.run_in_executor", 'getattr(loop, "run_in_executor")')),

    ("F24-sync-def", False, '''
def _invoke(self, message):
    invoke_id = message.get("id")
    self._invokes[invoke_id] = None
    result = loop.run_in_executor(None, self._run_command, message)
    self.send({"method": "link.result", "id": invoke_id, "result": result})
    return result
'''),
    ("F25-async-generator", False, variant("return result", "yield result")),
    ("F26-extra-required-arg", False, variant("async def _invoke(self, message):", "async def _invoke(self, message, extra):")),
    ("F27-added-default", False, variant("async def _invoke(self, message):", "async def _invoke(self, message, timeout=None):")),
    ("F28-posonly", False, variant("async def _invoke(self, message):", "async def _invoke(self, message, /):")),
    ("F29-kwonly", False, variant("async def _invoke(self, message):", "async def _invoke(self, message, *, timeout=None):")),
    ("F30-varargs-kwargs", False, variant("async def _invoke(self, message):", "async def _invoke(self, message, *args, **kwargs):")),

    # PROMOTED from Meta's residual group (see module docstring):
    # the call-form rule catches a referenced-but-never-called
    # self.send without dataflow analysis.
    ("R2-send-referenced-not-called", False, variant("await self.send(", "_ = self.send\n    await other.send(")),
]

# Meta's F5 source, verbatim (kept out of CASES so its test can
# first assert the compiler classification it depends on).
F5_SOURCE = '''
async def _invoke(self, message):
    invoke_id = message.get("id")
    self._invokes[invoke_id] = None
    result = await loop.run_in_executor(None, self._run_command, message)
    if False:
        await self.send({"method": "link.result", "id": invoke_id, "result": result})
    await other.send({"method": "link.done", "id": invoke_id, "result": result})
    return result
'''


def _wrong_qualname():
    fn = make_invoke(BASE)
    fn.__qualname__ = "LinkSession._invoke_v2"
    return fn


def _wrong_module():
    fn = make_invoke(BASE)
    fn.__module__ = "musegadget.link_client_v2"
    return fn


SPECIAL_FAILS = [
    ("F31-wrong-qualname", _wrong_qualname),
    ("F32-wrong-module", _wrong_module),
]

# Meta's residual group, verbatim, minus the promoted R2. These
# are honest false passes of adjacency + walk-all: the markers
# exist in coupled form somewhere reachable, but the live path
# does not use them. Closing them needs dataflow reasoning,
# which is explicitly out of scope for the runtime verifier;
# they are strict expected-failures — if the verifier ever
# refuses one, the unexpected success of assert_fail fails this
# suite and the case must be promoted deliberately.
RESIDUAL_SOURCES = [
    ("R1-dead-nested-helper", '''
async def _invoke(self, message):
    invoke_id = message.get("id")
    self._invokes[invoke_id] = None
    result = await loop.run_in_executor(None, self._run_command, message)
    async def unused():
        await self.send({"method": "link.result", "id": invoke_id, "result": result})
    await other.send({"method": "link.done", "id": invoke_id, "result": result})
    return result
'''),
    ("R3-run-in-executor-referenced-not-called", variant("result = await loop.run_in_executor", "_ = loop.run_in_executor\n    result = await other.run_in_executor")),
    ("R4-unused-link-result-const", variant("await self.send({", '_ = "link.result"\n    await self.send({').replace('"link.result", "id"', '"link.done", "id"')),
]


def make_closure_residual():
    async def helper(self, message):
        await self.send({"method": "link.result"})

    async def _invoke(self, message):
        _ = helper
        invoke_id = message.get("id")
        self._invokes[invoke_id] = None
        result = await loop.run_in_executor(None, self._run_command, message)
        await other.send({"method": "link.done", "id": invoke_id, "result": result})
        return result

    _invoke.__qualname__ = "LinkSession._invoke"
    _invoke.__module__ = "musegadget.link_client"
    return _invoke


def _all_string_consts(fn):
    consts = set()
    for code in invoke_patch._function_code_objects(fn):
        consts.update(c for c in code.co_consts if isinstance(c, str))
    return consts


class MetaQ2CoreCasesTest(unittest.TestCase):
    def test_invoke_shape_cases(self):
        for case_id, expected, source in CASES:
            with self.subTest(case_id=case_id):
                fn = make_invoke(source)
                if expected:
                    assert_pass(fn)
                else:
                    assert_fail(fn)

    def test_invoke_shape_special_fails(self):
        for case_id, factory in SPECIAL_FAILS:
            with self.subTest(case_id=case_id):
                assert_fail(factory())

    def test_F5_link_result_dead_branch(self):
        # Classification, per Meta's note and elem's adjudication:
        # F5 is a core FAIL case IFF the running interpreter's
        # compiler eliminates the `if False:` branch. Measured:
        # 3.12 (host) eliminates it; 3.11 (CI + device Chaquopy)
        # keeps it — consts then include "link.result", the
        # verifier accepts the dead-branch shape, and F5 is a
        # RESIDUAL on the interpreter that actually ships. This
        # test asserts the behavior the local compile implies,
        # so both interpreters run green with the classification
        # stated, never silently flipped.
        fn = make_invoke(F5_SOURCE)
        if "link.result" in _all_string_consts(fn):
            # Dead branch survived compilation (3.11): residual.
            assert_pass(fn)
        else:
            # Dead branch eliminated (3.12): core fail.
            assert_fail(fn)


class MetaQ2ResidualTest(unittest.TestCase):
    """Strict expected-failures: assert_fail must FAIL (the
    verifier currently accepts these shapes). An unexpected
    success fails the suite — promotion must be deliberate."""

    @unittest.expectedFailure
    def test_R1_dead_nested_helper(self):
        assert_fail(make_invoke(dict(RESIDUAL_SOURCES)["R1-dead-nested-helper"]))

    @unittest.expectedFailure
    def test_R3_run_in_executor_referenced_not_called(self):
        assert_fail(make_invoke(dict(RESIDUAL_SOURCES)["R3-run-in-executor-referenced-not-called"]))

    @unittest.expectedFailure
    def test_R4_unused_link_result_const(self):
        assert_fail(make_invoke(dict(RESIDUAL_SOURCES)["R4-unused-link-result-const"]))

    @unittest.expectedFailure
    def test_closure_residual(self):
        assert_fail(make_closure_residual())


# -- the guard against over-tightening: the real pin ---------------


def _all_code_objects(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _all_code_objects(const)


def _pinned_invoke_function():
    """The real pinned LinkSession._invoke as a function object
    (compiled from the vendored source; the module is not
    imported, so no SDK runtime deps are needed)."""
    path = os.path.join(
        LAUNCHER_DIR, "sdk", "linux", "src", "musegadget", "link_client.py"
    )
    with open(path, encoding="utf-8") as fh:
        module_code = compile(fh.read(), path, "exec")
    for code in _all_code_objects(module_code):
        if getattr(code, "co_qualname", "") == "LinkSession._invoke":
            return types.FunctionType(
                code, {"__name__": "musegadget.link_client"}
            )
    raise AssertionError("LinkSession._invoke not found in pinned source")


class PinnedShapeGuardTest(unittest.TestCase):
    def setUp(self):
        self._saved_original = invoke_patch._original_invoke
        invoke_patch._original_invoke = None

    def tearDown(self):
        invoke_patch._original_invoke = self._saved_original

    def test_real_pinned_invoke_passes_tightened_verifier(self):
        verify(_pinned_invoke_function())

    def test_install_patches_real_pinned_invoke(self):
        cls = type("LinkSession", (), {"_invoke": _pinned_invoke_function()})
        module = types.SimpleNamespace(LinkSession=cls)
        invoke_patch.install(module)
        self.assertIs(cls._invoke, invoke_patch._invoke_with_correlation)


if __name__ == "__main__":
    unittest.main()
