"""FIX-PASS-005: the sign-in success gate is any 2xx, not exactly 200.

Root cause (on-device logcat, LAUNCHER-006 attempt 8db71afe,
2026-12-29 22:12:56): POST /auth/start returned HTTP 201, begin()
required status == 200, so it reported the step rejected, cleared
the session, and never called /auth/send_otp — no code email was
ever sent. The service answers 201 Created on success for at least
/auth/start; the 200-only gate was our own assumption (the vendored
SDK never calls these endpoints).

These tests pin the widened gate at every step AND that the
fail-closed body shape checks are untouched: a 201 with a malformed
body is still rejected exactly like a 200 with a malformed body.
HTTP and the SDK verify call are faked, same harness as
test_hatch_login.py. No network is touched.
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
    def __init__(self, script):
        self.script = script
        self.calls = []

    def post(self, path, body, bearer=None):
        self.calls.append(path)
        return self.script.get(path, (404, {}))


GOOD_MINT_201 = (
    201,
    {
        "access_token": "a" * 40,
        "refresh_token": "r" * 40,
        "token_type": "device",
        "username": "tester",
    },
)

# FIX-PASS-007: reference-contract bodies — the 2xx gate tests now
# carry each step's required field (start: access_token; send_otp:
# auth_state; confirm: abra/frl credentials), since a 2xx missing
# its field is a fail-closed rejection under the current contract.
TEMP_BODY = {"access_token": "t" * 40}
AUTH_BODY = {"auth_state": "state-1"}
SESSION_BODY = {"abra_access_token": "b" * 40}


class SuccessGate2xxTest(unittest.TestCase):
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

    def _script(self, start=(200, TEMP_BODY), send_otp=(200, AUTH_BODY),
                confirm=(200, SESSION_BODY), mint=GOOD_MINT_201):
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

    def _begin(self, script):
        self.session.http = FakeHttp(script)
        return hatch_login.begin_sign_in(self.state_dir, "person@example.com")

    # -- the regression itself --------------------------------------

    def test_start_201_proceeds_to_send_otp(self):
        result = self._begin(self._script(start=(201, TEMP_BODY)))
        self.assertEqual(result, "otp_sent")
        self.assertEqual(
            self.session.http.calls, ["/auth/start", "/auth/send_otp"]
        )

    def test_send_otp_201_yields_otp_sent(self):
        result = self._begin(self._script(send_otp=(201, AUTH_BODY)))
        self.assertEqual(result, "otp_sent")

    def test_start_201_and_send_otp_201_both_accepted(self):
        result = self._begin(
            self._script(start=(201, TEMP_BODY), send_otp=(201, AUTH_BODY))
        )
        self.assertEqual(result, "otp_sent")

    def test_signin_response_diag_reports_accepted_for_201(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result = self._begin(self._script(start=(201, TEMP_BODY)))
        self.assertEqual(result, "otp_sent")
        out = buf.getvalue()
        self.assertIn("event=SIGNIN_RESPONSE", out)
        self.assertIn("step=start", out)
        self.assertIn("outcome=accepted", out)
        self.assertNotIn("step=start outcome=rejected", out)

    # -- non-2xx behavior is unchanged -------------------------------

    def test_start_4xx_still_rejected_and_session_cleared(self):
        result = self._begin(self._script(start=(403, {})))
        self.assertEqual(result, "error:rejected")
        self.assertIsNone(self.session.contact)
        self.assertIsNone(self.session.temp_token)
        # send_otp must never be attempted after a rejected start.
        self.assertEqual(self.session.http.calls, ["/auth/start"])

    def test_send_otp_4xx_still_rejected_and_session_cleared(self):
        result = self._begin(self._script(send_otp=(400, {})))
        self.assertEqual(result, "error:rejected")
        self.assertIsNone(self.session.contact)

    def test_start_3xx_is_not_success(self):
        result = self._begin(self._script(start=(302, {})))
        self.assertEqual(result, "error:rejected")
        self.assertEqual(self.session.http.calls, ["/auth/start"])

    # -- confirm / mint accept 2xx, shape checks intact ---------------

    def test_confirm_and_mint_201_pair(self):
        self._stage()
        script = self._script(confirm=(201, SESSION_BODY))
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "paired"
        )
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["access_token"], "a" * 40)
        self.assertEqual(record["token_type"], "device")

    def test_mint_201_with_user_token_type_is_rejected(self):
        self._stage()
        bad = (
            201,
            {
                "access_token": "a" * 40,
                "refresh_token": "r" * 40,
                "token_type": "user",
            },
        )
        self.assertEqual(self._begin(self._script(mint=bad)), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"),
            "error:rejected",
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_mint_201_missing_refresh_token_is_rejected(self):
        self._stage()
        bad = (201, {"access_token": "a" * 40, "token_type": "device"})
        self.assertEqual(self._begin(self._script(mint=bad)), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"),
            "error:rejected",
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_confirm_201_without_credentials_is_no_token(self):
        # N-04 guard intact at 2xx (FIX-PASS-007 restatement): a
        # success-shaped confirm with no abra/frl credentials is a
        # protocol error, never a mint opportunity.
        self._stage()
        script = self._script(confirm=(201, {}))
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"),
            "error:no_token",
        )

    # -- two-factor steps accept 2xx too ------------------------------

    def test_two_factor_send_and_confirm_201_pair(self):
        self._stage()
        script = self._script(
            confirm=(201, {
                "two_factor_required": True,
                "two_factor_methods": [{"method_id": "sms"}],
                "two_factor_state": "tf-state",
            })
        )
        script["/auth/two_factor/send_code"] = (201, {})
        script["/auth/two_factor"] = (201, SESSION_BODY)
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"),
            "two_factor_required",
        )
        self.assertEqual(hatch_login.send_two_factor(self.state_dir, 0),
                         "otp_sent")
        self.assertEqual(
            hatch_login.finish_two_factor(self.state_dir, "654321"),
            "paired",
        )


if __name__ == "__main__":
    unittest.main()
