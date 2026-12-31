"""Packaging-parity tests (FIX-PASS-009; PREMORTEM-001 section b).

Both device-only failures so far — inspect.getsource on
archive-loaded bytecode (LAUNCHER-009) and `import pwd` against
Chaquopy's stdlib (PM-01) — share one shape: the local tree is not
the shipped tree. These tests reproduce the shipped conditions
locally:

(3) Shipped-universe import rehearsal. A subprocess installs a
    meta_path blocker that raises ImportError for any module absent
    from shipped_modules.txt (the manifest generated from the 009
    APK's .imy namelists; interpreter builtins allowed, minus pwd /
    grp, which the shipped interpreter provably lacks). Under the
    blocker, importing musegadget.executor MUST fail with the pwd
    ImportError (the device condition, reproduced), and MUST
    succeed once elemlaunch.platform_shims.install_all() has run —
    exactly the order elemlaunch.service.start() uses. On the
    pre-fix tree the shimmed run fails (no platform_shims module);
    after fix pass 9 it passes.

(1) Sourceless-tree check. elemlaunch + musegadget are compiled
    into a temp tree as legacy-layout .pyc with NO .py files —
    the layout app.imy actually ships — and invoke_patch.install()
    must succeed against the real LinkSession imported from that
    tree (the FIX-PASS-008 code-object fallback, exercised in
    shipped form). Skipped with a stated reason when the host lacks
    the SDK's runtime deps (cryptography / websockets), which the
    real link_client imports at module level.
"""

import _bootstrap  # noqa: F401

import importlib.util
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from _bootstrap import LAUNCHER_DIR

_HERE = os.path.dirname(os.path.abspath(__file__))
_MANIFEST = os.path.join(_HERE, "shipped_modules.txt")
_SDK_SRC = os.path.join(LAUNCHER_DIR, "sdk", "linux", "src")
_OVERLAY = os.path.join(LAUNCHER_DIR, "app", "src", "main", "python")


def _manifest_modules():
    with open(_MANIFEST, encoding="utf-8") as fh:
        return {
            line.strip()
            for line in fh
            if line.strip() and not line.startswith("#")
        }


_REHEARSAL = textwrap.dedent(
    """
    import sys

    manifest_path, mode = sys.argv[1], sys.argv[2]
    with open(manifest_path, encoding="utf-8") as fh:
        MANIFEST = {
            line.strip()
            for line in fh
            if line.strip() and not line.startswith("#")
        }
    # Interpreter-compiled modules have no archive files. The host
    # statically links pwd/grp; the shipped Android interpreter does
    # not (PREMORTEM-001 PM-01), so they are denied explicitly.
    BUILTINS = set(sys.builtin_module_names) - {"pwd", "grp"}

    class ShippedUniverseBlocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname in MANIFEST or fullname in BUILTINS:
                return None
            # ModuleNotFoundError, not plain ImportError: that is
            # what a genuinely absent module raises, and stdlib
            # probes (e.g. subprocess's msvcrt check) catch exactly
            # that subclass.
            raise ModuleNotFoundError(
                "No module named %r (not in shipped manifest)" % fullname
            )

    sys.meta_path.insert(0, ShippedUniverseBlocker())

    if mode == "shimmed":
        from elemlaunch import platform_shims

        platform_shims.install_all()

    import musegadget.executor
    import elemlaunch.compat
    import elemlaunch.service

    print("REHEARSAL OK")
    """
)


def _run_rehearsal(mode: str) -> subprocess.CompletedProcess:
    with tempfile.NamedTemporaryFile(
        "w", suffix=".py", delete=False, encoding="utf-8"
    ) as fh:
        fh.write(_REHEARSAL)
        script = fh.name
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([_SDK_SRC, _OVERLAY])
    try:
        return subprocess.run(
            [sys.executable, script, _MANIFEST, mode],
            capture_output=True,
            text=True,
            env=env,
            timeout=180,
        )
    finally:
        os.unlink(script)


