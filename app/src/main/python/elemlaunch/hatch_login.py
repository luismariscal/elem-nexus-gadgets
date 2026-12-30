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

- Every step requires an HTTP 2xx status AND a JSON-object body of
  the expected shape (FIX-PASS-005: the service answers 201 Created
  on success for at least /auth/start, so the status gate is any
  2xx, never one exact code — the body shape checks remain the
  fail-closed gate); redirects are refused; response bodies are size-bounded and
  content-type-checked (step 10 HTTP discipline).
- The mint response is accepted only with BOTH an access token and a
  refresh token of plausible device-token shape and token_type
  "device" (C2-02) — a bare nonempty string is never enough.
- The minted token is VERIFIED against the device API (the SDK's own
  /fetch_vms check, mirroring musegadget.cli._verify_and_save) BEFORE
  anything is written; the previous pairing survives untouched until
  the new record is verified, then replaces it atomically through the
  SDK's config.save_json, with a post-save re-read (C2-03).
- FIX-PASS-006 (LAUNCHER-008): /auth/start's success body is now
  read for a session token (the _SESSION_KEYS family). On-device
  evidence (LAUNCHER-007, attempt db0d31bd) showed start accepted
  at 201 but the following bearer-less /auth/send_otp refused with
  HTTP 401 — the working hypothesis is that start issues the
  session token send_otp and confirm_otp expect as their Bearer.
  When start yields a token it is stored on the session and
  presented to both steps; when it yields none, both steps are
  called exactly as before (no bearer) — the new diagnostics log
  the start body's key NAMES (never values) so the hypothesis is
  settled by the next device run either way.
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
import secrets
import socket
import ssl
import sys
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


# ---------------------------------------------------------------------------
# FIX-PASS-004: label-only sign-in diagnostics.
#
# Before this pass the sign-in layer logged NOTHING, so a failed send
# was indistinguishable from throttling, a network error, or a client
# side early return. These events close that gap under the same rule
# as the rest of the overlay (Spec C1): every line is built ONLY from
# internal constant labels, integers, booleans, and a validated random
# attempt id. Contact values, codes, token values, URLs, response
# bodies, exception messages, and tracebacks are never passed here.
# Lines go to stderr with the fixed "ElemSignin: " prefix; Chaquopy
# routes Python stderr to logcat (tag python.stderr), as the service
# heartbeat already proves.
#
# This deliberately does NOT reuse elemlaunch.env.log_event: that
# sink's field allowlist (outcome/reason/count/duration_ms/command/
# state) cannot carry this schema's fields. The sanitizer below is
# the guard instead — a value that is not an int, a bool, or a short
# safe-token string is dropped, never rendered.
# ---------------------------------------------------------------------------

_SAFE_LABEL = re.compile(r"[A-Za-z0-9_.\-]{1,48}\Z")
_ATTEMPT_ID_SHAPE = re.compile(r"[A-Za-z0-9_\-]{1,32}\Z")

# Endpoint paths are internal constants; only these short labels are
# ever logged, never the URL itself.
_ENDPOINT_LABELS = {
    "/auth/start": "start",
    "/auth/send_otp": "send_otp",
    "/auth/confirm_otp": "confirm_otp",
    "/auth/two_factor/send_code": "two_factor_send",
    "/auth/two_factor": "two_factor",
    "/device_token/mint": "mint",
}

# The only server-supplied strings that may be logged: an `error` /
# `code` field from an auth response is emitted only when it is
# exactly one of these known labels.
_SERVER_ERROR_LABELS = frozenset({
    "rate_limited",
    "too_many_attempts",
    "too_many_requests",
    "invalid_request",
    "invalid_code",
    "code_expired",
    "unauthorized",
    "forbidden",
    "not_found",
    "conflict",
    "server_error",
    "service_unavailable",
})


def _new_attempt_id() -> str:
    """Random per-flow correlation id. Carries no user data."""
    return secrets.token_hex(4)


def _valid_attempt_id(value) -> str | None:
    if isinstance(value, str) and _ATTEMPT_ID_SHAPE.fullmatch(value):
        return value
    return None


