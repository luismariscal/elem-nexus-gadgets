"""FIX-PASS-008 regression tests (LAUNCHER-010), updated for
FIX-PASS-010 (LAUNCHER-012, META-BRIDGE-018 Q4/Q2).

Root cause covered: the shipped APK packs every Python module as
.pyc inside Chaquopy .imy archives, so on device
inspect.getsource(LinkSession._invoke) raises and install()
propagated — the session refused to start although the pinned
shape was intact. Locally the .py sources are plain files, which
is why the whole suite passed while the device failed.

FIX-PASS-008 gave install() a code-object fallback used only when
the source was unavailable. FIX-PASS-010 supersedes that order:
runtime verification is BYTECODE-ONLY — install() always runs
verify_invoke_shape_code (now with instruction adjacency and
structural identity checks) and never consults the source check,
which survives only as the test-time pin-provenance check
(test_fix_pass_002.py). Accordingly:

- verify_invoke_shape_code accepts the REAL pinned _invoke
  function (built from the vendored SDK source compiled in-tree).
- install() verifies an archive-style function (exec-compiled
  under a nonexistent filename, source unretrievable) via the
  code check, patches it, and raises when a marker is missing
  from the bytecode.
- Even when the source IS retrievable, install() never calls the
  source check; a drifted invoke raises from the CODE check.
- service.start() emits one label-only ElemStart line per failed
  step (step label + exception class name, NEVER the exception
  message) and "ElemStart: steps_ok=true" when all steps succeed.
"""

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import inspect
import io
import os
import shutil
import tempfile
import threading
import types
import unittest
from unittest import mock

from _bootstrap import LAUNCHER_DIR

from elemlaunch import invoke_patch, pairing, service


# -- helpers ---------------------------------------------------------------


