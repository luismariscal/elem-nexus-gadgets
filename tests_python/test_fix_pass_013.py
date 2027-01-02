"""FIX-PASS-013 regression tests (LAUNCHER-015, META-BRIDGE-022 F1).

The defect: compat.ElemExecutor.run() keyed everything on
``current_invoke_id() or uuid4().hex`` — one conflated ID. When no
link-layer invoke ID existed, the minted UUID crossed the bridge as
the request "id" and (FIX-PASS-012) was recorded on the last-command
card and posted on the fallback notification LABELED as the invoke
ID.

The fix separates the identifiers:
- request_id — bridge/result correlation only (the invoke ID when
  correlated, else the per-call UUID); keys the bridge request and
  the G5 envelopes minted in Python.
- invoke_id — current_invoke_id() alone, possibly None; travels in
  the bridge request as its own field, and is the only value the
  record path may label an invoke ID.

These tests pin the invariant on the Python side: an uncorrelated
execution's record carries invoke_id = null and the request UUID
appears NOWHERE in the record; a correlated execution records the
link ID verbatim. They also cover the refusal-recording wiring:
Python-side refusals and INVALID_PARAMS rejections — which never
cross the bridge — are reported through the bridge's recordOutcome
hook so they update the last-command card (INT-4).
"""

import _bootstrap  # noqa: F401

import json
import unittest

from elemlaunch import compat, invoke_patch


class RecordingBridge:
    """executeCommand stub + recordOutcome capture."""

    def __init__(self):
        self.requests = []
        self.records = []

    def executeCommand(self, request):
        self.requests.append(request)
        parsed = json.loads(request)
        return json.dumps(
            {
                "id": parsed["id"],
                "command": parsed["command"],
                "status": "ok",
                "ts": 1700000000000,
                "result": {"outcome": "launched_direct"},
            }
        )

    def recordOutcome(self, record):
        self.records.append(json.loads(record))


class LegacyBridge:
    """A bridge with no recordOutcome hook (pre-FIX-PASS-013)."""

    def __init__(self):
        self.requests = []

    def executeCommand(self, request):
        self.requests.append(request)
        return json.dumps(
            {
                "id": "bridge-id-1",
                "command": "navigate",
                "status": "ok",
                "ts": 1700000000000,
                "result": {"outcome": "launched"},
            }
        )


class ExplodingRecordBridge(RecordingBridge):
    def recordOutcome(self, record):
        raise RuntimeError("record hook died")


def _executor(bridge):
    return compat.ElemExecutor(compat.android_account("/tmp"), bridge)


def _correlated(executor, command, params):
    """Run executor.run inside a correlated dispatch (thread-local
    invoke ID set by the invoke_patch wrapper, as on device)."""
    return invoke_patch._correlated_call(
        executor.run, "inv-42", command, params, None
    )


