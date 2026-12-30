"""FIX-PASS-004 sign-in diagnostics tests.

The sign-in layer used to log nothing, so a failed send was
indistinguishable from throttling, a network error, or a silent
client-side return. These tests pin the new label-only ElemSignin
events: the right events fire on the right paths (including every
early return), one attempt id joins a send->confirm flow, and NO
event ever contains the contact, the code, the staged SDK token, or
a session token used in the test.
"""

import _bootstrap  # noqa: F401

import contextlib
import email.message
import io
import os
import shutil
import socket
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from elemlaunch import env, hatch_login, pairing
from musegadget import muse_api


class FakeHttp:
    def __init__(self, script):
        self.script = script
        self.calls = []

    def post(self, path, body, bearer=None):
        self.calls.append(path)
        return self.script.get(path, (404, {}))


GOOD_MINT = (
    200,
    {
        "access_token": "a" * 40,
        "refresh_token": "r" * 40,
        "token_type": "device",
        "username": "tester",
    },
)

CONTACT = "person@example.com"
CODE = "123456"
STAGED_TOKEN = "mgst_" + "T" * 43
# FIX-PASS-007: reference-contract session values — start's temp
# token, send_otp's auth_state, confirm's captured credential.
TEMP_TOKEN = "t" * 40
AUTH_STATE = "state-1"
ABRA_TOKEN = "b" * 40


