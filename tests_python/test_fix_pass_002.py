"""FIX-PASS-002 regression tests (META-BRIDGE-014 minimum path).

- A1-01: the invoke-ID correlation patch — drift guard against the
  real pinned source, install() against a fake module, the
  thread-local correlation call, and an end-to-end retry test where
  the same inbound invoke ID reaches the executor twice and the
  handler side executes ONCE (bridge stub mirrors the Kotlin
  claim-cache contract).
- N-02/N-03: service.stop_and_wait arity/generation discipline.
- N-04: a tokenless success-shaped confirm response is a protocol
  error ("error:no_token"); mint is never attempted.
- N-05: endpoint validation is total — malformed values of any type
  return False / get repaired, never raise.
"""

import _bootstrap  # noqa: F401

import asyncio
import json
import os
import shutil
import tempfile
import types
import unittest

from _bootstrap import LAUNCHER_DIR

from elemlaunch import compat, env, hatch_login, invoke_patch, pairing, service
from musegadget import muse_api


# -- A1-01 -------------------------------------------------------------


def _pinned_invoke_source():
    path = os.path.join(
        LAUNCHER_DIR, "sdk", "linux", "src", "musegadget", "link_client.py"
    )
    text = open(path, encoding="utf-8").read()
    start = text.index("async def _invoke")
    end = text.index("\n\n", start)
    return text[start:end]


class InvokePatchShapeTest(unittest.TestCase):
    def test_pinned_invoke_has_every_marker(self):
        # Raises (failing this test) if the pin's _invoke drifted.
        invoke_patch.verify_invoke_shape(_pinned_invoke_source())

    def test_drifted_invoke_is_rejected(self):
        drifted = _pinned_invoke_source().replace("run_in_executor", "run_direct")
        with self.assertRaises(RuntimeError):
            invoke_patch.verify_invoke_shape(drifted)


class _FakeLinkSession:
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


# FIX-PASS-010: install() verifies the pinned method's __module__
# structurally; the fake stands in for musegadget.link_client's
# class, so it declares that module.
_FakeLinkSession._invoke.__module__ = "musegadget.link_client"


class InvokePatchInstallTest(unittest.TestCase):
    def test_install_replaces_invoke_and_is_idempotent(self):
        module = types.SimpleNamespace(LinkSession=_FakeLinkSession)
        saved = invoke_patch._original_invoke
        invoke_patch._original_invoke = None
        try:
            invoke_patch.install(module)
            self.assertIs(
                module.LinkSession._invoke, invoke_patch._invoke_with_correlation
            )
            invoke_patch.install(module)  # second install is a no-op
            self.assertIs(
                module.LinkSession._invoke, invoke_patch._invoke_with_correlation
            )
        finally:
            invoke_patch._original_invoke = saved


class _CachingBridge:
    """Mirrors the Kotlin CommandIdCache contract: the first request
    with an ID executes and caches its terminal envelope; a retry
    with the same ID is answered from the cache."""

    def __init__(self):
        self.executions = 0
        self.requests = []
        self._cache = {}

    def executeCommand(self, request):
        self.requests.append(request)
        request_id = json.loads(request)["id"]
        if request_id in self._cache:
            return self._cache[request_id]
        self.executions += 1
        reply = json.dumps(
            {
                "id": request_id,
                "command": json.loads(request)["command"],
                "status": "ok",
                "ts": 1700000000000,
                "result": {"outcome": "launched_direct"},
            }
        )
        self._cache[request_id] = reply
        return reply


class _FakeSession:
    def __init__(self, run_command):
        self._invokes = asyncio.Semaphore(4)
        self._run_command = run_command
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


class InvokeCorrelationEndToEndTest(unittest.TestCase):
    def test_retry_with_same_invoke_id_executes_once(self):
        bridge = _CachingBridge()
        executor = compat.ElemExecutor(compat.android_account("/tmp"), bridge)
        session = _FakeSession(executor.run)
        message = {
            "id": "inv-42",
            "command": "navigate",
            "params": {"place_label": "home"},
        }

        async def twice():
            await invoke_patch._invoke_with_correlation(session, message)
            await invoke_patch._invoke_with_correlation(session, message)

        asyncio.run(twice())
        # Both dispatches carried the REAL inbound ID to the bridge…
        carried = [json.loads(r)["id"] for r in bridge.requests]
        self.assertEqual(carried, ["inv-42", "inv-42"])
        # …so the cache answered the retry: one execution, two
        # link.result replies under the same invoke ID.
        self.assertEqual(bridge.executions, 1)
        self.assertEqual([m["id"] for m in session.sent], ["inv-42", "inv-42"])
        self.assertTrue(all(m["method"] == "link.result" for m in session.sent))
        # The correlation never leaks past the dispatch.
        self.assertIsNone(invoke_patch.current_invoke_id())

    def test_uncorrelated_run_still_mints_unique_ids(self):
        bridge = _CachingBridge()
        executor = compat.ElemExecutor(compat.android_account("/tmp"), bridge)
        executor.run("navigate", {"place_label": "home"})
        executor.run("navigate", {"place_label": "home"})
        carried = [json.loads(r)["id"] for r in bridge.requests]
        self.assertNotEqual(carried[0], carried[1])