def _all_code_objects(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from _all_code_objects(const)


def _pinned_invoke_code():
    """The real pinned LinkSession._invoke, as a code object."""
    path = os.path.join(
        LAUNCHER_DIR, "sdk", "linux", "src", "musegadget", "link_client.py"
    )
    with open(path, encoding="utf-8") as fh:
        module_code = compile(fh.read(), path, "exec")
    for code in _all_code_objects(module_code):
        if getattr(code, "co_qualname", "") == "LinkSession._invoke":
            return code
    raise AssertionError("LinkSession._invoke not found in pinned source")


def _pinned_invoke_function():
    """The real pinned LinkSession._invoke, as a function object
    carrying the pinned __module__/__qualname__ — built from the
    compiled code object, so the vendored module itself is never
    imported and no SDK runtime deps are needed."""
    return types.FunctionType(
        _pinned_invoke_code(), {"__name__": "musegadget.link_client"}
    )


# The pinned _invoke shape, as a class definition. Compiled under
# a nonexistent filename it stands in for the on-device case: a
# real function with a real code object whose source text CANNOT
# be retrieved (archive-loaded bytecode). The exec namespace names
# the pinned module, so the function's __module__/__qualname__
# match the real method's (FIX-PASS-010 structural checks).
_ARCHIVE_FILENAME = "/nonexistent-chaquopy-archive/app.imy/musegadget/link_client.py"

_GOOD_INVOKE_SOURCE = '''
import asyncio

class LinkSession:
    async def _invoke(self, message):
        invoke_id = message.get("id")
        command = message.get("command") or ""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        timeout_ms = message.get("timeout_ms") or None
        if not invoke_id:
            return
        async with self._invokes:
            result = await asyncio.get_running_loop().run_in_executor(
                None, self._run_command, command, params, timeout_ms,
            )
        await self.send({"method": "link.result", "id": invoke_id, **result})
'''

# Same shape, but "send" and "link.result" live ONLY inside a
# nested function's code object — proves the verifier recurses
# into co_consts instead of reading just the outer function.
_NESTED_INVOKE_SOURCE = '''
import asyncio

class LinkSession:
    async def _invoke(self, message):
        invoke_id = message.get("id")
        command = message.get("command") or ""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        timeout_ms = message.get("timeout_ms") or None
        if not invoke_id:
            return
        async def _deliver(result):
            await self.send({"method": "link.result", "id": invoke_id, **result})
        async with self._invokes:
            result = await asyncio.get_running_loop().run_in_executor(
                None, self._run_command, command, params, timeout_ms,
            )
        await _deliver(result)
'''


def _archive_module(source_text):
    """A fake link_client module whose LinkSession._invoke has a
    correct (or deliberately drifted) code object but NO
    retrievable source."""
    code = compile(source_text, _ARCHIVE_FILENAME, "exec")
    namespace = {"__name__": "musegadget.link_client"}
    exec(code, namespace)
    return types.SimpleNamespace(LinkSession=namespace["LinkSession"])


class _CallSpy:
    """Records calls while delegating to the real function."""

    def __init__(self, fn):
        self.fn = fn
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        return self.fn(*args, **kwargs)


class _InvokePatchCase(unittest.TestCase):
    def setUp(self):
        self._saved_original = invoke_patch._original_invoke
        invoke_patch._original_invoke = None
        self._saved_source_check = invoke_patch.verify_invoke_shape
        self._saved_code_check = invoke_patch.verify_invoke_shape_code

    def tearDown(self):
        invoke_patch._original_invoke = self._saved_original
        invoke_patch.verify_invoke_shape = self._saved_source_check
        invoke_patch.verify_invoke_shape_code = self._saved_code_check


# -- verify_invoke_shape_code against the real pin -------------------------


class VerifyInvokeShapeCodeTest(_InvokePatchCase):
    def test_real_pinned_invoke_passes(self):
        # Raises (failing this test) if the pin's _invoke drifted.
        invoke_patch.verify_invoke_shape_code(_pinned_invoke_function())

    def test_nested_code_objects_are_walked(self):
        module = _archive_module(_NESTED_INVOKE_SOURCE)
        invoke_patch.verify_invoke_shape_code(module.LinkSession._invoke)


# -- install(): the bytecode check is the only runtime authority -----------


class InstallBytecodeOnlyTest(_InvokePatchCase):
    def test_archive_invoke_is_unverifiable_by_source(self):
        # Precondition documenting WHY the runtime cannot use the
        # source check on device: getsource really raises for the
        # archive-style function.
        module = _archive_module(_GOOD_INVOKE_SOURCE)
        with self.assertRaises((TypeError, OSError)):
            inspect.getsource(module.LinkSession._invoke)

    def test_install_uses_code_check_and_patches(self):
        module = _archive_module(_GOOD_INVOKE_SOURCE)
        source_spy = _CallSpy(self._saved_source_check)
        code_spy = _CallSpy(self._saved_code_check)
        invoke_patch.verify_invoke_shape = source_spy
        invoke_patch.verify_invoke_shape_code = code_spy
        invoke_patch.install(module)
        self.assertIs(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )
        self.assertEqual(source_spy.calls, [])
        self.assertEqual(len(code_spy.calls), 1)

    def test_rejects_missing_run_in_executor(self):
        drifted = _GOOD_INVOKE_SOURCE.replace("run_in_executor", "run_in_thread")
        module = _archive_module(drifted)
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)
        self.assertIsNot(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )

    def test_rejects_missing_link_result_const(self):
        drifted = _GOOD_INVOKE_SOURCE.replace('"link.result"', '"link.done"')
        module = _archive_module(drifted)
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)
        self.assertIsNot(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )

    def test_rejects_missing_id_const(self):
        drifted = _GOOD_INVOKE_SOURCE.replace(
            'message.get("id")', 'message.get("name")'
        )
        module = _archive_module(drifted)
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)
        self.assertIsNot(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )

    def test_without_code_object_raises(self):
        # A callable with no __code__ (a builtin) cannot be
        # verified at all: install must refuse, never skip
        # verification.
        cls = type("BuiltinInvokeSession", (), {"_invoke": len})
        module = types.SimpleNamespace(LinkSession=cls)
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)


# -- source availability no longer matters at runtime -----------------------


class _SourcedFakeLinkSession:
    async def _invoke(self, message):
        invoke_id = message.get("id")
        command = message.get("command") or ""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        timeout_ms = message.get("timeout_ms") or None
        if not invoke_id:
            return
        async with self._invokes:
            result = await asyncio.get_running_loop().run_in_executor(
                None, self._run_command, command, params, timeout_ms,
            )
        await self.send({"method": "link.result", "id": invoke_id, **result})