class FakeResponse:
    def __init__(self, status=200, body=b'{"ok": true}', retry_after=None):
        self.status = status
        self._body = body
        self.headers = email.message.EmailMessage()
        self.headers["Content-Type"] = "application/json"
        if retry_after is not None:
            self.headers["Retry-After"] = retry_after

    def read(self, _n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, result):
        self.result = result

    def open(self, request, timeout=None):
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class SigninDiagnosticsTest(unittest.TestCase):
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

    def _script(self, mint=GOOD_MINT, confirm=None,
                send_otp=(200, {"auth_state": AUTH_STATE})):
        return {
            "/auth/start": (200, {"access_token": TEMP_TOKEN}),
            "/auth/send_otp": send_otp,
            "/auth/confirm_otp": confirm or (200, {"abra_access_token": ABRA_TOKEN}),
            "/device_token/mint": mint,
        }

    def _stage(self, age_s=0):
        path = pairing.staging_path(self.state_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(STAGED_TOKEN)
        if age_s:
            old = time.time() - age_s
            os.utime(path, (old, old))

    def _capture(self, fn):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result = fn()
        return result, buf.getvalue()

    def _begin(self, script=None, contact=CONTACT, attempt_id=None):
        self.session.http = FakeHttp(script or self._script())
        return self._capture(
            lambda: hatch_login.begin_sign_in(self.state_dir, contact, attempt_id)
        )

    # -- begin / validation -------------------------------------------

    def test_begin_emits_validation_and_response_events(self):
        (result, out) = self._begin()
        self.assertEqual(result, "otp_sent")
        self.assertIn("ElemSignin: event=SIGNIN_VALIDATION", out)
        self.assertIn("step=begin", out)
        self.assertIn("outcome=ok", out)
        self.assertIn("email_present=true", out)
        self.assertIn("event=SIGNIN_RESPONSE", out)
        self.assertIn("step=send_otp", out)
        self.assertIn("outcome=accepted", out)
        self.assertNotIn(CONTACT, out)

    def test_empty_contact_logs_empty_validation_and_makes_no_http_calls(self):
        self.session.http = FakeHttp({})
        result, out = self._capture(
            lambda: hatch_login.begin_sign_in(self.state_dir, "   ")
        )
        self.assertEqual(result, "error:rejected")
        self.assertIn("outcome=empty", out)
        self.assertIn("email_present=false", out)
        self.assertEqual(self.session.http.calls, [])

    def test_malformed_contact_logs_malformed(self):
        result, out = self._begin(contact="ab")
        self.assertEqual(result, "error:rejected")
        self.assertIn("outcome=malformed", out)
        self.assertEqual(self.session.http.calls, [])

    def test_attempt_id_is_shared_across_the_flow(self):
        self._stage()
        (result, out_begin) = self._begin(attempt_id="abcd1234")
        self.assertEqual(result, "otp_sent")
        self.assertIn("attempt_id=abcd1234", out_begin)
        # A different caller-supplied id at confirm time does NOT
        # replace the session's: the flow keeps one id end to end.
        result, out_confirm = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, CODE, "ffff9999")
        )
        self.assertEqual(result, "paired")
        self.assertIn("attempt_id=abcd1234", out_confirm)
        self.assertNotIn("attempt_id=ffff9999", out_confirm)

    def test_server_error_label_is_allowlisted(self):
        script = self._script(send_otp=(429, {"error": "rate_limited"}))
        result, out = self._begin(script=script)
        self.assertEqual(result, "error:rejected")
        self.assertIn("error_label=rate_limited", out)

        script = self._script(send_otp=(429, {"error": "weird_custom_thing"}))
        result, out = self._begin(script=script)
        self.assertEqual(result, "error:rejected")
        self.assertIn("error_label=none", out)
        self.assertNotIn("weird_custom_thing", out)

    # -- confirm --------------------------------------------------------

    def test_confirm_end_minted_and_no_secret_values_anywhere(self):
        self._stage()
        self._begin()
        result, out = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, CODE)
        )
        self.assertEqual(result, "paired")
        self.assertIn("event=SIGNIN_CONFIRM_END", out)
        self.assertIn("outcome=minted", out)
        self.assertIn("session_present=true", out)
        self.assertIn("code_present=true", out)
        self.assertIn("code_len=6", out)
        for secret in (CODE, CONTACT, STAGED_TOKEN, TEMP_TOKEN,
                       AUTH_STATE, ABRA_TOKEN, "a" * 40):
            self.assertNotIn(secret, out)

    def test_confirm_without_session_logs_no_session(self):
        other_dir = os.path.join(self.tmp, "other", "musegadget")
        os.makedirs(other_dir)
        result, out = self._capture(
            lambda: hatch_login.submit_code(other_dir, CODE)
        )
        self.assertEqual(result, "error:rejected")
        self.assertIn("event=SIGNIN_CONFIRM_END", out)
        self.assertIn("outcome=no_session", out)
        self.assertIn("session_present=false", out)
        self.assertNotIn(CODE, out)

    def test_confirm_bad_code_logs_bad_code(self):
        self._begin(script=self._script(confirm=(403, {})))
        result, out = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, "000000")
        )
        self.assertEqual(result, "error:rejected")
        self.assertIn("outcome=bad_code", out)
        self.assertIn("step=confirm_otp", out)
        self.assertIn("outcome=rejected", out)

    def test_confirm_with_expired_staged_token_logs_token_expired(self):
        self._stage(age_s=pairing.STAGING_MAX_AGE_S + 60)
        (begin_result, _) = self._begin()
        self.assertEqual(begin_result, "otp_sent")
        result, out = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, CODE)
        )
        self.assertEqual(result, "error:no_token")
        self.assertIn("step=mint", out)
        self.assertIn("outcome=token_expired", out)
        self.assertIn("event=SIGNIN_CONFIRM_END", out)

    def test_confirm_with_absent_staged_token_logs_no_token_validation(self):
        (begin_result, _) = self._begin()
        self.assertEqual(begin_result, "otp_sent")
        result, out = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, CODE)
        )
        self.assertEqual(result, "error:no_token")
        self.assertIn("step=mint", out)
        self.assertIn("outcome=no_token", out)
        self.assertIn("token_present=false", out)

    def test_tokenless_success_response_is_unknown_shape(self):
        self._stage()
        self._begin(script=self._script(confirm=(200, {})))
        result, out = self._capture(
            lambda: hatch_login.submit_code(self.state_dir, CODE)
        )
        self.assertEqual(result, "error:no_token")
        self.assertIn("step=confirm_otp", out)
        self.assertIn("outcome=unknown_shape", out)

    # -- HTTP layer (real _Http, fake opener) ---------------------------

    def _post_with_opener(self, opener_result, path="/auth/start"):
        http = hatch_login._Http()
        http.attempt_id = "abcd1234"
        with mock.patch(
            "urllib.request.build_opener", return_value=FakeOpener(opener_result)
        ):
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                result = http.post(path, {"contact": CONTACT})
        return result, buf.getvalue()

    def test_http_events_on_success(self):
        (status, _data), out = self._post_with_opener(FakeResponse())
        self.assertEqual(status, 200)
        self.assertIn("event=SIGNIN_HTTP_START", out)
        self.assertIn("event=SIGNIN_HTTP_END", out)
        self.assertIn("endpoint=start", out)
        self.assertIn("outcome=http_2xx", out)
        self.assertIn("status_code=200", out)
        self.assertIn("attempt_id=abcd1234", out)
        self.assertNotIn(CONTACT, out)

    def test_http_events_on_429_carry_retry_after(self):
        headers = email.message.EmailMessage()
        headers["Content-Type"] = "application/json"
        headers["Retry-After"] = "30"
        err = urllib.error.HTTPError(
            "https://api.muse.ai/auth/send_otp", 429, "slow down",
            headers, io.BytesIO(b'{"error": "rate_limited"}'),
        )
        (status, _data), out = self._post_with_opener(err, path="/auth/send_otp")
        self.assertEqual(status, 429)
        self.assertIn("outcome=http_429", out)
        self.assertIn("retry_after_s=30", out)
        self.assertIn("endpoint=send_otp", out)

    def test_http_events_classify_dns_failure(self):
        err = urllib.error.URLError(socket.gaierror(-2, "no such host"))
        (status, _data), out = self._post_with_opener(err)
        self.assertEqual(status, 0)
        self.assertIn("outcome=dns", out)
        self.assertIn("status_code=0", out)
        self.assertNotIn("no such host", out)


if __name__ == "__main__":
    unittest.main()
