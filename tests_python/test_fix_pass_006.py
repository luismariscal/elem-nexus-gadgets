"""FIX-PASS-006 (LAUNCHER-008): /auth/start's token is the Bearer
for send_otp and confirm_otp.

On-device evidence (LAUNCHER-007, attempt db0d31bd, 2026-12-29
22:22): fix pass 005's 2xx gate worked — /auth/start answered 201
and was accepted — but the following /auth/send_otp, called with
NO bearer, was refused with HTTP 401 and no code was sent.

HYPOTHESIS under test: /auth/start's 201 body issues a session
token under one of _SESSION_KEYS, and send_otp (and likely
confirm_otp) require it as Bearer. These tests pin the wiring:
when start yields a shape-valid token it is stored on the session
and presented to both steps; when it yields none, both steps are
called exactly as before (bearer=None) and nothing fails closed
on the absence. The new label-only diagnostics
(start_token_present, the start body's key NAMES, send_otp's
bearer_present) are pinned too, including a no-secrets sweep over
a start body whose VALUES are secret-looking. HTTP and the SDK
verify call are faked, same harness as test_fix_pass_005.py. No
network is touched.
"""

import _bootstrap  # noqa: F401

import contextlib
import io
import os
import shutil
import tempfile
import unittest

from elemlaunch import env, hatch_login, pairing
from musegadget import muse_api


class FakeHttp:
    """Records (path, bearer) per call; replies from the script."""

    def __init__(self, script):
        self.script = script
        self.calls = []

    def post(self, path, body, bearer=None):
        self.calls.append((path, bearer))
        return self.script.get(path, (404, {}))

    def bearer_for(self, path):
        for called_path, bearer in self.calls:
            if called_path == path:
                return bearer
        raise AssertionError(f"{path} was never called")


CONTACT = "person@example.com"
CODE = "123456"
START_TOKEN = "z" * 40
CONFIRM_TOKEN = "s" * 32

GOOD_MINT = (
    201,
    {
        "access_token": "a" * 40,
        "refresh_token": "r" * 40,
        "token_type": "device",
        "username": "tester",
    },
)


class StartTokenBearerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "musegadget")
        os.makedirs(self.state_dir)
        env.setup(self.state_dir)
        self.session = hatch_login._session(self.state_dir)
        self._real_fetch = muse_api.fetch_vms_with_status
        muse_api.fetch_vms_with_status = (
            lambda token, root=None: ([{"id": "vm-1"}], 200)
        )

    def tearDown(self):
        muse_api.fetch_vms_with_status = self._real_fetch
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _script(self, start=(201, {}), send_otp=(201, {}),
                confirm=(201, {"session_token": CONFIRM_TOKEN}),
                mint=GOOD_MINT):
        return {
            "/auth/start": start,
            "/auth/send_otp": send_otp,
            "/auth/confirm_otp": confirm,
            "/device_token/mint": mint,
        }

    def _stage(self):
        path = pairing.staging_path(self.state_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("mgst_" + "T" * 43)

    def _begin(self, script, capture=False):
        self.session.http = FakeHttp(script)
        if not capture:
            return hatch_login.begin_sign_in(self.state_dir, CONTACT)
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result = hatch_login.begin_sign_in(self.state_dir, CONTACT)
        return result, buf.getvalue()

    # -- the fix itself ---------------------------------------------

    def test_start_token_forwarded_as_bearer_to_send_otp(self):
        script = self._script(start=(201, {"session_token": START_TOKEN}))
        result = self._begin(script)
        self.assertEqual(result, "otp_sent")
        # start itself stays bearer-less; send_otp carries the token.
        self.assertIsNone(self.session.http.bearer_for("/auth/start"))
        self.assertEqual(
            self.session.http.bearer_for("/auth/send_otp"), START_TOKEN
        )
        # ...and the token is the session's, where later steps read it.
        self.assertEqual(self.session.session_token, START_TOKEN)

    def test_start_token_under_any_session_key_is_used(self):
        for key in ("access_token", "abra_access_token", "token"):
            with self.subTest(key=key):
                script = self._script(start=(201, {key: START_TOKEN}))
                self.assertEqual(self._begin(script), "otp_sent")
                self.assertEqual(
                    self.session.http.bearer_for("/auth/send_otp"),
                    START_TOKEN,
                )
                self.session.clear()

    def test_confirm_passes_stored_start_bearer(self):
        self._stage()
        script = self._script(start=(201, {"session_token": START_TOKEN}))
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        self.assertEqual(
            self.session.http.bearer_for("/auth/confirm_otp"), START_TOKEN
        )
        # confirm's own token still replaces it for the mint call.
        self.assertEqual(
            self.session.http.bearer_for("/device_token/mint"),
            CONFIRM_TOKEN,
        )

    # -- absence preserves today's behavior exactly -------------------

    def test_start_201_without_token_key_sends_no_bearer(self):
        result = self._begin(self._script(start=(201, {})))
        self.assertEqual(result, "otp_sent")
        self.assertIsNone(self.session.http.bearer_for("/auth/send_otp"))
        self.assertIsNone(self.session.session_token)

    def test_start_tokenless_shapes_no_bearer_no_crash(self):
        bodies = [
            {"session_token": "short"},            # fails token shape
            {"session_token": 123456789012345678},  # not a string
            {"unrelated": "x" * 40},               # not a session key
            {"detail": "ok"},                      # tokenless shape
        ]
        for body in bodies:
            with self.subTest(body=body):
                script = self._script(start=(201, body))
                self.assertEqual(self._begin(script), "otp_sent")
                self.assertIsNone(
                    self.session.http.bearer_for("/auth/send_otp")
                )
                self.assertIsNone(self.session.session_token)
                self.session.clear()

    def test_confirm_without_start_token_is_bearerless(self):
        self._stage()
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        self.assertIsNone(self.session.http.bearer_for("/auth/confirm_otp"))
        self.assertEqual(
            self.session.http.bearer_for("/device_token/mint"),
            CONFIRM_TOKEN,
        )

    def test_send_otp_failure_clears_the_start_token(self):
        # clear() must wipe a token begin() stored: a terminal
        # send_otp failure leaves no session state behind (C2-04).
        script = self._script(
            start=(201, {"session_token": START_TOKEN}),
            send_otp=(401, {}),
        )
        self.assertEqual(self._begin(script), "error:rejected")
        self.assertIsNone(self.session.session_token)
        self.assertIsNone(self.session.contact)

    # -- diagnostics ----------------------------------------------------

    def _response_line(self, out, step):
        for line in out.splitlines():
            if "event=SIGNIN_RESPONSE" in line and f"step={step}" in line:
                return line
        self.fail(f"no SIGNIN_RESPONSE line for step={step} in:\n{out}")

    def test_diag_reports_start_token_present_and_bearer_present(self):
        script = self._script(start=(201, {"session_token": START_TOKEN}))
        result, out = self._begin(script, capture=True)
        self.assertEqual(result, "otp_sent")
        self.assertIn(
            "start_token_present=true",
            self._response_line(out, "start"),
        )
        self.assertIn(
            "bearer_present=true",
            self._response_line(out, "send_otp"),
        )

    def test_diag_reports_absent_token_and_bearer(self):
        result, out = self._begin(self._script(), capture=True)
        self.assertEqual(result, "otp_sent")
        self.assertIn(
            "start_token_present=false",
            self._response_line(out, "start"),
        )
        self.assertIn(
            "bearer_present=false",
            self._response_line(out, "send_otp"),
        )

    def test_diag_emits_start_body_key_names_only(self):
        body = {
            "session_token": START_TOKEN,
            "expires_in": 300,
            "next_step": "send_otp",
            "weird key!": "dropped",
            "k" * 60: "too long to be a label",
        }
        result, out = self._begin(
            self._script(start=(201, body)), capture=True
        )
        self.assertEqual(result, "otp_sent")
        key_lines = [
            line for line in out.splitlines()
            if "event=SIGNIN_RESPONSE_KEYS" in line
        ]
        self.assertTrue(key_lines)
        for expected in ("session_token", "expires_in", "next_step"):
            self.assertTrue(
                any(f"key_name={expected}" in line for line in key_lines),
                f"key_name={expected} missing from:\n{out}",
            )
        # Keys that are not short safe labels are dropped silently.
        self.assertNotIn("weird", out)
        self.assertNotIn("k" * 60, out)

    def test_no_secret_values_in_any_diag_line(self):
        secret_note = "hunter2-is-a-password"
        other_secret = "Q" * 40
        body = {
            "session_token": START_TOKEN,
            "api_secret": other_secret,
            "note": secret_note,
        }
        self._stage()
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.session.http = FakeHttp(self._script(start=(201, body)))
            self.assertEqual(
                hatch_login.begin_sign_in(self.state_dir, CONTACT),
                "otp_sent",
            )
            self.assertEqual(
                hatch_login.submit_code(self.state_dir, CODE), "paired"
            )
        out = buf.getvalue()
        # Key NAMES may appear (that is the point of the keys event);
        # no VALUE from the body, the contact, or the code ever does.
        self.assertIn("key_name=session_token", out)
        self.assertIn("key_name=api_secret", out)
        for secret in (START_TOKEN, CONFIRM_TOKEN, other_secret,
                       secret_note, CONTACT, CODE, "a" * 40):
            self.assertNotIn(secret, out)


if __name__ == "__main__":
    unittest.main()
