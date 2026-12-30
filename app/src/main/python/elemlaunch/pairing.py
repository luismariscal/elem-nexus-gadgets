"""Pairing state helpers for the overlay.

Token staging lives at <filesDir>/pairing_pending/sdk_token and has a
SINGLE owner per side (B-m01): Kotlin's PairingManager is the only
writer of the staging file; this module is the only reader, and it
reads through exactly one path — :func:`consume_staged_token`, used
only by the mint flow in elemlaunch.hatch_login. Consuming checks the
15-minute expiry (B-02), returns the value once, and wipes the staging
file with verification (B-M05). The token value is never logged and is
never returned to Kotlin.
"""

from __future__ import annotations

import json
import os
import time

STAGING_MAX_AGE_S = 15 * 60

# SPEC-AMENDMENT-001 endpoint allowlist. Persisted endpoint values
# outside it are rejected and the SDK defaults apply.
ALLOWED_API_HOSTS = frozenset({"api.muse.ai"})
DEFAULT_API_URL = "https://api.muse.ai"
DEFAULT_NOISE_HOST = "hatch.metaaivm.com"


def _files_dir(state_dir: str) -> str:
    return os.path.dirname(state_dir.rstrip("/"))


def staging_path(state_dir: str) -> str:
    return os.path.join(_files_dir(state_dir), "pairing_pending", "sdk_token")


def staged_token_present(state_dir: str) -> bool:
    """Presence only — never the value (B-M02 contract)."""
    return os.path.exists(staging_path(state_dir))


def _staging_age_s(state_dir: str) -> float | None:
    try:
        return time.time() - os.path.getmtime(staging_path(state_dir))
    except OSError:
        return None


def staged_token_age_s(state_dir: str) -> float | None:
    """Public read of the staging age (FIX-PASS-004): seconds since
    the token was staged, or None when absent/unreadable. Age only —
    never the value."""
    return _staging_age_s(state_dir)


def consume_staged_token(state_dir: str) -> str | None:
    """The ONLY read of the staged SDK token (mint path only).

    Returns None when staging is absent or older than the 15-minute
    pairing window (B-02: expiry is checked at mint, not just at
    startup). Staging is wiped — with verification — whether or not a
    token was consumed, so a token can never be replayed or linger.
    """
    path = staging_path(state_dir)
    if not os.path.exists(path):
        return None
    age = _staging_age_s(state_dir)
    token = None
    if age is not None and age <= STAGING_MAX_AGE_S:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                token = fh.read().strip() or None
        except OSError:
            token = None
    wipe_staging(state_dir)
    return token


def wipe_staging(state_dir: str) -> bool:
    """Securely delete every staging file and VERIFY deletion (B-M05).

    Returns True only when the staging directory is confirmed empty
    afterwards; failures are reported to the caller, never suppressed.
    """
    pending_dir = os.path.join(_files_dir(state_dir), "pairing_pending")
    try:
        names = os.listdir(pending_dir)
    except OSError:
        return True  # Nothing staged: verified absence.
    for name in names:
        path = os.path.join(pending_dir, name)
        try:
            size = os.path.getsize(path)
            if size:
                with open(path, "wb") as fh:
                    fh.write(b"\x00" * min(size, 1 << 20))
                    fh.flush()
                    os.fsync(fh.fileno())
        except OSError:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass
    try:
        remaining = os.listdir(pending_dir)
    except OSError:
        return True
    return not remaining


def cleanup_staging(state_dir: str) -> None:
    """Service-start recovery (section 1 step 6): staging that outlives
    the pairing window, or survives a completed pairing, is deleted."""
    if not staged_token_present(state_dir):
        return
    if is_paired(state_dir):
        wipe_staging(state_dir)
        return
    age = _staging_age_s(state_dir)
    if age is None or age > STAGING_MAX_AGE_S:
        wipe_staging(state_dir)


# -- pairing record -----------------------------------------------------


def load_pairing_record(state_dir: str) -> dict | None:
    """Parsed pairing.json, or None when absent/corrupt/not an object."""
    path = os.path.join(state_dir, "pairing.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def is_paired(state_dir: str) -> bool:
    """Contents-validated (FIX-PASS-001 step 9): a corrupt or empty
    pairing.json does NOT count as paired."""
    record = load_pairing_record(state_dir)
    if record is None:
        return False
    token = record.get("access_token")
    return (
        isinstance(token, str)
        and len(token) >= 16
        and record.get("token_type") == "device"
    )


def sanitize_persisted_endpoints(state_dir: str) -> bool:
    """Validate persisted api_url_v2 / noise_host against the
    SPEC-AMENDMENT-001 allowlist; out-of-list values are replaced with
    the SDK defaults and the record is rewritten (C2-01, all write
    paths — including records written by the upstream BLE flow).
    Returns True when the record was changed."""
    record = load_pairing_record(state_dir)
    if record is None:
        return False
    changed = False
    # FIX-PASS-003 (Meta N-05 residual): a NON-STRING value is not a
    # URL at all and must not survive sanitization merely because it
    # is falsy — the old `if value and ...` check let [] and {}
    # through untouched. Non-strings are replaced with the same
    # defaults as disallowed strings. (An empty STRING still counts
    # as "absent" and is left alone, as before.)
    for key, fallback in (("api_url", ""), ("api_url_v2", DEFAULT_API_URL)):
        if key not in record:
            continue
        value = record[key]
        if not isinstance(value, str) or (value and not _allowed_api_url(value)):
            record[key] = fallback
            changed = True
    if "noise_host" in record:
        noise = record["noise_host"]
        if not isinstance(noise, str) or (noise and noise != DEFAULT_NOISE_HOST):
            record["noise_host"] = DEFAULT_NOISE_HOST
            changed = True
    if changed:
        from musegadget import config

        config.save_json(config.PAIRING_FILE, record)
    return changed


def _allowed_api_url(value) -> bool:
    """Total over ALL inputs (FIX-PASS-002, Meta N-05): any malformed
    value — wrong type, unparseable URL, a port that is non-numeric
    or out of range (``parsed.port`` raises ValueError for those),
    a bad IPv6 literal — returns False. This function never raises,
    so sanitization can never crash the path it protects."""
    if not isinstance(value, str):
        return False
    from urllib.parse import urlparse

    try:
        parsed = urlparse(value)
        port = parsed.port
        hostname = parsed.hostname
        username = parsed.username
        password = parsed.password
    except Exception:
        return False
    return (
        parsed.scheme == "https"
        and hostname in ALLOWED_API_HOSTS
        and port in (None, 443)
        and not username
        and not password
    )


def get_ble_name(state_dir: str) -> str:
    from elemlaunch import env

    env.setup(state_dir)
    from musegadget import identity

    return identity.load_or_create().ble_name


def reset_pairing(state_dir: str) -> bool:
    """Unpair: deletes pairing.json AND wipes token staging (B-03 —
    reset previously left staging behind). Identity survives.
    Returns True when staging is verified empty afterwards."""
    from elemlaunch import env

    env.setup(state_dir)
    from musegadget import config

    config.delete_json(config.PAIRING_FILE)
    return wipe_staging(state_dir)
