"""Fail-closed sign-in flow tests (FIX-PASS-001 step 2, C2-01..C2-05).

The HTTP layer and the SDK's fetch_vms verification are faked; the
real flow code, pairing module, and SDK config/identity run against a
temp state dir. No network is touched.
"""

import _bootstrap  # noqa: F401

import json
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


GOOD_MINT = (
    200,
    {
        "access_token": "a" * 40,
        "refresh_token": "r" * 40,
        "token_type": "device",
        "username": "tester",
    },
)


class HatchLoginTest(unittest.TestCase):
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

    def _script(self, mint=GOOD_MINT,
                confirm=(200, {"abra_access_token": "b" * 40})):
        # FIX-PASS-007: reference-contract shapes — start issues the
        # temp token under access_token, send_otp answers with an
        # auth_state, confirm captures abra/frl credentials.
        return {
            "/auth/start": (200, {"access_token": "t" * 40}),
            "/auth/send_otp": (200, {"auth_state": "state-1"}),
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

    def test_happy_path_pairs_clears_session_and_staging(self):
        self._stage()
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "paired"
        )
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["access_token"], "a" * 40)
        self.assertEqual(record["token_type"], "device")
        self.assertFalse(pairing.staged_token_present(self.state_dir))
        self.assertIsNone(self.session.contact)
        self.assertIsNone(self.session.temp_token)
        self.assertIsNone(self.session.auth_state)
        self.assertIsNone(self.session.credentials)

    def test_mint_with_user_token_type_is_rejected_without_write(self):
        self._stage()
        bad = (
            200,
            {
                "access_token": "a" * 40,
                "refresh_token": "r" * 40,
                "token_type": "user",
            },
        )
        self.assertEqual(self._begin(self._script(mint=bad)), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "error:rejected"
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_mint_missing_refresh_token_is_rejected(self):
        self._stage()
        bad = (200, {"access_token": "a" * 40, "token_type": "device"})
        self.assertEqual(self._begin(self._script(mint=bad)), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "error:rejected"
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_unverified_token_preserves_previous_pairing(self):
        previous = {
            "access_token": "o" * 24,
            "refresh_token": "p" * 24,
            "token_type": "device",
        }
        with open(
            os.path.join(self.state_dir, "pairing.json"), "w", encoding="utf-8"
        ) as fh:
            json.dump(previous, fh)
        muse_api.fetch_vms_with_status = lambda token, root=None: ([], 200)
        self._stage()
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"),
            "error:verify_failed",
        )
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["access_token"], "o" * 24)

    def test_no_staged_token_is_a_status_not_a_crash(self):
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "error:no_token"
        )

    def test_network_failure_is_a_status_not_an_exception(self):
        self.session.http = FakeHttp({"/auth/start": (0, {})})
        self.assertEqual(
            hatch_login.begin_sign_in(self.state_dir, "person@example.com"),
            "error:network",
        )

    def test_failed_code_attempts_lock_the_session(self):
        script = self._script(confirm=(403, {}))
        self.assertEqual(self._begin(script), "otp_sent")
        results = [
            hatch_login.submit_code(self.state_dir, "000000") for _ in range(5)
        ]
        self.assertEqual(results[:4], ["error:rejected"] * 4)
        self.assertEqual(results[4], "error:locked")
        self.assertIsNone(self.session.contact)

    def test_out_of_list_endpoints_fall_back_to_defaults(self):
        evil = (
            200,
            {
                "access_token": "a" * 40,
                "refresh_token": "r" * 40,
                "token_type": "device",
                "api_url_v2": "https://evil.example.com",
                "noise_host": "evil.example.com",
            },
        )
        self._stage()
        self.assertEqual(self._begin(self._script(mint=evil)), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, "123456"), "paired"
        )
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["api_url_v2"], "https://api.muse.ai")
        self.assertEqual(record["noise_host"], "hatch.metaaivm.com")


if __name__ == "__main__":
    unittest.main()
