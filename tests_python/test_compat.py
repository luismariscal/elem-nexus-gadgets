"""Executor boundary tests (FIX-PASS-001 steps 5+6).

Membership before params, Python-side named refusals, the exact-ack
rule, reject-never-forward validation, the serialized size cap,
unified flags schema, and complete G5 envelopes for every outcome
(including malformed bridge replies). §0.1 dedup: without a
correlated dispatch the executor mints per-call UUIDs; WITH one
(elemlaunch.invoke_patch, FIX-PASS-002) it keys on the real inbound
invoke ID — see test_fix_pass_002.py.
"""

import _bootstrap  # noqa: F401

import json
import unittest

from elemlaunch import compat


class FakeBridge:
    def __init__(self, reply):
        self.reply = reply
        self.requests = []

    def executeCommand(self, request):
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def _executor(reply):
    bridge = FakeBridge(reply)
    executor = compat.ElemExecutor(compat.android_account("/tmp"), bridge)
    return executor, bridge


def _good_reply(command):
    return json.dumps(
        {
            "id": "bridge-id-1",
            "command": command,
            "status": "ok",
            "ts": 1700000000000,
            "result": {"outcome": "launched"},
        }
    )


class ExecutorBoundaryTest(unittest.TestCase):
    def test_named_builtin_refused_from_python(self):
        executor, bridge = _executor(_good_reply("system.run"))
        result = executor.run("system.run", {})
        payload = result["payload"]
        self.assertEqual(payload["status"], "refused")
        self.assertEqual(payload["error"]["code"], "NOT_IN_CATALOG")
        self.assertEqual(payload["refused"], "system.run")
        self.assertEqual(bridge.requests, [])

    def test_non_catalog_and_other_ack_refused(self):
        executor, bridge = _executor(_good_reply("x"))
        for command in ("calendar.list", "other.ack", "device.health"):
            payload = executor.run(command, {})["payload"]
            self.assertEqual(payload["status"], "refused", command)
        self.assertEqual(bridge.requests, [])

    def test_exact_transport_ack_is_a_noop(self):
        executor, bridge = _executor(_good_reply("crash.report.ack"))
        result = executor.run("crash.report.ack", {"report_id": "r1"})
        self.assertEqual(result["payload"], {"ack": True})
        self.assertEqual(bridge.requests, [])

    def test_invalid_params_reject_and_never_forward(self):
        executor, bridge = _executor(_good_reply("navigate"))
        payload = executor.run("navigate", {"place_label": 42})["payload"]
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        payload = executor.run("navigate", {"bogus": 1})["payload"]
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        payload = executor.run("navigate", ["not", "a", "dict"])["payload"]
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        self.assertEqual(bridge.requests, [])

    def test_valid_command_forwards_once(self):
        executor, bridge = _executor(_good_reply("navigate"))
        payload = executor.run("navigate", {"place_label": "home"})["payload"]
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(len(bridge.requests), 1)
        request = json.loads(bridge.requests[0])
        self.assertEqual(request["command"], "navigate")
        self.assertTrue(request["id"])

    def test_oversize_params_rejected_before_dispatch(self):
        executor, bridge = _executor(_good_reply("open"))
        payload = executor.run("open", {"uri": "x" * 200_000})["payload"]
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        self.assertEqual(bridge.requests, [])

    def test_flags_schema_accepts_int_and_names_only(self):
        executor, bridge = _executor(_good_reply("intent"))
        ok_int = executor.run(
            "intent", {"action": "a.b", "flags": 268435456}
        )["payload"]
        self.assertEqual(ok_int["status"], "ok")
        ok_names = executor.run(
            "intent", {"action": "a.b", "flags": ["FLAG_ACTIVITY_NEW_TASK"]}
        )["payload"]
        self.assertEqual(ok_names["status"], "ok")
        bad = executor.run("intent", {"action": "a.b", "flags": [123]})["payload"]
        self.assertEqual(bad["error"]["code"], "INVALID_PARAMS")
        bad = executor.run(
            "intent", {"action": "a.b", "flags": "FLAG_ACTIVITY_NEW_TASK"}
        )["payload"]
        self.assertEqual(bad["error"]["code"], "INVALID_PARAMS")
        self.assertEqual(len(bridge.requests), 2)

    def test_malformed_bridge_reply_becomes_complete_internal_envelope(self):
        executor, _ = _executor(json.dumps({"outcome": "weird"}))
        payload = executor.run("navigate", {"place_label": "home"})["payload"]
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error"]["code"], "INTERNAL")
        self.assertEqual(payload["command"], "navigate")
        self.assertTrue(payload["id"])
        self.assertIsInstance(payload["ts"], int)

    def test_bridge_exception_becomes_internal_envelope(self):
        executor, _ = _executor(RuntimeError("bridge died"))
        payload = executor.run("navigate", {"place_label": "home"})["payload"]
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error"]["code"], "INTERNAL")

    def test_command_ids_are_unique_per_call_without_correlation(self):
        # The uncorrelated fallback (FIX-PASS-002): when run() is
        # called outside a link dispatch, no invoke ID is reachable,
        # so the overlay mints a UUID per call (it travels in the
        # bridge REQUEST; the reply envelope carries the ID Kotlin
        # claimed). Correlated dispatches key on the real invoke ID
        # instead — see test_fix_pass_002.py.
        executor, bridge = _executor(_good_reply("navigate"))
        executor.run("navigate", {"place_label": "home"})
        executor.run("navigate", {"place_label": "home"})
        first = json.loads(bridge.requests[0])["id"]
        second = json.loads(bridge.requests[1])["id"]
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