def _diag(event: str, attempt_id: str | None = None, **fields) -> None:
    """Emit one label-only diagnostic line. Never raises."""
    try:
        parts = ["ElemSignin:", f"event={event}"]
        aid = _valid_attempt_id(attempt_id)
        if aid is not None:
            parts.append(f"attempt_id={aid}")
        for key in sorted(fields):
            value = fields[key]
            if isinstance(value, bool):
                rendered = "true" if value else "false"
            elif isinstance(value, int):
                rendered = str(value)
            elif isinstance(value, str) and _SAFE_LABEL.fullmatch(value):
                rendered = value
            else:
                continue  # Unrenderable value: drop the field entirely.
            parts.append(f"{key}={rendered}")
        print(" ".join(parts), file=sys.stderr, flush=True)
    except Exception:
        pass  # Diagnostics must never break the flow they observe.


def _server_error_label(data: dict) -> str:
    """Allowlisted server error label from a response body, or 'none'.
    The body itself is never logged — only the matched label."""
    if isinstance(data, dict):
        for key in ("error", "code", "error_code"):
            value = data.get(key)
            if isinstance(value, str) and value in _SERVER_ERROR_LABELS:
                return value
    return "none"


def _response_key_names(data) -> list[str]:
    """FIX-PASS-006: sorted top-level key NAMES of a response body
    that are safe to log as labels. Keys are protocol field names,
    never values; a key that is not a short safe token is dropped
    silently. This exists to settle which fields /auth/start
    actually returns — the values stay unlogged either way."""
    if not isinstance(data, dict):
        return []
    return sorted(
        key
        for key in data
        if isinstance(key, str) and _SAFE_LABEL.fullmatch(key)
    )


def _diag_response_keys(attempt_id, step: str, data) -> None:
    """One SIGNIN_RESPONSE_KEYS line per safe key name of a response
    body (see _response_key_names). Never raises (via _diag)."""
    for key_name in _response_key_names(data):
        _diag(
            "SIGNIN_RESPONSE_KEYS", attempt_id,
            step=step, key_name=key_name,
        )


def _http_outcome(status: int, exc_kind: str | None) -> str:
    if status == 0:
        return exc_kind or "io"
    if status == 429:
        return "http_429"
    if 200 <= status < 300:
        return "http_2xx"
    if 400 <= status < 500:
        return "http_4xx"
    if 500 <= status < 600:
        return "http_5xx"
    return "http_other"


def _is_success(status: int) -> bool:
    """FIX-PASS-005: the acceptance gate for every sign-in step. The
    auth service returns 201 Created on success for at least
    /auth/start, so success is any 2xx — never one exact code. This
    widens ONLY the status gate; every fail-closed body shape check
    at the steps below is unchanged."""
    return 200 <= status < 300


def _exc_kind(err: BaseException) -> str:
    """Exception CLASS only, bucketed — never the message."""
    reason = err.reason if isinstance(err, urllib.error.URLError) else err
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, ssl.SSLError):
        return "tls"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    return "io"


