"""FIX-PASS-010 regression tests (LAUNCHER-012, META-BRIDGE-018).

- Amendment 1: runtime invoke verification is bytecode-only and
  strengthened — instruction adjacency (dis) for the coupled
  markers, structural identity checks (qualname / module /
  coroutine / signature), and a walk that also reaches code
  objects in __defaults__, __kwdefaults__ and __closure__ cells.
  The mutation tests below each break exactly ONE property the
  old presence-only check (FIX-PASS-008) could not see, or one
  structural property, and must be refused.
  (The source-marker check survives as the pin-provenance test in
  test_fix_pass_002.py — InvokePatchShapeTest — run against the
  vendored SDK source on disk; it is not duplicated here.)
- Amendment 2: the pwd stub's lookups raise KeyError (not
  NotImplementedError), emit one label-only ElemShim diag line,
  and the stub provides struct_passwd. Importing the executor
  under the stub never triggers a lookup.
- Amendment 3: a _run() prologue failure in the identity phase is
  labeled step=run_identity (the imports/construct phases are
  covered in test_fix_pass_009.py).
- Amendment 4: the ElemLink reconnecting line carries
  elapsed_bucket, computed from when the reconnecting EPISODE was
  entered; an intervening offline cycle does not reset the clock,
  a connected cycle does.
- Amendment 5: a successful prologue emits exactly one
  "ElemStart: sdk_token_present=true|false" line (PM-04
  observability; no behavior change).
"""

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

from _bootstrap import LAUNCHER_DIR

from elemlaunch import events, invoke_patch, platform_shims, service


# -- helpers ---------------------------------------------------------------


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


_FAKE_FILENAME = "/nonexistent-chaquopy-archive/app.imy/musegadget/link_client.py"

_GOOD_CLASS_SOURCE = '''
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


def _exec_module(source_text):
    """Exec a class definition as if it were musegadget.link_client
    (archive filename: no retrievable source, like the device)."""
    code = compile(source_text, _FAKE_FILENAME, "exec")
    namespace = {"__name__": "musegadget.link_client"}
    exec(code, namespace)
    return types.SimpleNamespace(LinkSession=namespace["LinkSession"])


def _mutant(source_text, class_name="LinkSession"):
    code = compile(source_text, _FAKE_FILENAME, "exec")
    namespace = {"__name__": "musegadget.link_client"}
    exec(code, namespace)
    return namespace[class_name]._invoke


# -- Amendment 1: adjacency + structural verification ------------------------


class AdjacencyMutationTest(unittest.TestCase):
    def setUp(self):
        self._saved_original = invoke_patch._original_invoke
        invoke_patch._original_invoke = None

    def tearDown(self):
        invoke_patch._original_invoke = self._saved_original

    def test_real_pinned_invoke_passes(self):
        invoke_patch.verify_invoke_shape_code(_pinned_invoke_function())

    def test_install_patches_real_pinned_invoke(self):
        cls = type("LinkSession", (), {"_invoke": _pinned_invoke_function()})
        module = types.SimpleNamespace(LinkSession=cls)
        invoke_patch.install(module)
        self.assertIs(cls._invoke, invoke_patch._invoke_with_correlation)

    def test_decoupled_get_id_is_refused(self):
        # (a) "get" and "id" are both present in the bytecode, but
        # the "id" lookup is on a DIFFERENT receiver — the old
        # presence-only check passed this; adjacency must not.
        source = _GOOD_CLASS_SOURCE.replace(
            'invoke_id = message.get("id")',
            'table = {"id": "seed"}\n        invoke_id = table.get("id")',
        )
        fn = _mutant(source)
        # Precondition: the presence layer alone would pass.
        consts, names = set(), set()
        for code in invoke_patch._function_code_objects(fn):
            consts.update(c for c in code.co_consts if isinstance(c, str))
            names.update(code.co_names)
        self.assertIn("id", consts)
        self.assertIn("get", names)
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn('message.get("id")', str(ctx.exception))

    def test_send_on_non_self_object_is_refused(self):
        # (b) "send" is loaded, but on a relay object, not on self.
        source = _GOOD_CLASS_SOURCE.replace(
            'await self.send({"method": "link.result", "id": invoke_id, **result})',
            'relay = self\n'
            '        await relay.send({"method": "link.result", "id": invoke_id, **result})',
        )
        fn = _mutant(source)
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn("self.send", str(ctx.exception))

    def test_wrong_qualname_is_refused(self):
        # (c) Identical body, wrong class name.
        source = _GOOD_CLASS_SOURCE.replace(
            "class LinkSession:", "class Session:"
        )
        fn = _mutant(source, class_name="Session")
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn("__qualname__", str(ctx.exception))

    def test_non_coroutine_namesake_is_refused(self):
        # (d) Same markers and adjacency, but a plain def.
        source = '''