class ManifestSanityTest(unittest.TestCase):
    def test_manifest_excludes_pwd_and_grp(self):
        modules = _manifest_modules()
        self.assertNotIn("pwd", modules)
        self.assertNotIn("grp", modules)

    def test_manifest_covers_the_session_path(self):
        modules = _manifest_modules()
        for name in (
            "musegadget.executor",
            "musegadget.service",
            "musegadget.link_client",
            "elemlaunch.service",
            "elemlaunch.compat",
            "cryptography",
            "websockets",
        ):
            self.assertIn(name, modules)


class ShippedUniverseRehearsalTest(unittest.TestCase):
    def test_blocker_reproduces_the_device_pwd_failure(self):
        # Harness validity: WITHOUT the shims, the shipped-universe
        # blocker must reproduce PM-01 exactly — this run is
        # expected to fail, with the pwd ImportError, on any tree.
        proc = _run_rehearsal("raw")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("No module named 'pwd'", proc.stderr)

    def test_session_path_imports_cleanly_with_shims(self):
        # The fix-pass-009 assertion: with install_all() first (the
        # service.start() order), every session-path entry module
        # imports under shipped conditions. Fails on the pre-fix
        # tree, where elemlaunch.platform_shims does not exist.
        proc = _run_rehearsal("shimmed")
        self.assertEqual(
            proc.returncode,
            0,
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIn("REHEARSAL OK", proc.stdout)


class SourcelessInvokePatchTest(unittest.TestCase):
    """Task item (1): invoke_patch.install() against a .pyc-only
    tree — the getsource failure class, in shipped form. Since
    FIX-PASS-010 the runtime verifier is bytecode-only, so this
    exercises the same (only) verification path the device runs."""

    def setUp(self):
        missing = [
            name
            for name in ("cryptography", "websockets")
            if importlib.util.find_spec(name) is None
        ]
        if missing:
            self.skipTest(
                "host lacks SDK runtime deps needed to import the "
                f"real link_client: {', '.join(missing)}"
            )
        self._tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _build_sourceless_tree(self) -> str:
        tree = os.path.join(self._tmp, "tree")
        for src_root in (_OVERLAY, _SDK_SRC):
            for dirpath, _dirs, files in os.walk(src_root):
                for name in files:
                    if not name.endswith(".py"):
                        continue
                    src = os.path.join(dirpath, name)
                    rel = os.path.relpath(src, src_root)
                    dst = os.path.join(tree, rel[: -len(".py")] + ".pyc")
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    # dfile matters: without it the bytecode embeds
                    # the REAL source path as co_filename, and
                    # inspect.getsource would happily read the host
                    # tree through it — the device has no such file.
                    # Embed the (never created) .py path inside the
                    # temp tree instead, so the source is genuinely
                    # unretrievable, exactly as in the .imy archives.
                    py_compile.compile(
                        src,
                        cfile=dst,
                        dfile=os.path.join(tree, rel),
                        doraise=True,
                    )
        return tree

    def test_install_succeeds_from_sourceless_tree(self):
        tree = self._build_sourceless_tree()
        self.assertFalse(
            any(name.endswith(".py") for name in self._walk(tree)),
            "sourceless tree must contain no .py files",
        )
        script = textwrap.dedent(
            """
            import inspect
            import sys

            sys.path.insert(0, sys.argv[1])

            from elemlaunch import invoke_patch
            from musegadget import link_client

            try:
                inspect.getsource(link_client.LinkSession._invoke)
            except (TypeError, OSError):
                pass
            else:
                raise SystemExit("source unexpectedly retrievable")

            invoke_patch.install()
            assert (
                link_client.LinkSession._invoke
                is invoke_patch._invoke_with_correlation
            )
            print("SOURCELESS OK")
            """
        )
        with tempfile.NamedTemporaryFile(
            "w", suffix=".py", delete=False, encoding="utf-8"
        ) as fh:
            fh.write(script)
            script_path = fh.name
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [tree, env.get("PYTHONPATH", "")]
        )
        try:
            proc = subprocess.run(
                [sys.executable, script_path, tree],
                capture_output=True,
                text=True,
                env=env,
                timeout=180,
            )
        finally:
            os.unlink(script_path)
        self.assertEqual(
            proc.returncode,
            0,
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIn("SOURCELESS OK", proc.stdout)

    @staticmethod
    def _walk(tree):
        for dirpath, _dirs, files in os.walk(tree):
            yield from files


if __name__ == "__main__":
    unittest.main()