def _retry_after_s(headers) -> int | None:
    """Retry-After as integer seconds only; HTTP-date forms and
    implausible values are dropped rather than logged raw."""
    try:
        raw = headers.get("Retry-After") if headers is not None else None
    except Exception:
        return None
    if isinstance(raw, int) and 0 <= raw <= 86400:
        return raw
    if isinstance(raw, str) and raw.isdigit() and int(raw) <= 86400:
        return int(raw)
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are refused outright: the auth API answers directly,
    and a redirect would take credentials to an unvalidated host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _Http:
    def __init__(self) -> None:
        # Set by the owning _Session so HTTP events join the flow's
        # attempt id. Never a credential.
        self.attempt_id: str | None = None

    def post(self, path: str, body: dict, bearer: str | None = None):
        """Returns (status, dict). status 0 means no response arrived.
        Bodies are bounded and must be JSON objects; a non-JSON or
        oversize body yields (status, {}) and fails shape checks.

        FIX-PASS-004: emits SIGNIN_HTTP_START / SIGNIN_HTTP_END around
        the exchange. Instrumentation only — request shape, endpoint,
        and the return contract are unchanged."""
        label = _ENDPOINT_LABELS.get(path, "other")
        _diag("SIGNIN_HTTP_START", self.attempt_id, endpoint=label)
        started = time.monotonic()
        status, data, exc_kind, retry_after_s = self._exchange(path, body, bearer)
        fields = {
            "endpoint": label,
            "outcome": _http_outcome(status, exc_kind),
            "status_code": status,
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
        if retry_after_s is not None:
            fields["retry_after_s"] = retry_after_s
        _diag("SIGNIN_HTTP_END", self.attempt_id, **fields)
        return status, data

    def _exchange(self, path: str, body: dict, bearer: str | None = None):
        """The exchange itself. Returns (status, dict, exc_kind,
        retry_after_s); exc_kind classifies a no-response failure by
        exception class only."""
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
                return response.status, self._read(response), None, _retry_after_s(
                    response.headers
                )
        except urllib.error.HTTPError as err:
            retry = _retry_after_s(err.headers)
            try:
                return err.code, self._read(err), None, retry
            except Exception:
                return err.code, {}, None, retry
        except Exception as err:
            return 0, {}, _exc_kind(err), None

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


def _confirm_end_outcome(result: str, session_present: bool, mint_token_state):
    """Map a confirm-path result string onto the SIGNIN_CONFIRM_END
    outcome vocabulary. `detail` carries the flow's own error kind so
    nothing is lost where the vocabularies don't line up."""
    if result == "paired":
        return "minted", "ok"
    if not session_present:
        return "no_session", "no_session"
    if result == "error:no_token" and mint_token_state == "expired":
        return "token_expired", "token_expired"
    if result == "error:rejected":
        return "bad_code", "rejected"
    if result == "error:locked":
        return "bad_code", "locked"
    kind = result.split(":", 1)[1] if result.startswith("error:") else "internal"
    if not _SAFE_LABEL.fullmatch(kind):
        kind = "internal"
    return "http_error", kind


class _Session:
    def __init__(self, state_dir: str) -> None:
        self.state_dir = state_dir
        self.http = _Http()
        self.contact: str | None = None
        self.session_token: str | None = None
        self.failed_codes = 0
        # FIX-PASS-004 diagnostics state: a random attempt id and the
        # begin() timestamp join the send->confirm events of one flow;
        # _mint_token_state records what the mint-time token check
        # found (ok/absent/expired) so SIGNIN_CONFIRM_END can name it
        # after _mint has already consumed (and wiped) the staging.
        self.attempt_id: str | None = None
        self.created_at: float | None = None
        self._mint_token_state: str | None = None

    def clear(self) -> None:
        """C2-04: no session/contact state survives begin, success, or
        a terminal failure."""
        self.contact = None
        self.session_token = None
        self.failed_codes = 0
        self.attempt_id = None
        self.created_at = None

    # -- diagnostics helpers (FIX-PASS-004) ------------------------------

    def _token_diag(self) -> tuple[bool, float | None]:
        """(staged token present, staged age in seconds) — presence
        and age only, never the value."""
        present = pairing_mod.staged_token_present(self.state_dir)
        age = pairing_mod.staged_token_age_s(self.state_dir)
        return present, age

    @staticmethod
    def _age_field(age: float | None) -> int:
        return int(age) if age is not None else -1

    def _adopt_attempt(self, attempt_id) -> str:
        """The session's own attempt id (set by begin) is
        authoritative; a caller-supplied id is adopted only when the
        session has none, and a fresh one is minted as a last resort."""
        attempt = (
            self.attempt_id
            or _valid_attempt_id(attempt_id)
            or _new_attempt_id()
        )
        self.http.attempt_id = attempt
        return attempt

    # -- steps ---------------------------------------------------------

    def begin(self, contact: str, attempt_id: str | None = None) -> str:
        self.clear()
        self.attempt_id = _valid_attempt_id(attempt_id) or _new_attempt_id()
        self.created_at = time.time()
        self.http.attempt_id = self.attempt_id
        # SIGNIN_VALIDATION: every early return is logged, especially
        # the validation failures that used to be silent.
        token_present, token_age = self._token_diag()
        email_present = isinstance(contact, str) and bool(contact.strip())
        if not email_present:
            validation = "empty"
        elif not (3 <= len(contact.strip()) <= 320):
            validation = "malformed"
        else:
            validation = "ok"
        _diag(
            "SIGNIN_VALIDATION", self.attempt_id,
            step="begin", outcome=validation,
            email_present=email_present, token_present=token_present,
            token_age_s=self._age_field(token_age),
        )
        if validation != "ok":
            return "error:rejected"
        self.contact = contact.strip()
        status, data = self.http.post("/auth/start", {"contact": self.contact})
        # FIX-PASS-006: start may issue the session token the later
        # steps expect as their Bearer (see header note). Extract it
        # with the same shape discipline confirm uses; when start
        # yields none, the flow proceeds exactly as before,
        # bearer-less — never a failure in itself.
        start_token = (
            _first_token(data, _SESSION_KEYS) if _is_success(status) else None
        )
        if start_token:
            self.session_token = start_token
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="start",
            outcome="accepted" if _is_success(status) else "rejected",
            error_label=_server_error_label(data),
            start_token_present=start_token is not None,
        )
        _diag_response_keys(self.attempt_id, "start", data)
        if status == 0:
            self.clear()
            return "error:network"
        if not _is_success(status):
            self.clear()
            return "error:rejected"
        send_bearer = self.session_token
        status, data = self.http.post(
            "/auth/send_otp", {"contact": self.contact}, bearer=send_bearer
        )
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="send_otp",
            outcome="accepted" if _is_success(status) else "rejected",
            error_label=_server_error_label(data),
            bearer_present=send_bearer is not None,
        )
        if status == 0:
            self.clear()
            return "error:network"
        if not _is_success(status):
            self.clear()
            return "error:rejected"
        return "otp_sent"

    def confirm(self, code: str, attempt_id: str | None = None) -> str:
        attempt = self._adopt_attempt(attempt_id)
        session_present = self.contact is not None
        session_age_s = (
            int(time.time() - self.created_at)
            if self.created_at is not None else -1
        )
        token_present, token_age = self._token_diag()
        code_present = isinstance(code, str) and bool(code.strip())
        code_len = len(code.strip()) if isinstance(code, str) else 0
        self._mint_token_state = None
        result = self._confirm_inner(code)
        outcome, detail = _confirm_end_outcome(
            result, session_present, self._mint_token_state
        )
        _diag(
            "SIGNIN_CONFIRM_END", attempt,
            step="confirm", outcome=outcome, detail=detail,
            session_present=session_present, session_age_s=session_age_s,
            token_present=token_present,
            token_age_s=self._age_field(token_age),
            code_present=code_present, code_len=code_len,
        )
        return result

    def _confirm_inner(self, code: str) -> str:
        if self.contact is None:
            return "error:rejected"
        if self.failed_codes >= MAX_CODE_ATTEMPTS:
            self.clear()
            return "error:locked"
        if not isinstance(code, str) or not (1 <= len(code.strip()) <= 64):
            return "error:rejected"
        body = {"code": code.strip(), "contact": self.contact}
        # FIX-PASS-006: present the session token when one is held
        # (e.g. issued by /auth/start); bearer=None when absent is
        # exactly the pre-pass behavior.
        status, data = self.http.post(
            "/auth/confirm_otp", body, bearer=self.session_token
        )
        token = _first_token(data, _SESSION_KEYS) if _is_success(status) else None
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="confirm_otp",
            outcome=(
                "rejected" if not _is_success(status)
                else "accepted" if token else "unknown_shape"
            ),
            error_label=_server_error_label(data),
        )
        if status == 0:
            return "error:network"
        if not _is_success(status):
            self.failed_codes += 1
            if self.failed_codes >= MAX_CODE_ATTEMPTS:
                self.clear()
                return "error:locked"
            return "error:rejected"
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

    def send_two_factor(self, index: int, attempt_id: str | None = None) -> str:
        self._adopt_attempt(attempt_id)
        if self.session_token is None:
            return "error:rejected"
        if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index <= 16):
            return "error:rejected"
        status, data = self.http.post(
            "/auth/two_factor/send_code", {"index": index}, bearer=self.session_token
        )
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="two_factor_send",
            outcome="accepted" if _is_success(status) else "rejected",
            error_label=_server_error_label(data),
        )
        if status == 0:
            return "error:network"
        if not _is_success(status):
            return "error:rejected"
        return "otp_sent"

    def finish_two_factor(self, code: str, attempt_id: str | None = None) -> str:
        attempt = self._adopt_attempt(attempt_id)
        session_present = self.session_token is not None
        session_age_s = (
            int(time.time() - self.created_at)
            if self.created_at is not None else -1
        )
        token_present, token_age = self._token_diag()
        code_present = isinstance(code, str) and bool(code.strip())
        code_len = len(code.strip()) if isinstance(code, str) else 0
        self._mint_token_state = None
        result = self._finish_two_factor_inner(code)
        outcome, detail = _confirm_end_outcome(
            result, session_present, self._mint_token_state
        )
        _diag(
            "SIGNIN_CONFIRM_END", attempt,
            step="two_factor", outcome=outcome, detail=detail,
            session_present=session_present, session_age_s=session_age_s,
            token_present=token_present,
            token_age_s=self._age_field(token_age),
            code_present=code_present, code_len=code_len,
        )
        return result

    def _finish_two_factor_inner(self, code: str) -> str:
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
        token = _first_token(data, _SESSION_KEYS) if _is_success(status) else None
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="two_factor",
            outcome=(
                "rejected" if not _is_success(status)
                else "accepted" if token else "unknown_shape"
            ),
            error_label=_server_error_label(data),
        )
        if status == 0:
            return "error:network"
        if not _is_success(status):
            self.failed_codes += 1
            if self.failed_codes >= MAX_CODE_ATTEMPTS:
                self.clear()
                return "error:locked"
            return "error:rejected"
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

        # FIX-PASS-004: record and log the staged-token state BEFORE
        # the consume-once read wipes it, so a no_token outcome can
        # be told apart (absent vs expired) afterwards.
        token_present, token_age = self._token_diag()
        if not token_present:
            self._mint_token_state = "absent"
            mint_validation = "no_token"
        elif token_age is not None and token_age > pairing_mod.STAGING_MAX_AGE_S:
            self._mint_token_state = "expired"
            mint_validation = "token_expired"
        else:
            self._mint_token_state = "ok"
            mint_validation = "ok"
        _diag(
            "SIGNIN_VALIDATION", self.attempt_id,
            step="mint", outcome=mint_validation,
            email_present=self.contact is not None,
            token_present=token_present,
            token_age_s=self._age_field(token_age),
        )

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
        _diag(
            "SIGNIN_RESPONSE", self.attempt_id,
            step="mint",
            outcome="accepted" if _is_success(status) else "rejected",
            error_label=_server_error_label(data),
        )
        if status == 0:
            return "error:network"
        if not _is_success(status):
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