import asyncio

class LinkSession:
    def _invoke(self, message):
        invoke_id = message.get("id")
        command = message.get("command") or ""
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        timeout_ms = message.get("timeout_ms") or None
        if not invoke_id:
            return
        with self._invokes:
            result = asyncio.get_event_loop().run_in_executor(
                None, self._run_command, command, params, timeout_ms,
            )
        self.send({"method": "link.result", "id": invoke_id, **result})
'''
        fn = _mutant(source)
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn("not a coroutine function", str(ctx.exception))

    def test_wrong_arg_names_are_refused(self):
        # (e) The parameter is renamed; a local alias restores the
        # name, so adjacency and presence all pass — only the
        # signature check can catch this.
        source = _GOOD_CLASS_SOURCE.replace(
            "async def _invoke(self, message):",
            "async def _invoke(self, msg):\n        message = msg",
        )
        fn = _mutant(source)
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn("parameters are not (self, message)", str(ctx.exception))

    def test_wrong_module_is_refused(self):
        code = compile(_GOOD_CLASS_SOURCE, _FAKE_FILENAME, "exec")
        namespace = {"__name__": "some.other.module"}
        exec(code, namespace)
        fn = namespace["LinkSession"]._invoke
        with self.assertRaises(RuntimeError) as ctx:
            invoke_patch.verify_invoke_shape_code(fn)
        self.assertIn("__module__", str(ctx.exception))

    def test_runtime_module_does_not_import_inspect(self):
        # FIX-PASS-010: the runtime verifier must not depend on
        # source retrieval machinery at all.
        self.assertFalse(hasattr(invoke_patch, "inspect"))
        self.assertTrue(hasattr(invoke_patch, "dis"))


class CodeObjectReachabilityTest(unittest.TestCase):
    """META-BRIDGE-018 recursion caveat, closed: the walk reaches
    code objects held in __defaults__, __kwdefaults__ and
    __closure__ cells, not only nested co_consts."""

    def _walked_consts(self, fn):
        consts = set()
        for code in invoke_patch._function_code_objects(fn):
            consts.update(c for c in code.co_consts if isinstance(c, str))
        return consts

    def test_defaults_kwdefaults_and_closure_are_walked(self):
        namespace = {}
        exec(
            textwrap.dedent(
                """
                def _helper():
                    return "link.result"

                async def _via_defaults(self, message, _h=_helper):
                    return _h

                async def _via_kwdefaults(self, message, *, _h=_helper):
                    return _h

                def _factory():
                    def _helper():
                        return "link.result"

                    async def _via_closure(self, message):
                        return _helper
                    return _via_closure

                _via_closure = _factory()
                """
            ),
            namespace,
        )
        for name in ("_via_defaults", "_via_kwdefaults", "_via_closure"):
            with self.subTest(fn=name):
                self.assertIn("link.result", self._walked_consts(namespace[name]))


# -- Amendment 2: pwd stub semantics -----------------------------------------


class _BlockName:
    """meta_path finder that makes one module unimportable."""

    def __init__(self, name):
        self._name = name

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self._name:
            raise ImportError(f"No module named '{fullname}'")
        return None


class PwdStubSemanticsTest(unittest.TestCase):
    def setUp(self):
        self._saved_pwd = sys.modules.get("pwd")
        sys.modules.pop("pwd", None)
        blocker = _BlockName("pwd")
        sys.meta_path.insert(0, blocker)
        try:
            platform_shims.install_all()
        finally:
            sys.meta_path.remove(blocker)
        self.stub = sys.modules["pwd"]

    def tearDown(self):
        if self._saved_pwd is not None:
            sys.modules["pwd"] = self._saved_pwd
        else:
            sys.modules.pop("pwd", None)

    def test_lookups_raise_keyerror_with_label_only_diag(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(KeyError):
                self.stub.getpwnam("SENTINEL-lookup-name")
            with self.assertRaises(KeyError):
                self.stub.getpwuid(987654)
        # Exactly one fixed label line per lookup; the queried
        # name/uid never appears.
        self.assertEqual(
            stderr.getvalue().splitlines(),
            ["ElemShim: module=pwd lookup=miss"] * 2,
        )
        self.assertNotIn("SENTINEL", stderr.getvalue())
        self.assertNotIn("987654", stderr.getvalue())

    def test_stub_provides_struct_passwd(self):
        fields = (
            "pw_name", "pw_passwd", "pw_uid", "pw_gid",
            "pw_gecos", "pw_dir", "pw_shell",
        )
        self.assertEqual(self.stub.struct_passwd._fields, fields)
        entry = self.stub.struct_passwd("app", "x", 1, 2, "", "/data", "/bin/sh")
        self.assertIsInstance(entry, tuple)
        self.assertEqual(entry.pw_name, "app")
        self.assertEqual(entry[2], 1)

    def test_executor_import_never_triggers_a_lookup(self):
        # In a clean interpreter with pwd blocked: install the
        # shims (the service.start() order), import the vendored
        # executor, and prove no ElemShim line was emitted — the
        # import alone must not call either lookup.
        script = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname == "pwd":
                        raise ModuleNotFoundError("No module named 'pwd'")
                    return None

            sys.meta_path.insert(0, Blocker())
            sys.modules.pop("pwd", None)

            from elemlaunch import platform_shims

            platform_shims.install_all()
            import musegadget.executor

            print("IMPORT OK")
            """
        )
        with tempfile.NamedTemporaryFile(
            "w", suffix=".py", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(script)
            script_path = fh.name
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [
                os.path.join(LAUNCHER_DIR, "sdk", "linux", "src"),
                os.path.join(LAUNCHER_DIR, "app", "src", "main", "python"),
                env.get("PYTHONPATH", ""),
            ]
        )
        try:
            proc = subprocess.run(
                [sys.executable, script_path],
                capture_output=True,
                text=True,
                env=env,
                timeout=120,
            )
        finally:
            os.unlink(script_path)
        self.assertEqual(
            proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        self.assertIn("IMPORT OK", proc.stdout)
        self.assertNotIn("ElemShim", proc.stderr)


# -- Amendments 3 + 5: prologue phase labels, sdk_token line -----------------


class _FakeBridge:
    def __init__(self):
        self.states = []

    def notifySessionState(self, state):
        self.states.append(state)


def _fake_service_module():
    """A stand-in musegadget.service (mirrors test_fix_pass_009)."""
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


class ProloguePhaseLabelsTest(unittest.TestCase):
    def setUp(self):
        from elemlaunch import env

        self._tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self._tmp, "musegadget")
        env.setup(self.state_dir)
        self.bridge = _FakeBridge()
        self._saved_service = service._service

    def tearDown(self):
        service._service = self._saved_service
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_identity_failure_is_labeled_run_identity(self):
        secret = "SENTINEL-identity-detail"
        fake_identity = types.ModuleType("musegadget.identity")

        def boom():
            raise RuntimeError(secret)

        fake_identity.load_or_create = boom
        fake = _fake_service_module()
        # `from musegadget import identity` resolves through the
        # package attribute when the real submodule was already
        # imported, so patch both the sys.modules entry and the
        # package attribute.
        import musegadget

        with mock.patch.dict(
            sys.modules,
            {"musegadget.service": fake, "musegadget.identity": fake_identity},
        ), mock.patch.object(
            musegadget, "identity", fake_identity, create=True
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = service._run(self.state_dir, self.bridge, 0)
        self.assertIsNone(result)
        out = stderr.getvalue()
        self.assertEqual(out.count("ElemStart: step=run_identity"), 1)
        self.assertIn("ElemStart: step=run_identity exc=RuntimeError", out)
        self.assertNotIn(secret, out)
        self.assertEqual(self.bridge.states, ["offline"])

    def test_sdk_token_present_line_reflects_config(self):
        from musegadget import config

        fake = _fake_service_module()
        with mock.patch.dict(sys.modules, {"musegadget.service": fake}):
            # No token anywhere: the line must say false.
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                out = service._run_prologue(self.state_dir, self.bridge, 0)
            self.assertIsNotNone(out)
            lines = [
                line for line in stderr.getvalue().splitlines()
                if "sdk_token_present" in line
            ]
            self.assertEqual(lines, ["ElemStart: sdk_token_present=false"])
            # A token from config: the line must say true. (The
            # token value itself is never emitted.)
            with mock.patch.object(config, "sdk_token", lambda: "tok-value"):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    out = service._run_prologue(self.state_dir, self.bridge, 0)
                self.assertIsNotNone(out)
                lines = [
                    line for line in stderr.getvalue().splitlines()
                    if "sdk_token_present" in line
                ]
                self.assertEqual(lines, ["ElemStart: sdk_token_present=true"])
                self.assertNotIn("tok-value", stderr.getvalue())


# -- Amendment 4: elapsed bucket ----------------------------------------------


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


class ElapsedBucketTest(unittest.TestCase):
    def test_bucket_boundaries(self):
        self.assertEqual(events._elapsed_bucket(0), "lt30s")
        self.assertEqual(events._elapsed_bucket(29.9), "lt30s")
        self.assertEqual(events._elapsed_bucket(30), "30to120s")
        self.assertEqual(events._elapsed_bucket(119.9), "30to120s")
        self.assertEqual(events._elapsed_bucket(120), "gt120s")
        self.assertEqual(events._elapsed_bucket(3600), "gt120s")

    def test_episode_clock_survives_offline_and_resets_on_connected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bridge = _FakeBridge()
        pump = events.EventPump(tmp, bridge)
        link = _FakeLinkService()
        unregistered = _FakeSession(registered=False)
        registered = _FakeSession(registered=True)
        clock = [0.0]

        def cycle(at, current):
            clock[0] = at
            link._current = current
            asyncio.run(pump._cycle(link))

        stderr = io.StringIO()
        with mock.patch("time.monotonic", lambda: clock[0]):
            with contextlib.redirect_stderr(stderr):
                cycle(0, None)            # offline (entry)
                cycle(1, unregistered)    # episode starts: fails=1, lt30s
                cycle(50, None)           # offline — clock keeps running
                cycle(100, unregistered)  # fails=2, elapsed 99 -> 30to120s
                cycle(150, registered)    # connected — episode ends
                cycle(151, unregistered)  # new episode: fails=1, lt30s
                cycle(160, None)          # offline
                cycle(400, unregistered)  # fails=2, elapsed 249 -> gt120s
        lines = [
            line for line in stderr.getvalue().splitlines()
            if line.startswith("ElemLink:")
        ]
        self.assertEqual(
            lines,
            [
                "ElemLink: state=offline",
                "ElemLink: state=reconnecting fails=1 elapsed_bucket=lt30s",
                "ElemLink: state=offline",
                "ElemLink: state=reconnecting fails=2 elapsed_bucket=30to120s",
                "ElemLink: state=connected",
                "ElemLink: state=reconnecting fails=1 elapsed_bucket=lt30s",
                "ElemLink: state=offline",
                "ElemLink: state=reconnecting fails=2 elapsed_bucket=gt120s",
            ],
        )


if __name__ == "__main__":
    unittest.main()