class SeparateIdsOnTheWireTest(unittest.TestCase):
    def test_uncorrelated_request_carries_null_invoke_id(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        executor.run("navigate", {"place_label": "home"})
        request = json.loads(bridge.requests[0])
        # Correlation still works: a non-empty per-call request ID…
        self.assertTrue(request["id"])
        # …but it is NOT presented as an invoke ID anywhere.
        self.assertIsNone(request["invoke_id"])

    def test_correlated_request_carries_link_id_in_both_fields(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        _correlated(executor, "navigate", {"place_label": "home"})
        request = json.loads(bridge.requests[0])
        self.assertEqual(request["id"], "inv-42")
        self.assertEqual(request["invoke_id"], "inv-42")

    def test_uncorrelated_request_ids_stay_unique(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        executor.run("navigate", {"place_label": "home"})
        executor.run("navigate", {"place_label": "home"})
        first, second = (json.loads(r) for r in bridge.requests)
        self.assertNotEqual(first["id"], second["id"])
        self.assertIsNone(first["invoke_id"])
        self.assertIsNone(second["invoke_id"])


class RefusalRecordingTest(unittest.TestCase):
    def test_uncorrelated_refusal_records_null_never_the_uuid(self):
        # THE F1 invariant: the refusal envelope keeps the minted
        # UUID for correlation, but the RECORD's invoke_id is null
        # and the UUID appears nowhere in the record.
        bridge = RecordingBridge()
        executor = _executor(bridge)
        payload = executor.run("system.run", {})["payload"]
        self.assertEqual(payload["status"], "refused")
        self.assertTrue(payload["id"])  # correlation value exists
        self.assertEqual(bridge.requests, [])  # never dispatched
        self.assertEqual(len(bridge.records), 1)
        record = bridge.records[0]
        self.assertEqual(record["command"], "system.run")
        self.assertEqual(record["status"], "refused")
        self.assertEqual(record["outcome"], "NOT_IN_CATALOG")
        self.assertIsNone(record["invoke_id"])
        self.assertNotIn(payload["id"], json.dumps(record))

    def test_correlated_refusal_records_link_id_verbatim(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        payload = _correlated(executor, "file.read", {})["payload"]
        self.assertEqual(payload["id"], "inv-42")
        self.assertEqual(len(bridge.records), 1)
        record = bridge.records[0]
        self.assertEqual(record["invoke_id"], "inv-42")
        self.assertEqual(record["outcome"], "NOT_IN_CATALOG")

    def test_malformed_params_record_invalid_params(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        payload = executor.run("navigate", {"place_label": 42})["payload"]
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        self.assertEqual(bridge.requests, [])
        self.assertEqual(len(bridge.records), 1)
        record = bridge.records[0]
        self.assertEqual(record["command"], "navigate")
        self.assertEqual(record["status"], "error")
        self.assertEqual(record["outcome"], "INVALID_PARAMS")
        self.assertIsNone(record["invoke_id"])

    def test_correlated_malformed_records_link_id(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        _correlated(executor, "navigate", {"place_label": 42})
        self.assertEqual(len(bridge.records), 1)
        self.assertEqual(bridge.records[0]["invoke_id"], "inv-42")
        self.assertEqual(bridge.records[0]["outcome"], "INVALID_PARAMS")

    def test_oversize_params_record_invalid_params(self):
        bridge = RecordingBridge()
        executor = _executor(bridge)
        payload = executor.run("open", {"uri": "x" * 200_000})["payload"]
        self.assertEqual(payload["error"]["code"], "INVALID_PARAMS")
        self.assertEqual(bridge.requests, [])
        self.assertEqual(len(bridge.records), 1)
        self.assertEqual(bridge.records[0]["outcome"], "INVALID_PARAMS")

    def test_dispatched_commands_do_not_use_the_record_hook(self):
        # Dispatched outcomes are recorded by the Kotlin executor at
        # dispatch; the Python hook is only for outcomes decided in
        # Python. A forwarded command must not double-record.
        bridge = RecordingBridge()
        executor = _executor(bridge)
        executor.run("navigate", {"place_label": "home"})
        self.assertEqual(len(bridge.requests), 1)
        self.assertEqual(bridge.records, [])

    def test_record_hook_failure_never_changes_the_envelope(self):
        bridge = ExplodingRecordBridge()
        executor = _executor(bridge)
        payload = executor.run("system.run", {})["payload"]
        self.assertEqual(payload["status"], "refused")
        self.assertEqual(payload["error"]["code"], "NOT_IN_CATALOG")
        self.assertEqual(payload["refused"], "system.run")

    def test_legacy_bridge_without_hook_still_refuses(self):
        bridge = LegacyBridge()
        executor = _executor(bridge)
        payload = executor.run("system.run", {})["payload"]
        self.assertEqual(payload["status"], "refused")
        self.assertEqual(bridge.requests, [])


if __name__ == "__main__":
    unittest.main()
