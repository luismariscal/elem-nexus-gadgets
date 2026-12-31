"""FIX-PASS-003 regression tests (META-BRIDGE-015 items 2, 5 + N-05
residual + elem E3-N01/E3-N02).

- Item 5a: two CONCURRENT dispatches with the SAME invoke ID through
  the real invoke_patch mirror + real ElemExecutor.run — the gated
  bridge stub (mirroring the Kotlin claim-cache contract) executes
  the handler ONCE; the other dispatch is answered
  COMMAND_IN_PROGRESS.
- Item 5b: the invoke-ID shape policy — empty, non-string, and
  oversized (>128 chars) IDs are never used as cache keys: the
  command still executes and the link.result reply still carries
  the original ID, but the bridge sees a per-call UUID, and two such
  dispatches mint different UUIDs (no dedup collision). A valid ID
  at exactly the bound IS used.
- Item 5c: patch-install failure is loud — install() on a drifted
  fake module raises, and service.start propagates an install()
  failure instead of continuing unpatched.
- E3-N01: _correlated_call restores the previous thread-local value.
- E3-N02: install() idempotence follows the class attribute's
  identity — a fresh class object in the same process gets patched
  even when a previous install already ran.
- N-05 residual: falsy NON-STRING endpoint values ([], {}) do not
  survive sanitization; empty strings still count as absent.
"""

import _bootstrap  # noqa: F401

import asyncio
import json
import os
import shutil
import tempfile
import threading
import types
import unittest
import uuid

from elemlaunch import compat, env, invoke_patch, pairing, service


# -- shared fakes --------------------------------------------------------


class _FakeSession:
    def __init__(self, run_command):
        self._invokes = asyncio.Semaphore(4)
        self._run_command = run_command
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


def _ok_envelope(request_id, command):
    return json.dumps(
        {
            "id": request_id,
            "command": command,
            "status": "ok",
            "ts": 1700000000000,
            "result": {"outcome": "launched_direct"},
        }
    )


class _GatedCachingBridge:
    """Mirrors the Kotlin CommandIdCache contract with a gate: the
    first execution for an ID blocks until released, so a concurrent
    second dispatch with the same ID provably overlaps it and must
    be answered COMMAND_IN_PROGRESS (never a second execution)."""

    def __init__(self):
        self.executions = 0
        self.request_ids = []
        self._cache = {}
        self._in_progress = set()
        self.started = threading.Event()
        self.release = threading.Event()

    def executeCommand(self, request):
        req = json.loads(request)
        rid = req["id"]
        self.request_ids.append(rid)
        if rid in self._cache:
            return self._cache[rid]
        if rid in self._in_progress:
            return json.dumps(
                {
                    "id": rid,
                    "command": req["command"],
                    "status": "error",
                    "ts": 1700000000000,
                    "error": {
                        "code": "COMMAND_IN_PROGRESS",
                        "message": "this command is already in progress",
                        "retryable": True,
                    },
                }
            )
        self._in_progress.add(rid)
        self.executions += 1
        self.started.set()
        self.release.wait(timeout=10)
        reply = _ok_envelope(rid, req["command"])
        self._cache[rid] = reply
        self._in_progress.discard(rid)
        return reply


class _RecordingBridge:
    """No caching: records every request ID it is handed."""

    def __init__(self):
        self.request_ids = []

    def executeCommand(self, request):
        req = json.loads(request)
        self.request_ids.append(req["id"])
        return _ok_envelope(req["id"], req["command"])


def _dispatch(executor, message):
    session = _FakeSession(executor.run)
    asyncio.run(invoke_patch._invoke_with_correlation(session, message))
    return session


# -- Item 5a: concurrent same-ID ------------------------------------------


class ConcurrentSameIdTest(unittest.TestCase):
    def test_concurrent_same_id_executes_once(self):
        bridge = _GatedCachingBridge()
        executor = compat.ElemExecutor(compat.android_account("/tmp"), bridge)
        session = _FakeSession(executor.run)
        message = {
            "id": "inv-concurrent",
            "command": "navigate",
            "params": {"place_label": "home"},
        }

        async def both():
            first = asyncio.ensure_future(
                invoke_patch._invoke_with_correlation(session, dict(message))
            )
            # Wait until the first dispatch is INSIDE the bridge, so
            # the second dispatch genuinely overlaps it.
            loop = asyncio.get_running_loop()
            started = await loop.run_in_executor(None, bridge.started.wait, 10)
            self.assertTrue(started)
            second = asyncio.ensure_future(
                invoke_patch._invoke_with_correlation(session, dict(message))
            )
            await asyncio.sleep(0.5)  # let the second reach the bridge
            bridge.release.set()
            await asyncio.gather(first, second)

        asyncio.run(both())
        # Both dispatches carried the real ID to the bridge…
        self.assertEqual(bridge.request_ids, ["inv-concurrent", "inv-concurrent"])
        # …the handler executed ONCE…
        self.assertEqual(bridge.executions, 1)
        # …and both link.result replies went out under the inbound ID,
        # one ok and one COMMAND_IN_PROGRESS.
        self.assertEqual(
            [m["id"] for m in session.sent], ["inv-concurrent", "inv-concurrent"]
        )
        codes = []
        for m in session.sent:
            payload = m["payload"]
            codes.append(payload.get("error", {}).get("code", payload["status"]))
        self.assertEqual(sorted(codes), ["COMMAND_IN_PROGRESS", "ok"])
        self.assertIsNone(invoke_patch.current_invoke_id())


