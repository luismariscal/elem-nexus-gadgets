"""FIX-PASS-009 regression tests (LAUNCHER-011, PREMORTEM-001),
updated for FIX-PASS-010 (LAUNCHER-012, META-BRIDGE-018).

- PM-01: elemlaunch.platform_shims installs a pwd stub ONLY when
  the real module cannot be imported; the stub's surface is
  getpwnam/getpwuid/struct_passwd, and both lookups raise KeyError
  if called (FIX-PASS-010 semantics — originally
  NotImplementedError; see test_fix_pass_010.py for the diag-line
  and struct_passwd tests).
- PM-02: a _run() prologue failure emits exactly one label-only
  "ElemStart: step=<phase> exc=<Class>" line (never the exception
  message), notifies the bridge "offline", and returns instead of
  killing the thread with a bare traceback. FIX-PASS-010 split the
  single run_prologue label into run_imports / run_identity /
  run_construct.
- PM-03: the event pump emits one label-only "ElemLink:" line per
  link-outcome class change, with a consecutive-failure count and
  (FIX-PASS-010) an elapsed_bucket for the reconnecting class, at
  the same transition point that drives the bridge session-state
  notifications.
"""

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import io
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

from elemlaunch import compat, env, events, platform_shims, service


# -- PM-01: platform shims ---------------------------------------------------


class _BlockName:
    """meta_path finder that makes one module unimportable."""

    def __init__(self, name):
        self._name = name

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self._name:
            raise ImportError(f"No module named '{fullname}'")
        return None


class PlatformShimsTest(unittest.TestCase):
    def setUp(self):
        self._saved_pwd = sys.modules.get("pwd")

    def tearDown(self):
        if self._saved_pwd is not None:
            sys.modules["pwd"] = self._saved_pwd

    def test_real_module_left_untouched(self):
        import pwd

        platform_shims.install_all()
        self.assertIs(sys.modules["pwd"], pwd)
        self.assertFalse(hasattr(sys.modules["pwd"], "__elem_shim__"))

    def test_present_module_is_never_replaced(self):
        sentinel = types.ModuleType("pwd")
        sys.modules["pwd"] = sentinel
        platform_shims.install_all()
        self.assertIs(sys.modules["pwd"], sentinel)

    def test_stub_installed_only_when_real_import_fails(self):
        sys.modules.pop("pwd", None)
        blocker = _BlockName("pwd")
        sys.meta_path.insert(0, blocker)
        try:
            platform_shims.install_all()
        finally:
            sys.meta_path.remove(blocker)
        stub = sys.modules["pwd"]
        self.assertTrue(getattr(stub, "__elem_shim__", False))
        # Exactly the surface executor.py references — nothing more
        # is promised, and both lookups fail honestly if called:
        # KeyError, the truthful "no such entry" (FIX-PASS-010).
        with self.assertRaises(KeyError):
            stub.getpwnam("app")
        with self.assertRaises(KeyError):
            stub.getpwuid(0)
        # Idempotent: a second install leaves the same stub in place.
        platform_shims.install_all()
        self.assertIs(sys.modules["pwd"], stub)


# -- PM-02: _run prologue failure reporting -----------------------------------


class _FakeBridge:
    def __init__(self):
        self.states = []

    def notifySessionState(self, state):
        self.states.append(state)


def _fake_service_module():
    """A stand-in musegadget.service so the prologue can proceed
    past the import on hosts without the SDK's crypto deps."""
    module = types.ModuleType("musegadget.service")
    module.COMMAND_SPECS = {}

    class _Service:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run(self):
            return None

        def stop(self):
            pass

    module.Service = _Service
    return module


class RunPrologueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self._tmp, "musegadget")
        env.setup(self.state_dir)
        self.bridge = _FakeBridge()
        self._saved_service = service._service

    def tearDown(self):
        service._service = self._saved_service
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_import_failure_is_labeled_and_notified(self):
        # The device case (PM-01's shape): the executor import
        # itself raises ImportError inside the prologue's imports
        # phase (FIX-PASS-010 label: run_imports).
        with mock.patch.dict(sys.modules, {"musegadget.executor": None}):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = service._run(self.state_dir, self.bridge, 0)
        self.assertIsNone(result)  # returned; the thread exits quietly
        out = stderr.getvalue()
        self.assertEqual(out.count("ElemStart: step=run_imports"), 1)
        # A halted import reports the ImportError family (the exact
        # subclass — ImportError vs ModuleNotFoundError — depends on
        # how the import was blocked; both name the same class of
        # failure, which is all the label promises).
        self.assertRegex(
            out, r"ElemStart: step=run_imports exc=(ModuleNotFoundError|ImportError)"
        )
        self.assertEqual(self.bridge.states, ["offline"])

    def test_construction_failure_is_labeled_and_notified(self):
        secret = "SENTINEL-prologue-detail"

        def boom(account, bridge=None):
            raise RuntimeError(secret)

        fake = _fake_service_module()
        with mock.patch.dict(sys.modules, {"musegadget.service": fake}):
            with mock.patch.object(compat, "ElemExecutor", boom):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    service._run(self.state_dir, self.bridge, 0)
        out = stderr.getvalue()
        self.assertEqual(out.count("ElemStart: step=run_construct"), 1)
        self.assertIn("ElemStart: step=run_construct exc=RuntimeError", out)
        self.assertNotIn(secret, out)
        self.assertEqual(self.bridge.states, ["offline"])

    def test_prologue_success_returns_service_and_pump(self):
        fake = _fake_service_module()
        with mock.patch.dict(sys.modules, {"musegadget.service": fake}):
            out = service._run_prologue(self.state_dir, self.bridge, 0)
        self.assertIsNotNone(out)
        svc, pump = out
        self.assertIsInstance(svc, fake.Service)
        self.assertIsInstance(pump, events.EventPump)
        self.assertIs(service._service, svc)
        self.assertEqual(self.bridge.states, [])

    def test_run_success_path_emits_no_prologue_line(self):
        fake = _fake_service_module()
        with mock.patch.dict(sys.modules, {"musegadget.service": fake}):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                service._run(self.state_dir, self.bridge, service._generation)
        out = stderr.getvalue()
        # No prologue phase failed, so none of the three
        # FIX-PASS-010 phase labels may appear.
        self.assertNotIn("ElemStart: step=run_", out)
        # The step-9 finally still reports the finished run offline.
        self.assertIn("offline", self.bridge.states)


# -- PM-03: link outcome diagnostics ------------------------------------------


class _FakeSession:
    def __init__(self, registered):
        self.registered_at = 1.0 if registered else None
        self._handle = lambda message: None
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


class _FakeLinkService:
    def __init__(self):
        self._current = None


class LinkStateDiagTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.bridge = _FakeBridge()
        self.pump = events.EventPump(self._tmp, self.bridge)
        self.link = _FakeLinkService()
        self.unregistered = _FakeSession(registered=False)
        self.registered = _FakeSession(registered=True)

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _cycle(self, current):
        self.link._current = current
        asyncio.run(self.pump._cycle(self.link))

    def test_class_changes_emit_labeled_lines_with_fail_counts(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self._cycle(None)             # offline (entry)
            self._cycle(self.unregistered)  # reconnecting, fails=1
            self._cycle(self.unregistered)  # still reconnecting: silent
            self._cycle(None)             # offline
            self._cycle(self.unregistered)  # reconnecting, fails=3
            self._cycle(self.registered)    # connected: count resets
            self._cycle(self.unregistered)  # reconnecting, fails=1 again
        lines = [
            line for line in stderr.getvalue().splitlines()
            if line.startswith("ElemLink:")
        ]
        # FIX-PASS-010: reconnecting lines also carry the elapsed
        # bucket; these cycles run in milliseconds, so every
        # episode here is lt30s.
        self.assertEqual(
            lines,
            [
                "ElemLink: state=offline",
                "ElemLink: state=reconnecting fails=1 elapsed_bucket=lt30s",
                "ElemLink: state=offline",
                "ElemLink: state=reconnecting fails=3 elapsed_bucket=lt30s",
                "ElemLink: state=connected",
                "ElemLink: state=reconnecting fails=1 elapsed_bucket=lt30s",
            ],
        )
        # The bridge notifications ride the exact same transitions.
        self.assertEqual(
            self.bridge.states,
            [
                "offline",
                "reconnecting",
                "offline",
                "reconnecting",
                "connected",
                "reconnecting",
            ],
        )

    def test_emit_link_state_rejects_unknown_labels(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            events._emit_link_state("bogus-state", 3)
            events._emit_link_state("connected", 0)
        self.assertEqual(stderr.getvalue(), "ElemLink: state=connected\n")


if __name__ == "__main__":
    unittest.main()