def _guarded(fn, stage: str) -> str:
    """C2-05: no exception escapes the status-only API. FIX-PASS-004:
    the escape is logged with stage + exception CLASS only — never
    the message or traceback."""
    try:
        return fn()
    except Exception as err:
        _diag("SIGNIN_EXCEPTION", None, stage=stage, exc=type(err).__name__)
        return "error:internal"


# -- entry points called from Kotlin (state_dir first) -------------------
#
# The trailing attempt_id is optional (FIX-PASS-004): Kotlin mints one
# per send->confirm flow so its UI events and these Python events
# share an id. Python's session-owned id wins when one exists.


def begin_sign_in(state_dir: str, contact: str, attempt_id: str | None = None) -> str:
    from elemlaunch import env

    env.setup(state_dir)
    return _guarded(lambda: _session(state_dir).begin(contact, attempt_id), "begin")


def submit_code(state_dir: str, code: str, attempt_id: str | None = None) -> str:
    return _guarded(lambda: _session(state_dir).confirm(code, attempt_id), "confirm")


def send_two_factor(state_dir: str, index: int, attempt_id: str | None = None) -> str:
    return _guarded(
        lambda: _session(state_dir).send_two_factor(index, attempt_id),
        "two_factor_send",
    )


def finish_two_factor(state_dir: str, code: str, attempt_id: str | None = None) -> str:
    return _guarded(
        lambda: _session(state_dir).finish_two_factor(code, attempt_id),
        "two_factor_confirm",
    )