# -- N-02 / N-03 ---------------------------------------------------------


class _FakeThread:
    def __init__(self, alive_after_join):
        self._alive = alive_after_join
        self.join_timeouts = []

    def join(self, timeout=None):
        self.join_timeouts.append(timeout)

    def is_alive(self):
        return self._alive


class StopAndWaitTest(unittest.TestCase):
    def setUp(self):
        self._saved = (service._thread, service._generation)

    def tearDown(self):
        service._thread, service._generation = self._saved

    def test_no_thread_is_quiesced(self):
        service._thread = None
        self.assertTrue(service.stop_and_wait(1.0))

    def test_finished_thread_is_quiesced(self):
        service._thread = _FakeThread(alive_after_join=False)
        self.assertTrue(service.stop_and_wait(2.5))
        self.assertEqual(service._thread.join_timeouts, [2.5])

    def test_live_thread_is_not_quiesced(self):
        service._thread = _FakeThread(alive_after_join=True)
        self.assertFalse(service.stop_and_wait(0.5))

    def test_stop_and_wait_does_not_bump_generation(self):
        # N-03: the old bump stranded the finishing run's cleanup.
        service._thread = _FakeThread(alive_after_join=False)
        before = service._generation
        service.stop_and_wait(1.0)
        self.assertEqual(service._generation, before)


# -- N-04 ----------------------------------------------------------------


class _FakeHttp:
    def __init__(self, script):
        self.script = script
        self.calls = []

    def post(self, path, body, bearer=None):
        self.calls.append(path)
        return self.script.get(path, (404, {}))


class TokenlessConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "musegadget")
        os.makedirs(self.state_dir)
        env.setup(self.state_dir)
        self.session = hatch_login._session(self.state_dir)
        self._real_fetch = muse_api.fetch_vms_with_status
        muse_api.fetch_vms_with_status = lambda token, root=None: ([{"id": "vm-1"}], 200)

    def tearDown(self):
        muse_api.fetch_vms_with_status = self._real_fetch
        hatch_login._sessions.pop(self.state_dir, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tokenless_success_shaped_confirm_never_mints(self):
        self.session.http = _FakeHttp(
            {
                # FIX-PASS-007: reference shapes up to the step under
                # test — start issues a temp token, send_otp an
                # auth_state; the confirm body is the defective one.
                "/auth/start": (200, {"access_token": "t" * 40}),
                "/auth/send_otp": (200, {"auth_state": "state-1"}),
                # Success-shaped but carries NO abra/frl credentials.
                "/auth/confirm_otp": (200, {}),
                "/device_token/mint": (
                    200,
                    {
                        "access_token": "a" * 40,
                        "refresh_token": "r" * 40,
                        "token_type": "device",
                    },
                ),
            }
        )
        self.assertEqual(
            hatch_login.begin_sign_in(self.state_dir, "person@example.com"),
            "otp_sent",
        )
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "error:no_token"
        )
        self.assertNotIn("/device_token/mint", self.session.http.calls)


# -- N-05 ----------------------------------------------------------------


class EndpointTotalityTest(unittest.TestCase):
    def test_allowed_api_url_never_raises(self):
        bad_values = [
            None,
            443,
            4.5,
            True,
            {},
            [],
            b"https://api.muse.ai",
            "",
            "not a url",
            "https://api.muse.ai:99999",  # port out of range
            "https://api.muse.ai:abc",  # port non-numeric
            "https://[::1",  # malformed IPv6 literal
            "https://api.muse.ai:443:443",
            "http://api.muse.ai",  # wrong scheme
            "https://evil.example.com",
            "https://user:pass@api.muse.ai",
        ]
        for value in bad_values:
            self.assertFalse(pairing._allowed_api_url(value), repr(value))
        self.assertTrue(pairing._allowed_api_url("https://api.muse.ai"))
        self.assertTrue(pairing._allowed_api_url("https://api.muse.ai:443"))

    def test_sanitize_repairs_malformed_record_without_raising(self):
        tmp = tempfile.mkdtemp()
        try:
            state_dir = os.path.join(tmp, "musegadget")
            os.makedirs(state_dir)
            env.setup(state_dir)
            record = {
                "access_token": "a" * 40,
                "token_type": "device",
                "api_url_v2": "https://api.muse.ai:99999",
                "noise_host": 12345,
            }
            with open(
                os.path.join(state_dir, "pairing.json"), "w", encoding="utf-8"
            ) as fh:
                json.dump(record, fh)
            self.assertTrue(pairing.sanitize_persisted_endpoints(state_dir))
            repaired = pairing.load_pairing_record(state_dir)
            self.assertEqual(repaired["api_url_v2"], pairing.DEFAULT_API_URL)
            self.assertEqual(repaired["noise_host"], pairing.DEFAULT_NOISE_HOST)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
