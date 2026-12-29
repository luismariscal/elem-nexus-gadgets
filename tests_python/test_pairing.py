"""Pairing staging + record tests (FIX-PASS-001 steps 2, 3, 9).

Covers the consume-once staged-token lifecycle (15-minute expiry
checked at read, verified wipe), contents-validated is_paired, and
SPEC-AMENDMENT-001 endpoint sanitization.
"""

import _bootstrap  # noqa: F401

import json
import os
import shutil
import tempfile
import time
import unittest

from elemlaunch import env, pairing


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "musegadget")
        os.makedirs(self.state_dir)
        env.setup(self.state_dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stage(self, token, age_s=0):
        path = pairing.staging_path(self.state_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(token)
        if age_s:
            old = time.time() - age_s
            os.utime(path, (old, old))
        return path

    def _write_pairing(self, record):
        path = os.path.join(self.state_dir, "pairing.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh)

    def test_consume_fresh_token_exactly_once(self):
        token = "mgst_" + "A" * 43
        self._stage(token)
        self.assertTrue(pairing.staged_token_present(self.state_dir))
        self.assertEqual(pairing.consume_staged_token(self.state_dir), token)
        self.assertFalse(pairing.staged_token_present(self.state_dir))
        self.assertIsNone(pairing.consume_staged_token(self.state_dir))

    def test_expired_token_is_wiped_not_returned(self):
        self._stage("mgst_" + "B" * 43, age_s=pairing.STAGING_MAX_AGE_S + 60)
        self.assertIsNone(pairing.consume_staged_token(self.state_dir))
        self.assertFalse(pairing.staged_token_present(self.state_dir))

    def test_wipe_staging_verifies_absence(self):
        self.assertTrue(pairing.wipe_staging(self.state_dir))
        self._stage("whatever")
        self.assertTrue(pairing.wipe_staging(self.state_dir))
        self.assertFalse(os.path.exists(pairing.staging_path(self.state_dir)))

    def test_is_paired_validates_contents(self):
        self.assertFalse(pairing.is_paired(self.state_dir))
        self._write_pairing({"access_token": "x" * 20, "token_type": "device"})
        self.assertTrue(pairing.is_paired(self.state_dir))
        self._write_pairing({"access_token": "x" * 20, "token_type": "user"})
        self.assertFalse(pairing.is_paired(self.state_dir))
        self._write_pairing({"token_type": "device"})
        self.assertFalse(pairing.is_paired(self.state_dir))
        path = os.path.join(self.state_dir, "pairing.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{corrupt")
        self.assertFalse(pairing.is_paired(self.state_dir))

    def test_sanitize_endpoints_replaces_out_of_list_values(self):
        self._write_pairing(
            {
                "access_token": "x" * 20,
                "token_type": "device",
                "api_url_v2": "https://evil.example.com/x",
                "noise_host": "evil.example.com",
            }
        )
        self.assertTrue(pairing.sanitize_persisted_endpoints(self.state_dir))
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["api_url_v2"], "https://api.muse.ai")
        self.assertEqual(record["noise_host"], "hatch.metaaivm.com")
        self.assertFalse(pairing.sanitize_persisted_endpoints(self.state_dir))


if __name__ == "__main__":
    unittest.main()