# -- Item 5b: malformed / oversized IDs ------------------------------------


class InvokeIdPolicyTest(unittest.TestCase):
    def setUp(self):
        self.bridge = _RecordingBridge()
        self.executor = compat.ElemExecutor(
            compat.android_account("/tmp"), self.bridge
        )

    def _dispatch_id(self, invoke_id):
        session = _dispatch(
            self.executor,
            {"id": invoke_id, "command": "navigate", "params": {"place_label": "home"}},
        )
        return session

    def test_valid_id_is_used_as_cache_key(self):
        self._dispatch_id("inv-7")
        self.assertEqual(self.bridge.request_ids, ["inv-7"])

    def test_id_at_exact_bound_is_used(self):
        at_bound = "i" * invoke_patch.MAX_INVOKE_ID_LENGTH
        self._dispatch_id(at_bound)
        self.assertEqual(self.bridge.request_ids, [at_bound])

    def test_oversized_id_falls_back_to_uuid(self):
        oversized = "x" * (invoke_patch.MAX_INVOKE_ID_LENGTH + 1)
        session = self._dispatch_id(oversized)
        (carried,) = self.bridge.request_ids
        self.assertNotEqual(carried, oversized)
        uuid.UUID(carried)  # the fallback key is a per-call UUID hex
        # The reply still carries the ORIGINAL id for the link layer.
        self.assertEqual(session.sent[0]["id"], oversized)

    def test_non_string_id_falls_back_to_uuid(self):
        session = self._dispatch_id(12345)
        (carried,) = self.bridge.request_ids
        self.assertNotEqual(carried, 12345)
        uuid.UUID(carried)
        self.assertEqual(session.sent[0]["id"], 12345)

    def test_unusable_ids_do_not_collide(self):
        # Two dispatches with the same oversized ID must NOT dedup
        # against each other: each mints its own UUID.
        oversized = "y" * (invoke_patch.MAX_INVOKE_ID_LENGTH + 50)
        self._dispatch_id(oversized)
        self._dispatch_id(oversized)
        self.assertEqual(len(self.bridge.request_ids), 2)
        self.assertNotEqual(self.bridge.request_ids[0], self.bridge.request_ids[1])

    def test_policy_predicate(self):
        self.assertTrue(invoke_patch.is_usable_invoke_id("a"))
        self.assertTrue(
            invoke_patch.is_usable_invoke_id("i" * invoke_patch.MAX_INVOKE_ID_LENGTH)
        )
        for bad in (None, "", 0, 12345, b"bytes", [], {}, "x" * 129):
            self.assertFalse(invoke_patch.is_usable_invoke_id(bad), repr(bad))


# -- Item 5c + E3-N02: install failure / idempotence ------------------------


def _fresh_fake_link_session_class():
    """A NEW class object per call (a stand-in for a reloaded
    link_client module): same pinned _invoke shape, distinct class."""

    class FakeLinkSession:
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

    # FIX-PASS-010: install() verifies the pinned method's
    # __module__ structurally; the fake stands in for
    # musegadget.link_client's class, so it declares that module.
    FakeLinkSession._invoke.__module__ = "musegadget.link_client"
    return FakeLinkSession


class _DriftedLinkSession:
    async def _invoke(self, message):
        # Drifted shape: none of the structural markers are present.
        # (__module__ is set to the pinned module below, so the
        # FIX-PASS-010 refusal comes from the missing markers, not
        # from the structural identity checks.)
        return None


_DriftedLinkSession._invoke.__module__ = "musegadget.link_client"


