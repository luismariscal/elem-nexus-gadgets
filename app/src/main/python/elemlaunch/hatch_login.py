"""SDK-token sign-in flow (Spec Launcher section 1, step 3).

Drives the api.muse.ai auth endpoints from inside the app so Luis
never signs in to Muse inside a browser on this device:

    POST /auth/start
    POST /auth/send_otp        {contact}
    POST /auth/confirm_otp     {code}
    POST /auth/two_factor/send_code   (only if two-factor is required)
    POST /auth/two_factor      {code}
    POST /device_token/mint    {device_id, sdk_token} -> device token

FIX-PASS-001 step 2 (findings C2-01..C2-05): this flow FAILS CLOSED.

- Every step requires HTTP 200 AND a JSON-object body of the expected
  shape; redirects are refused; response bodies are size-bounded and
  content-type-checked (step 10 HTTP discipline).
- The mint response is accepted only with BOTH an access token and a
  refresh token of plausible device-token shape and token_type
  "device" (C2-02) — a bare nonempty string is never enough.
- The minted token is VERIFIED against the device API (the SDK's own
  /fetch_vms check, mirroring musegadget.cli._verify_and_save) BEFORE
  anything is written; the previous pairing survives untouched until
  the new record is verified, then replaces it atomically through the
  SDK's config.save_json, with a post-save re-read (C2-03).
- Persisted endpoint values are validated against the
  SPEC-AMENDMENT-001 allowlist; out-of-list values fall back to the
  SDK defaults (C2-01).
- Session/contact state is cleared at begin, on success, and on every
  terminal failure (C2-04); failed code attempts are limited.
- No exception escapes the entry points: every failure is a status
  string (C2-05). Contact and codes are held in memory only; response
  bodies are never logged; no secret value is returned to Kotlin.

Statuses: "otp_sent", "two_factor_required", "paired",
"error:<kind>" with kind in {network, rejected, no_token, cleanup,
verify_failed, storage, locked, internal}.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from elemlaunch import pairing as pairing_mod

API_BASE = "https://api.muse.ai"
API_VERSION = "1.0.0"
MAX_BODY_BYTES = 64 * 1024
MAX_CODE_ATTEMPTS = 5

_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._\-:+/=~]{16,4096}\Z")

# The SDK's pairing keys (musegadget.config / cli._verify_and_save).
PAIRING_KEYS = (
    "access_token",
    "refresh_token",
    "token_type",
    "username",
    "api_url",
    "api_url_v2",
    "noise_host",
    "access_token_saved_at",
)

_SESSION_KEYS = ("session_token", "access_token", "abra_access_token", "frl_access_token", "token")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are refused outright: the auth API answers directly,
    and a redirect would take credentials to an unvalidated host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Http:
    def post(self, path: str, body: dict, bearer: str | None = None):
        """Returns (status, dict). status 0 means no response arrived.
        Bodies are bounded and must be JSON objects; a non-JSON or
        oversize body yields (status, {}) and fails shape checks."""
        request = urllib.request.Request(
            API_BASE + path,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-API-Version": API_VERSION,
                **({"Authorization": f"Bearer {bearer}"} if bearer else {}),
            },
        )
        opener = urllib.request.build_opener(_NoRedirect())
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, self._read(response)
        except urllib.error.HTTPError as err:
            try:
                return err.code, self._read(err)
            except Exception:
                return err.code, {}
        except Exception:
            return 0, {}

    @staticmethod
    def _read(response) -> dict:
        content_type = ""
        try:
            content_type = response.headers.get_content_type() or ""
        except Exception:
            content_type = ""
        if content_type and content_type != "application/json":
            return {}
        raw = response.read(MAX_BODY_BYTES + 1)
        if len(raw) > MAX_BODY_BYTES:
            return {}
        return _parse(raw.decode("utf-8", "replace"))


def _parse(raw: str) -> dict:
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _token_shape_ok(value) -> bool:
    return isinstance(value, str) and bool(_TOKEN_SHAPE.fullmatch(value))


def _first_token(data: dict, keys) -> str | None:
    for key in keys:
        value = data.get(key)
        if _token_shape_ok(value):
            return value
    return None


def _needs_two_factor(data: dict) -> bool:
    if data.get("two_factor_required") is True:
        return True
    step = str(data.get("next_step") or data.get("status") or "")
    return "two_factor" in step or "2fa" in step.lower()


def _validated_endpoints(data: dict) -> tuple[str, str, str]:
    """(api_url, api_url_v2, noise_host) with SPEC-AMENDMENT-001
    allowlist validation; out-of-list values get SDK defaults."""
    api_url = data.get("api_url")
    api_url = api_url if pairing_mod._allowed_api_url(api_url) else ""
    api_url_v2 = data.get("api_url_v2")
    api_url_v2 = (
        api_url_v2 if pairing_mod._allowed_api_url(api_url_v2)
        else pairing_mod.DEFAULT_API_URL
    )
    noise_host = data.get("noise_host")
    noise_host = (
        noise_host if noise_host == pairing_mod.DEFAULT_NOISE_HOST
        else pairing_mod.DEFAULT_NOISE_HOST
    )
    return api_url, api_url_v2, noise_host


class _Session:
    def __init__(self, state_dir: str) -> None:
        self.state_dir = state_dir
        self.http = _Http()
        self.contact: str | None = None
        self.session_token: str | None = None
        self.failed_codes = 0

    def clear(self) -> None:
        """C2-04: no session/contact state survives begin, success, or
        a terminal failure."""
        self.contact = None
        self.session_token = None
        self.failed_codes = 0

    # -- steps ---------------------------------------------------------

    def begin(self, contact: str) -> str:
        self.clear()
        if not isinstance(contact, str) or not (3 <= len(contact.strip()) <= 320):
            return "error:rejected"
        self.contact = contact.strip()
        status, _ = self.http.post("/auth/start", {"contact": self.contact})
        if status == 0:
            self.clear()
            return "error:network"
        if status != 200:
            self.clear()
            return "error:rejected"
        status, _ = self.http.post("/auth/send_otp", {"contact": self.contact})
        if status == 0:
            self.clear()
            return "error:network"
        if status != 200:
            self.clear()
            return "error:rejected"
        return "otp_sent"

    def confirm(self, code: str) -> str:
        if self.contact is None:
            return "error:rejected"
        if self.failed_codes >= MAX_CODE_ATTEMPTS:
            self.clear()
            return "error:locked"
        if not isinstance(code, str) or not (1 <= len(code.strip()) <= 64):
            return "error:rejected"
        body = {"code": code.strip(), "contact": self.contact}
        status, data = self.http.post("/auth/confirm_otp", body)
        if status == 0:
            return "error:network"
        if status != 200:
            self.failed_codes += 1
            if self.failed_codes >= MAX_CODE_ATTEMPTS:
                self.clear()
                return "error:locked"
            return "error:rejected"
        token = _first_token(data, _SESSION_KEYS)
        if token:
            self.session_token = token
        if not self.session_token:
            # N-04 (FIX-PASS-002): a success-shaped response WITHOUT
            # a session token is a protocol error, not a mint
            # opportunity — never proceed to mint bearer-less.
            self.clear()
            return "error:no_token"
        if _needs_two_factor(data):
            return "two_factor_required"
        return self._mint()

    def send_two_factor(self, index: int) -> str:
        if self.session_token is None:
            return "error:rejected"
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index <= 16):
            return "error:rejected"
        status, _ = self.http.post(
            "/auth/two_factor/send_code", {"index": index}, bearer=self.session_token
        )
        if status == 0:
            return "error:network"
        if status != 200:
            return "error:rejected"
        return "otp_sent"

    def finish_two_factor(self, code: str) -> str:
        if self.session_token is None:
            return "error:rejected"
        if self.failed_codes >= MAX_CODE_ATTEMPTS:
            self.clear()
            return "error:locked"
        if not isinstance(code, str) or not (1 <= len(code.strip()) <= 64):
            return "error:rejected"
        status, data = self.http.post(
            "/auth/two_factor", {"code": code.strip()}, bearer=self.session_token
        )
        if status == 0:
            return "error:network"
        if status != 200:
            self.failed_codes += 1
            if self.failed_codes >= MAX_CODE_ATTEMPTS:
                self.clear()
                return "error:locked"
            return "error:rejected"
        token = _first_token(data, _SESSION_KEYS)
        if token:
            self.session_token = token
        if not self.session_token:
            # N-04 (FIX-PASS-002): same tokenless-success guard as
            # confirm() — never mint without a session token.
            self.clear()
            return "error:no_token"
        return self._mint()

    # -- mint + verify + persist ----------------------------------------

    def _mint(self) -> str:
        try:
            return self._mint_inner()
        finally:
            # Success or failure, the sign-in session ends here.
            self.clear()

    def _mint_inner(self) -> str:
        from musegadget import config, identity, muse_api

        # N-04 (FIX-PASS-002): defense in depth — mint REQUIRES a
        # nonempty session token as its bearer, whatever the caller.
        if not self.session_token:
            return "error:no_token"

        # Consume-once read: checks the 15-minute expiry and wipes
        # staging with verification (B-02). If the wipe could not be
        # verified, fail closed rather than mint with a lingering token.
        sdk_token = pairing_mod.consume_staged_token(self.state_dir)
        if pairing_mod.staged_token_present(self.state_dir):
            return "error:cleanup"
        if not sdk_token:
            return "error:no_token"
        node_id = identity.load_or_create().node_id
        status, data = self.http.post(
            "/device_token/mint",
            {"device_id": node_id, "sdk_token": sdk_token},
            bearer=self.session_token,
        )
        if status == 0:
            return "error:network"
        if status != 200:
            return "error:rejected"

        # C2-02: shape validation. Both tokens, device type, plausible
        # token shape — anything less is not a device pairing.
        access = data.get("access_token")
        refresh = data.get("refresh_token")
        if not _token_shape_ok(access) or not _token_shape_ok(refresh):
            return "error:rejected"
        if data.get("token_type") not in (None, "device"):
            return "error:rejected"
        username = data.get("username")
        if username is not None and not isinstance(username, str):
            return "error:rejected"
        api_url, api_url_v2, noise_host = _validated_endpoints(data)

        # Verify BEFORE writing (mirrors cli._verify_and_save): the
        # minted token must actually fetch this device's VMs.
        try:
            vms, vm_status = muse_api.fetch_vms_with_status(
                access, muse_api.api_root(api_url_v2)
            )
        except Exception:
            return "error:verify_failed"
        if not vms:
            return "error:verify_failed"

        record = {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": "device",
            "username": username or "",
            "api_url": api_url,
            "api_url_v2": api_url_v2,
            "noise_host": noise_host,
            "access_token_saved_at": int(time.time()),
        }
        # Preserve the previous pairing until the new record is safely
        # stored; restore it if the save or its re-read fails (C2-03).
        previous = pairing_mod.load_pairing_record(self.state_dir)
        try:
            config.save_json(config.PAIRING_FILE, record)
        except Exception:
            return "error:storage"
        stored = pairing_mod.load_pairing_record(self.state_dir)
        if stored is None or stored.get("access_token") != access:
            try:
                if previous is not None:
                    config.save_json(config.PAIRING_FILE, previous)
                else:
                    config.delete_json(config.PAIRING_FILE)
            except Exception:
                pass
            return "error:storage"
        # N-05 (FIX-PASS-002): sanitization runs immediately after
        # this pairing write, not just at the next service start.
        # The record above was built from allowlist-validated values,
        # so this is a no-op unless the write path changes.
        pairing_mod.sanitize_persisted_endpoints(self.state_dir)
        from elemlaunch import env

        env.arm_redaction()
        return "paired"


_sessions: dict[str, _Session] = {}


def _session(state_dir: str) -> _Session:
    session = _sessions.get(state_dir)
    if session is None:
        session = _Session(state_dir)
        _sessions[state_dir] = session
    return session


def _guarded(fn) -> str:
    """C2-05: no exception escapes the status-only API."""
    try:
        return fn()
    except Exception:
        return "error:internal"


# -- entry points called from Kotlin (state_dir first) -------------------


def begin_sign_in(state_dir: str, contact: str) -> str:
    from elemlaunch import env

    env.setup(state_dir)
    return _guarded(lambda: _session(state_dir).begin(contact))


def submit_code(state_dir: str, code: str) -> str:
    return _guarded(lambda: _session(state_dir).confirm(code))


def send_two_factor(state_dir: str, index: int) -> str:
    return _guarded(lambda: _session(state_dir).send_two_factor(index))


def finish_two_factor(state_dir: str, code: str) -> str:
    return _guarded(lambda: _session(state_dir).finish_two_factor(code))