class _SourcedDriftedLinkSession:
    async def _invoke(self, message):
        # Source retrievable (defined in this file) but drifted:
        # none of the structural markers are present.
        return None


# FIX-PASS-010: these fakes' source IS retrievable (they live in
# this file), which is exactly the precondition for proving the
# runtime ignores it. They also declare the pinned identity, like
# the real method.
for _cls in (_SourcedFakeLinkSession, _SourcedDriftedLinkSession):
    _cls._invoke.__module__ = "musegadget.link_client"
    _cls._invoke.__qualname__ = "LinkSession._invoke"
del _cls


class InstallRuntimeAuthorityTest(_InvokePatchCase):
    def test_retrievable_source_is_still_verified_by_code_only(self):
        # Precondition: the source really is retrievable here.
        self.assertIn(
            'message.get("id")',
            inspect.getsource(_SourcedFakeLinkSession._invoke),
        )
        module = types.SimpleNamespace(LinkSession=_SourcedFakeLinkSession)
        source_spy = _CallSpy(self._saved_source_check)
        code_spy = _CallSpy(self._saved_code_check)
        invoke_patch.verify_invoke_shape = source_spy
        invoke_patch.verify_invoke_shape_code = code_spy
        invoke_patch.install(module)
        self.assertIs(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )
        # The FIX-PASS-010 authority: bytecode ran, source did not.
        self.assertEqual(source_spy.calls, [])
        self.assertEqual(len(code_spy.calls), 1)

    def test_drifted_invoke_raises_from_code_check(self):
        module = types.SimpleNamespace(LinkSession=_SourcedDriftedLinkSession)
        source_spy = _CallSpy(self._saved_source_check)
        code_spy = _CallSpy(self._saved_code_check)
        invoke_patch.verify_invoke_shape = source_spy
        invoke_patch.verify_invoke_shape_code = code_spy
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)
        self.assertEqual(source_spy.calls, [])
        self.assertEqual(len(code_spy.calls), 1)
        self.assertIsNot(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )


# -- service.start() step diagnostics ---------------------------------------


class _FakeThread:
    def __init__(self, *args, **kwargs):
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return True


class ServiceStartDiagTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self._tmp, "musegadget")
        os.makedirs(self.state_dir)
        self._saved_install = invoke_patch.install
        self._saved_cleanup = pairing.cleanup_staging
        self._saved_thread = service._thread
        self._saved_generation = service._generation

    def tearDown(self):
        invoke_patch.install = self._saved_install
        pairing.cleanup_staging = self._saved_cleanup
        service._thread = self._saved_thread
        service._generation = self._saved_generation
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_failed_step_emits_label_and_class_only(self):
        secret = "SENTINEL-do-not-log-this-message"

        def boom(state_dir):
            raise ValueError(secret)

        pairing.cleanup_staging = boom
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(ValueError):
                service.start(self.state_dir, bridge=None)
        out = stderr.getvalue()
        self.assertIn("ElemStart: step=cleanup_staging exc=ValueError", out)
        self.assertNotIn(secret, out)
        self.assertNotIn("steps_ok", out)

    def test_failed_invoke_patch_step_is_labeled(self):
        secret = "SENTINEL-drift-detail"

        def boom(module=None):
            raise RuntimeError(secret)

        invoke_patch.install = boom
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(RuntimeError):
                service.start(self.state_dir, bridge=None)
        out = stderr.getvalue()
        self.assertIn("ElemStart: step=invoke_patch exc=RuntimeError", out)
        self.assertNotIn(secret, out)
        self.assertNotIn("steps_ok", out)

    def test_successful_steps_emit_steps_ok(self):
        invoke_patch.install = lambda module=None: None
        stderr = io.StringIO()
        with mock.patch.object(threading, "Thread", _FakeThread):
            with contextlib.redirect_stderr(stderr):
                service.start(self.state_dir, bridge=None)
        out = stderr.getvalue()
        self.assertIn("ElemStart: steps_ok=true", out)
        self.assertNotIn("ElemStart: step=", out)


if __name__ == "__main__":
    unittest.main()