class InvokePatchInstallFailureTest(unittest.TestCase):
    def test_drifted_invoke_raises_and_is_not_patched(self):
        module = types.SimpleNamespace(LinkSession=_DriftedLinkSession)
        with self.assertRaises(RuntimeError):
            invoke_patch.install(module)
        self.assertIsNot(
            module.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )

    def test_install_patches_a_fresh_class_after_a_prior_install(self):
        # E3-N02: idempotence follows the class attribute's identity,
        # so a NEW class object (a reloaded module) is patched even
        # though install() already ran for another class. (Under the
        # old module-global check, the second install was skipped.)
        first = types.SimpleNamespace(LinkSession=_fresh_fake_link_session_class())
        invoke_patch.install(first)
        self.assertIs(
            first.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )
        second = types.SimpleNamespace(LinkSession=_fresh_fake_link_session_class())
        self.assertIsNot(
            second.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )
        invoke_patch.install(second)
        self.assertIs(
            second.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )
        # And re-installing on an already-patched class is a no-op.
        invoke_patch.install(second)
        self.assertIs(
            second.LinkSession._invoke, invoke_patch._invoke_with_correlation
        )


class ServiceStartPropagatesInstallFailureTest(unittest.TestCase):
    def test_start_raises_when_install_fails(self):
        tmp = tempfile.mkdtemp()
        try:
            state_dir = os.path.join(tmp, "musegadget")
            os.makedirs(state_dir)
            saved = invoke_patch.install
            invoke_patch.install = _boom
            try:
                with self.assertRaises(RuntimeError):
                    service.start(state_dir, bridge=None)
            finally:
                invoke_patch.install = saved
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _boom(module=None):
    raise RuntimeError("pinned LinkSession._invoke has drifted")


# -- E3-N01: save/restore ---------------------------------------------------


class CorrelatedCallRestoreTest(unittest.TestCase):
    def test_previous_thread_local_is_restored(self):
        seen = []

        def run_command(command, params, timeout_ms):
            seen.append(invoke_patch.current_invoke_id())
            return {"ok": True}

        invoke_patch._state.invoke_id = "outer-id"
        try:
            invoke_patch._correlated_call(
                run_command, "inner-id", "navigate", {}, None
            )
            self.assertEqual(seen, ["inner-id"])
            # The OUTER value is back — not None (the pre-fix clear).
            self.assertEqual(invoke_patch.current_invoke_id(), "outer-id")
        finally:
            invoke_patch._state.invoke_id = None

    def test_restore_happens_on_exception(self):
        def run_command(command, params, timeout_ms):
            raise ValueError("boom")

        invoke_patch._state.invoke_id = "outer-id"
        try:
            with self.assertRaises(ValueError):
                invoke_patch._correlated_call(
                    run_command, "inner-id", "navigate", {}, None
                )
            self.assertEqual(invoke_patch.current_invoke_id(), "outer-id")
        finally:
            invoke_patch._state.invoke_id = None


# -- N-05 residual: falsy non-string endpoints -------------------------------


class SanitizeFalsyNonStringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "musegadget")
        os.makedirs(self.state_dir)
        env.setup(self.state_dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_and_sanitize(self, record):
        with open(
            os.path.join(self.state_dir, "pairing.json"), "w", encoding="utf-8"
        ) as fh:
            json.dump(record, fh)
        changed = pairing.sanitize_persisted_endpoints(self.state_dir)
        return changed, pairing.load_pairing_record(self.state_dir)

    def test_falsy_non_string_values_are_replaced(self):
        changed, repaired = self._write_and_sanitize(
            {
                "access_token": "a" * 40,
                "token_type": "device",
                "api_url": [],
                "api_url_v2": {},
                "noise_host": [],
            }
        )
        self.assertTrue(changed)
        self.assertEqual(repaired["api_url"], "")
        self.assertEqual(repaired["api_url_v2"], pairing.DEFAULT_API_URL)
        self.assertEqual(repaired["noise_host"], pairing.DEFAULT_NOISE_HOST)

    def test_truthy_non_string_values_are_replaced(self):
        changed, repaired = self._write_and_sanitize(
            {
                "access_token": "a" * 40,
                "token_type": "device",
                "api_url_v2": 443,
                "noise_host": 12345,
            }
        )
        self.assertTrue(changed)
        self.assertEqual(repaired["api_url_v2"], pairing.DEFAULT_API_URL)
        self.assertEqual(repaired["noise_host"], pairing.DEFAULT_NOISE_HOST)

    def test_empty_strings_still_count_as_absent(self):
        changed, repaired = self._write_and_sanitize(
            {
                "access_token": "a" * 40,
                "token_type": "device",
                "api_url": "",
                "api_url_v2": "https://api.muse.ai",
                "noise_host": "",
            }
        )
        self.assertFalse(changed)
        self.assertEqual(repaired["api_url"], "")
        self.assertEqual(repaired["noise_host"], "")


if __name__ == "__main__":
    unittest.main()
