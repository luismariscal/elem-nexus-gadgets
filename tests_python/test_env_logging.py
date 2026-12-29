"""B-01 payload-shaped logging tests (FIX-PASS-001 step 4).

Feeds the structured sink token-like strings, URLs, and exception
chains through upstream-style loggers and asserts none of the payload
survives: upstream records are reduced to event+logger+level, and
structured fields are typed/pattern-checked with redaction on top.
"""

import _bootstrap  # noqa: F401

import io
import logging
import unittest

from elemlaunch import env


class StructuredSinkTest(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.sink = env._StructuredSink()
        self.sink.stream = self.stream
        self._saved = []
        for name in ("elemlaunch", "musegadget.service"):
            logger = logging.getLogger(name)
            self._saved.append(
                (logger, logger.handlers[:], logger.level, logger.propagate)
            )
            logger.handlers = [self.sink]
            logger.setLevel(logging.INFO)
            logger.propagate = False

    def tearDown(self):
        for logger, handlers, level, propagate in self._saved:
            logger.handlers = handlers
            logger.level = level
            logger.propagate = propagate

    def test_upstream_record_drops_message_args_and_traceback(self):
        secret = "mgst_" + "x" * 43
        upstream = logging.getLogger("musegadget.service")
        try:
            raise ValueError("boom " + secret)
        except ValueError:
            upstream.exception(
                "failed at https://api.muse.ai/hook?token=%s", secret
            )
        out = self.stream.getvalue()
        self.assertIn("event=upstream_log", out)
        self.assertIn("logger=musegadget.service", out)
        self.assertIn("level=ERROR", out)
        self.assertNotIn(secret, out)
        self.assertNotIn("api.muse.ai", out)
        self.assertNotIn("ValueError", out)
        self.assertNotIn("boom", out)
        self.assertNotIn("Traceback", out)

    def test_log_event_emits_only_typed_allowlisted_fields(self):
        env.log_event(
            "session_state",
            outcome="connected",
            count=3,
            duration_ms=250,
            payload="must not appear",
            reason="bad value!",
        )
        out = self.stream.getvalue()
        self.assertIn("event=session_state", out)
        self.assertIn("outcome=connected", out)
        self.assertIn("count=3", out)
        self.assertIn("duration_ms=250", out)
        self.assertNotIn("payload", out)
        self.assertNotIn("must not appear", out)
        self.assertIn("reason=<dropped>", out)

    def test_registered_secret_is_scrubbed_from_structured_fields(self):
        secret = "abcdefgh12345678"
        env.REDACT.add_secret(secret)
        env.log_event("pairing_state", outcome=secret)
        out = self.stream.getvalue()
        self.assertNotIn(secret, out)
        self.assertIn("<redacted>", out)

    def test_invalid_event_name_is_replaced(self):
        env.log_event("NOT AN EVENT!!", outcome="ok")
        out = self.stream.getvalue()
        self.assertIn("event=invalid_event", out)


if __name__ == "__main__":
    unittest.main()
