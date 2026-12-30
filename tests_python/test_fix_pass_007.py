"""FIX-PASS-007 (LAUNCHER-009): the sign-in flow speaks the
reference contract.

The contract source is Connor Rhodes' muse-launcher hatch_login
(adapted from jmccardle/hatch-login, Apache-2.0), read in full
before this pass; our passes 001-006 had invented different
request shapes at nearly every step and the live API refused
them in sequence. These tests pin the reference wire shapes
EXACTLY — full request bodies and bearers per step — together
with this file's fail-closed hardening: a 2xx missing its
required field is a protocol failure, the mint still verifies
before it saves, and no credential value ever reaches a
diagnostic line.

HTTP and the SDK verify call are faked; the real identity
derivation runs, so device_id assertions compare against the
SDK's own node id for the temp state dir. No network is touched.
"""

import _bootstrap  # noqa: F401

import contextlib
import io
import os
import shutil
import tempfile
import unittest
import uuid

from elemlaunch import env, hatch_login, pairing
from musegadget import identity, muse_api


class RecordingHttp:
    """Fake _Http: records (path, body, bearer) per call and
    replies from the script. A script value may be a list, consumed
    one reply per call (the mint candidate walk)."""

    def __init__(self, script):
        self.script = script
        self.calls = []

    def post(self, path, body, bearer=None):
        self.calls.append(
            {"path": path, "body": dict(body), "bearer": bearer}
        )
        spec = self.script.get(path, (404, {}))
        if isinstance(spec, list):
            spec = spec.pop(0)
        return spec

    def by_path(self, path):
        return [call for call in self.calls if call["path"] == path]

    def paths(self):
        return [call["path"] for call in self.calls]


CONTACT = "person@example.com"
CODE = "123456"
TF_CODE = "654321"
TEMP_TOKEN = "t" * 40
AUTH_STATE = "auth-state-7f3"
TF_STATE = "tf-state-9q2"
ABRA = "b" * 40
FRL = "f" * 40
STAGED = "mgst_" + "T" * 43

GOOD_MINT_BODY = {
    "access_token": "a" * 40,
    "refresh_token": "r" * 40,
    "token_type": "device",
    "username": "tester",
}

METHODS = [
    {"method_id": "sms", "name": "Text message"},
    {"method_id": "email", "name": "Email"},
]


class ReferenceContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_dir = os.path.join(self.tmp, "musegadget")
        os.makedirs(self.state_dir)
        env.setup(self.state_dir)
        self.session = hatch_login._session(self.state_dir)
        self.node_id = identity.load_or_create().node_id
        self._real_fetch = muse_api.fetch_vms_with_status
        muse_api.fetch_vms_with_status = (
            lambda token, root=None: ([{"id": "vm-1"}], 200)
        )

    def tearDown(self):
        muse_api.fetch_vms_with_status = self._real_fetch
        hatch_login._sessions.pop(self.state_dir, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _script(self, start=(200, {"access_token": TEMP_TOKEN}),
                send_otp=(200, {"auth_state": AUTH_STATE, "flow": "email"}),
                confirm=(200, {"abra_access_token": ABRA}),
                mint=(200, GOOD_MINT_BODY)):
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
            fh.write(STAGED)

    def _begin(self, script):
        self.session.http = RecordingHttp(script)
        return hatch_login.begin_sign_in(self.state_dir, CONTACT)

    def _waterfall(self):
        start = self.session.http.by_path("/auth/start")
        self.assertEqual(len(start), 1)
        return start[0]["body"]["waterfall_id"]

    # -- happy path: exact bodies and bearers -------------------------

    def test_happy_path_exact_bodies_and_bearers(self):
        self._stage()
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(self.session.flow, "email")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        waterfall = self._waterfall()
        # The waterfall id is a real uuid4, one per sign-in session.
        self.assertEqual(str(uuid.UUID(waterfall)), waterfall)
        start, send, confirm, mint = (
            self.session.http.by_path(path)[0]
            for path in (
                "/auth/start", "/auth/send_otp",
                "/auth/confirm_otp", "/device_token/mint",
            )
        )
        self.assertEqual(
            start["body"],
            {"device_id": self.node_id, "waterfall_id": waterfall},
        )
        self.assertIsNone(start["bearer"])
        self.assertNotIn(CONTACT, str(start["body"].values()))
        self.assertEqual(
            send["body"],
            {
                "contact_point": CONTACT,
                "device_id": self.node_id,
                "waterfall_id": waterfall,
            },
        )
        self.assertEqual(send["bearer"], TEMP_TOKEN)
        self.assertEqual(
            confirm["body"],
            {
                "auth_state": AUTH_STATE,
                "otp_code": CODE,
                "device_id": self.node_id,
                "waterfall_id": waterfall,
            },
        )
        self.assertEqual(confirm["bearer"], TEMP_TOKEN)
        self.assertEqual(
            mint["body"],
            {"device_id": self.node_id, "sdk_token": STAGED},
        )
        self.assertEqual(mint["bearer"], ABRA)
        # The existing record machinery wrote the pairing, and the
        # staged token was consumed exactly once, at mint.
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(set(record), set(hatch_login.PAIRING_KEYS))
        self.assertEqual(record["access_token"], "a" * 40)
        self.assertEqual(record["token_type"], "device")
        self.assertFalse(pairing.staged_token_present(self.state_dir))

    def test_waterfall_id_is_fresh_per_begin(self):
        # One shared fake across both begins, so both start calls
        # are on the same record.
        self.session.http = RecordingHttp(self._script())
        self.assertEqual(
            hatch_login.begin_sign_in(self.state_dir, CONTACT),
            "otp_sent",
        )
        self.assertEqual(
            hatch_login.begin_sign_in(self.state_dir, CONTACT),
            "otp_sent",
        )
        starts = self.session.http.by_path("/auth/start")
        self.assertEqual(len(starts), 2)
        self.assertNotEqual(
            starts[0]["body"]["waterfall_id"],
            starts[1]["body"]["waterfall_id"],
        )

    def test_frl_only_credentials_mint_with_frl(self):
        self._stage()
        script = self._script(confirm=(200, {"frl_access_token": FRL}))
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        mint = self.session.http.by_path("/device_token/mint")
        self.assertEqual(len(mint), 1)
        self.assertEqual(mint[0]["bearer"], FRL)

    # -- mint candidate walk ------------------------------------------

    def test_mint_falls_back_to_frl_on_abra_401(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "abra_access_token": ABRA,
                "frl_access_token": FRL,
            }),
            mint=[(401, {}), (200, GOOD_MINT_BODY)],
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        bearers = [
            call["bearer"]
            for call in self.session.http.by_path("/device_token/mint")
        ]
        self.assertEqual(bearers, [ABRA, FRL])

    def test_mint_unwraps_payload_body(self):
        self._stage()
        script = self._script(
            mint=(200, {"payload": dict(GOOD_MINT_BODY)})
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE), "paired"
        )
        record = pairing.load_pairing_record(self.state_dir)
        self.assertEqual(record["access_token"], "a" * 40)

    def test_mint_401_on_all_candidates_is_rejected(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "abra_access_token": ABRA,
                "frl_access_token": FRL,
            }),
            mint=[(401, {}), (401, {})],
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:rejected",
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_mint_non_401_failure_does_not_fall_back(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "abra_access_token": ABRA,
                "frl_access_token": FRL,
            }),
            mint=[(500, {}), (200, GOOD_MINT_BODY)],
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:rejected",
        )
        self.assertEqual(
            len(self.session.http.by_path("/device_token/mint")), 1
        )

    # -- fail-closed shapes -------------------------------------------

    def test_start_2xx_without_temp_token_stops_the_flow(self):
        result = self._begin(self._script(start=(201, {"tos": "x"})))
        self.assertEqual(result, "error:no_token")
        self.assertEqual(self.session.http.paths(), ["/auth/start"])
        self.assertIsNone(self.session.temp_token)

    def test_send_otp_2xx_without_auth_state_is_no_token(self):
        result = self._begin(self._script(send_otp=(200, {})))
        self.assertEqual(result, "error:no_token")
        self.assertEqual(
            self.session.http.paths(), ["/auth/start", "/auth/send_otp"]
        )
        self.assertIsNone(self.session.auth_state)
        # And there is no session to confirm against afterwards.
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:rejected",
        )
        self.assertNotIn(
            "/auth/confirm_otp", self.session.http.paths()
        )

    def test_confirm_2xx_without_credentials_is_no_token(self):
        self._stage()
        script = self._script(
            confirm=(200, {"checkpoint_required": True})
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:no_token",
        )
        self.assertNotIn(
            "/device_token/mint", self.session.http.paths()
        )
        self.assertIsNone(pairing.load_pairing_record(self.state_dir))

    def test_confirm_2xx_with_malformed_credentials_is_no_token(self):
        self._stage()
        script = self._script(
            confirm=(200, {"abra_access_token": "short"})
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:no_token",
        )

    # -- two-factor path ------------------------------------------------

    def _two_factor_script(self, **overrides):
        script = self._script(
            confirm=(200, {
                "two_factor_required": True,
                "two_factor_methods": [dict(m) for m in METHODS],
                "two_factor_state": TF_STATE,
            })
        )
        script["/auth/two_factor/send_code"] = (200, {})
        script["/auth/two_factor"] = (
            200, {"frl_access_token": FRL}
        )
        script.update(overrides)
        return script

    def test_two_factor_path_exact_bodies_and_bearers(self):
        self._stage()
        self.assertEqual(
            self._begin(self._two_factor_script()), "otp_sent"
        )
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "two_factor_required",
        )
        waterfall = self._waterfall()
        # Index 1 selects the SECOND method, like the reference's
        # send_two_factor(index) -> methods[index].method_id.
        self.assertEqual(
            hatch_login.send_two_factor(self.state_dir, 1), "otp_sent"
        )
        send_code = self.session.http.by_path(
            "/auth/two_factor/send_code"
        )[0]
        self.assertEqual(
            send_code["body"],
            {
                "device_id": self.node_id,
                "method_id": "email",
                "two_factor_state": TF_STATE,
                "waterfall_id": waterfall,
            },
        )
        self.assertEqual(send_code["bearer"], TEMP_TOKEN)
        self.assertEqual(
            hatch_login.finish_two_factor(self.state_dir, TF_CODE),
            "paired",
        )
        finish = self.session.http.by_path("/auth/two_factor")[0]
        self.assertEqual(
            finish["body"],
            {
                "code": TF_CODE,
                "device_id": self.node_id,
                "method_id": "email",
                "two_factor_state": TF_STATE,
                "waterfall_id": waterfall,
            },
        )
        self.assertEqual(finish["bearer"], TEMP_TOKEN)
        mint = self.session.http.by_path("/device_token/mint")[0]
        self.assertEqual(mint["bearer"], FRL)

    def test_two_factor_branch_with_empty_methods_is_rejected(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "two_factor_required": True,
                "two_factor_methods": [],
                "two_factor_state": TF_STATE,
            })
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:rejected",
        )

    def test_two_factor_branch_without_state_is_rejected(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "two_factor_required": True,
                "two_factor_methods": [dict(m) for m in METHODS],
            })
        )
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "error:rejected",
        )

    def test_send_two_factor_guards(self):
        self._stage()
        # No two-factor branch yet: rejected without any HTTP call.
        self.assertEqual(self._begin(self._script()), "otp_sent")
        self.assertEqual(
            hatch_login.send_two_factor(self.state_dir, 0),
            "error:rejected",
        )
        self.assertNotIn(
            "/auth/two_factor/send_code", self.session.http.paths()
        )
        # In the branch: an out-of-range index is rejected, still
        # without a call; the valid index then works.
        self.assertEqual(
            self._begin(self._two_factor_script()), "otp_sent"
        )
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "two_factor_required",
        )
        self.assertEqual(
            hatch_login.send_two_factor(self.state_dir, 5),
            "error:rejected",
        )
        self.assertNotIn(
            "/auth/two_factor/send_code", self.session.http.paths()
        )
        self.assertEqual(
            hatch_login.send_two_factor(self.state_dir, 0), "otp_sent"
        )

    def test_two_factor_method_without_id_is_rejected(self):
        self._stage()
        script = self._script(
            confirm=(200, {
                "two_factor_required": True,
                "two_factor_methods": [{"name": "Text message"}],
                "two_factor_state": TF_STATE,
            })
        )
        script["/auth/two_factor/send_code"] = (200, {})
        self.assertEqual(self._begin(script), "otp_sent")
        self.assertEqual(
            hatch_login.submit_code(self.state_dir, CODE),
            "two_factor_required",
        )
        self.assertEqual(
            hatch_login.send_two_factor(self.state_dir, 0),
            "error:rejected",
        )
        self.assertNotIn(
            "/auth/two_factor/send_code", self.session.http.paths()
        )

    # -- diagnostics: presence bools + no secrets -----------------------

    def test_diag_presence_bools_and_no_secret_values(self):
        self._stage()
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            self.session.http = RecordingHttp(
                self._two_factor_script()
            )
            self.assertEqual(
                hatch_login.begin_sign_in(self.state_dir, CONTACT),
                "otp_sent",
            )
            self.assertEqual(
                hatch_login.submit_code(self.state_dir, CODE),
                "two_factor_required",
            )
            self.assertEqual(
                hatch_login.send_two_factor(self.state_dir, 0),
                "otp_sent",
            )
            self.assertEqual(
                hatch_login.finish_two_factor(self.state_dir, TF_CODE),
                "paired",
            )
        out = buf.getvalue()
        self.assertIn("temp_token_present=true", out)
        self.assertIn("auth_state_present=true", out)
        self.assertIn("credentials_present=true", out)
        for secret in (CONTACT, CODE, TF_CODE, TEMP_TOKEN, AUTH_STATE,
                       TF_STATE, ABRA, FRL, STAGED, "a" * 40):
            self.assertNotIn(secret, out)


if __name__ == "__main__":
    unittest.main()
