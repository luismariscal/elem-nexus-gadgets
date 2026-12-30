"""FIX-PASS-006 (LAUNCHER-008), as superseded by FIX-PASS-007.

Original pass: /auth/start's token is the Bearer for send_otp and
confirm_otp. On-device evidence (LAUNCHER-007, attempt db0d31bd,
2026-12-29 22:22): fix pass 005's 2xx gate worked — /auth/start
answered 201 and was accepted — but the following /auth/send_otp,
called with NO bearer, was refused with HTTP 401 and no code was
sent. The pass wired start's token (read from any of
_SESSION_KEYS) through as an optional bearer and added the
start_token_present / key-NAMES diagnostics.

FIX-PASS-007 replaced the invented shapes with the reference
contract, and this file's pins moved with it:

- The start token is read from the access_token key ONLY (the
  reference's reading; the other _SESSION_KEYS are gone) and it is
  REQUIRED — a 2xx start without it is error:no_token and
  send_otp is never called. The old "absence preserves today's
  behavior" tests are inverted: absence is now a failure.
- The token is the session's temp_token: Bearer for send_otp AND
  confirm_otp (the 006 hypothesis, confirmed and kept), but NOT
  for mint — mint's Bearer is the captured abra/frl credential.
- The diagnostic field is temp_token_present (was
  start_token_present); the key-NAMES logging and the no-secrets
  sweep survive unchanged in intent.

HTTP and the SDK verify call are faked, same harness as
test_fix_pass_005.py. No network is touched.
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

    def paths(self):
        return [path for path, _bearer in self.calls]


CONTACT = "person@example.com"
CODE = "123456"
TEMP_TOKEN = "t" * 40
AUTH_STATE = "state-1"
ABRA_TOKEN = "b" * 40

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

    def _script(self, start=(201, {"access_token": TEMP_TOKEN}),
                send_otp=(201, {"auth_state": AUTH_STATE}),
                confirm=(201, {"abra_access_token": ABRA_TOKEN}),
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

    # -- the wiring -------------------------------------------------

    def test_start_token_forwarded_as_bearer_to_send_otp(self):
        result = self._begin(self._script())
        self.assertEqual(result, "otp_sent")
        # start itself stays bearer-less; send_otp carries the token.
        self.assertIsNone(self.session.http.bearer_for("/auth/start"))
        self.assertEqual(
            self.session.http.bearer_for("/auth/send_otp"), TEMP_TOKEN
        )
        # ...and the token is the session's temp token.
        self.assertEqual(self.session.temp_token, TEMP_TOKEN)

    def test_confirm_uses_temp_bearer_mint_uses_abra(self):
        self._stage()
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        self.assertEqual(
            self.session.http.bearer_for("/auth/confirm_otp"), TEMP_TOKEN
        )
        # Mint's bearer is the captured credential, NOT the temp
        # token (the pre-007 code minted with the session token).
        self.assertEqual(
            self.session.http.bearer_for("/device_token/mint"), ABRA_TOKEN
        )

    # -- the token is required, from the access_token key only -------

    def test_start_token_key_is_access_token_only(self):
        # The reference reads data["access_token"]; every other key
        # the old _SESSION_KEYS family accepted is now ignored, and
        # a start body without access_token fails closed.
        for key in ("session_token", "abra_access_token",
                    "frl_access_token", "token", "temp_token"):
            with self.subTest(key=key):
                script = self._script(start=(201, {key: TEMP_TOKEN}))
                self.assertEqual(self._begin(script), "error:no_token")
                self.assertEqual(
                    self.session.http.paths(), ["/auth/start"]
                )
                self.session.clear()

    def test_start_201_without_token_key_is_no_token(self):
        result = self._begin(self._script(start=(201, {})))
        self.assertEqual(result, "error:no_token")
        self.assertEqual(self.session.http.paths(), ["/auth/start"])
        self.assertIsNone(self.session.temp_token)

    def test_start_token_failing_shape_is_no_token(self):
        bodies = [
            {"access_token": "short"},            # fails token shape
            {"access_token": 123456789012345678},  # not a string
            {"unrelated": "x" * 40},               # not the token key
        ]
        for body in bodies:
            with self.subTest(body=body):
                script = self._script(start=(201, body))
                self.assertEqual(self._begin(script), "error:no_token")
                self.assertEqual(
                    self.session.http.paths(), ["/auth/start"]
                )
                self.assertIsNone(self.session.temp_token)
                self.session.clear()

    def test_send_otp_failure_clears_the_start_token(self):
        # clear() must wipe a token begin() stored: a terminal
        # send_otp failure leaves no session state behind (C2-04).
        script = self._script(send_otp=(401, {}))
        self.assertEqual(self._begin(script), "error:rejected")
        self.assertIsNone(self.session.temp_token)
        self.assertIsNone(self.session.contact)

    # -- diagnostics ----------------------------------------------------

    def _response_line(self, out, step):
        for line in out.splitlines():
            if "event=SIGNIN_RESPONSE" in line and f"step={step}" in line:
                return line
        self.fail(f"no SIGNIN_RESPONSE line for step={step} in:\n{out}")

    def test_diag_reports_temp_token_and_auth_state_present(self):
        result, out = self._begin(self._script(), capture=True)
        self.assertEqual(result, "otp_sent")
        self.assertIn(
            "temp_token_present=true",
            self._response_line(out, "start"),
        )
        send_line = self._response_line(out, "send_otp")
        self.assertIn("bearer_present=true", send_line)
        self.assertIn("auth_state_present=true", send_line)

    def test_diag_reports_absent_temp_token(self):
        result, out = self._begin(
            self._script(start=(201, {})), capture=True
        )
        self.assertEqual(result, "error:no_token")
        self.assertIn(
            "temp_token_present=false",
            self._response_line(out, "start"),
        )

    def test_diag_emits_start_body_key_names_only(self):
        body = {
            "access_token": TEMP_TOKEN,
            "expires_in": 300,
            "tos": "fixture",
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
        for expected in ("access_token", "expires_in", "tos"):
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
            "access_token": TEMP_TOKEN,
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
        self.assertIn("key_name=access_token", out)
        self.assertIn("key_name=api_secret", out)
        for secret in (TEMP_TOKEN, ABRA_TOKEN, AUTH_STATE, other_secret,
                       secret_note, CONTACT, CODE, "a" * 40):
            self.assertNotIn(secret, out)


if __name__ == "__main__":
    unittest.main()
