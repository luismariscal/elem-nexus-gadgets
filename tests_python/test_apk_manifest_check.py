"""APK-content assertion tests (FIX-PASS-012; packaging-parity item 5).

The CI step added in this pass runs scripts/apk_manifest_check.py
against the built APK: the shipped module set must equal the
checked-in reviewed manifest exactly, and any addition or removal
fails the build. These tests exercise the assertion logic locally
against fabricated APKs (a zip of .imy zips + build.json, the same
shape collect() reads), so the logic is proven in the suite and
not only in CI.

The manifest under test here is a per-test fixture — the real
tests_python/shipped_modules.txt is the reviewed list and is never
regenerated or edited by any test.
"""

import _bootstrap  # noqa: F401

import importlib.util
import io
import json
import os
import tempfile
import unittest
import zipfile

from _bootstrap import LAUNCHER_DIR

_CHECK_PATH = os.path.join(LAUNCHER_DIR, "scripts", "apk_manifest_check.py")


def _load_check():
    spec = importlib.util.spec_from_file_location("apk_manifest_check", _CHECK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load_check()


def _imy(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name in entries:
            z.writestr(name, b"")
    return buf.getvalue()


def _write_apk(path, imy_entries, build_assets=()):
    with zipfile.ZipFile(path, "w") as apk:
        apk.writestr("assets/chaquopy/app.imy", _imy(imy_entries))
        apk.writestr(
            "assets/chaquopy/build.json",
            json.dumps({"assets": list(build_assets)}),
        )


def _write_manifest(path, modules):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# fixture manifest\n")
        for name in sorted(modules):
            fh.write(name + "\n")


_BASE_ENTRIES = ["elemlaunch/service.pyc", "elemlaunch/__init__.pyc", "mod_a.pyc"]
_BASE_MODULES = {"elemlaunch.service", "elemlaunch", "mod_a"}


class ApkManifestCheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp()
        self.apk = os.path.join(self._tmp, "fake.apk")
        self.manifest = os.path.join(self._tmp, "manifest.txt")

    def test_exact_match_passes(self):
        _write_apk(self.apk, _BASE_ENTRIES)
        _write_manifest(self.manifest, _BASE_MODULES)
        added, removed = check.diff_modules(self.apk, self.manifest)
        self.assertEqual(added, set())
        self.assertEqual(removed, set())
        self.assertEqual(check.main(["check", self.apk, self.manifest]), 0)

    def test_addition_fails_and_is_named(self):
        _write_apk(self.apk, _BASE_ENTRIES + ["surprise.pyc"])
        _write_manifest(self.manifest, _BASE_MODULES)
        added, removed = check.diff_modules(self.apk, self.manifest)
        self.assertEqual(added, {"surprise"})
        self.assertEqual(removed, set())
        self.assertEqual(check.main(["check", self.apk, self.manifest]), 1)

    def test_removal_fails_and_is_named(self):
        _write_apk(self.apk, _BASE_ENTRIES)
        _write_manifest(self.manifest, _BASE_MODULES | {"gone"})
        added, removed = check.diff_modules(self.apk, self.manifest)
        self.assertEqual(added, set())
        self.assertEqual(removed, {"gone"})
        self.assertEqual(check.main(["check", self.apk, self.manifest]), 1)

    def test_bootstrap_native_modules_count(self):
        # The check uses the generator's collect(): a bootstrap-
        # native .so in build.json is a shipped module too.
        _write_apk(
            self.apk,
            _BASE_ENTRIES,
            build_assets=[
                "bootstrap-native/arm64-v8a/"
                "_socket.cpython-311-aarch64-linux-android.so"
            ],
        )
        _write_manifest(self.manifest, _BASE_MODULES | {"_socket"})
        added, removed = check.diff_modules(self.apk, self.manifest)
        self.assertEqual(added, set())
        self.assertEqual(removed, set())

    def test_check_never_writes_the_manifest(self):
        _write_apk(self.apk, _BASE_ENTRIES + ["surprise.pyc"])
        _write_manifest(self.manifest, _BASE_MODULES)
        with open(self.manifest, "rb") as fh:
            before = fh.read()
        check.main(["check", self.apk, self.manifest])
        with open(self.manifest, "rb") as fh:
            self.assertEqual(fh.read(), before)


if __name__ == "__main__":
    unittest.main()
