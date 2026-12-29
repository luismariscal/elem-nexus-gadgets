"""Environment and logging setup for the overlay.

Points the upstream SDK at the app-private CE state dir and routes
ALL Python logging through an allowlisted structured sink
(FIX-PASS-001 step 4, finding B-01; Spec C1):

- Overlay code logs ONLY through :func:`log_event`, which emits a
  fixed event name plus typed, pattern-checked fields.
- Records from any other logger (upstream SDK included) are reduced
  to ``event=upstream_log logger=<name> level=<LEVEL>`` — the message,
  its arguments, and any traceback are DROPPED, never formatted.
  Arbitrary text therefore cannot reach logcat through this process.
- As defense in depth, a redaction filter still replaces any known
  token value that somehow appears in a structured field value.

Redaction is armed inside :func:`setup` itself, before any upstream
module gets a chance to log (upstream logging initializes lazily on
first use, and setup() runs before the service is constructed).
"""

from __future__ import annotations

import logging
import os
import re

_configured = False

_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.\-]{1,64}\Z")
_SAFE_EVENT = re.compile(r"[a-z0-9_]{1,48}\Z")

# Field names the structured sink will emit. Anything else is dropped.
_ALLOWED_FIELDS = frozenset(
    {"outcome", "reason", "count", "duration_ms", "command", "state"}
)


class _RedactFilter(logging.Filter):
    """Replaces known secret values in emitted text. Values are read
    from the SDK's own config; the filter never logs them."""

    def __init__(self) -> None:
        super().__init__()
        self._secrets: list[str] = []

    def add_secret(self, value) -> None:
        if isinstance(value, str) and len(value) >= 8 and value not in self._secrets:
            self._secrets.append(value)

    def scrub(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, "<redacted>")
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        return True


REDACT = _RedactFilter()


class _StructuredSink(logging.Handler):
    """The only handler. Structured records (created by log_event and
    marked with ``elem_event``) are emitted as fixed-shape lines; every
    other record is reduced to its logger name and level only."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            event = getattr(record, "elem_event", None)
            if isinstance(event, str) and _SAFE_EVENT.match(event):
                parts = [f"event={event}"]
                fields = getattr(record, "elem_fields", None)
                if isinstance(fields, dict):
                    for key in sorted(fields):
                        if key in _ALLOWED_FIELDS:
                            parts.append(f"{key}={fields[key]}")
                line = "elemlaunch " + " ".join(parts)
            else:
                name = record.name if _SAFE_TOKEN.match(record.name or "") else "unknown"
                line = (
                    f"elemlaunch event=upstream_log logger={name} "
                    f"level={record.levelname}"
                )
            # Defense in depth: scrub known token values from even the
            # structured line before it leaves the process.
            stream = self.stream if hasattr(self, "stream") else None
            import sys

            out = stream or sys.stderr
            out.write(REDACT.scrub(line) + "\n")
            out.flush()
        except Exception:
            # Logging must never take the service down.
            pass


def _field_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _SAFE_TOKEN.match(value):
        return value
    return "<dropped>"


def log_event(event: str, **fields) -> None:
    """The overlay's only logging API. ``event`` is a fixed snake_case
    name; field values are typed/pattern-checked, anything else is
    dropped. Never pass payloads, addresses, tokens, or exception text.
    """
    if not isinstance(event, str) or not _SAFE_EVENT.match(event):
        event = "invalid_event"
    clean = {k: _field_value(v) for k, v in fields.items() if k in _ALLOWED_FIELDS}
    record = logging.LogRecord(
        name="elemlaunch", level=logging.INFO, pathname=__file__, lineno=0,
        msg="", args=(), exc_info=None,
    )
    record.elem_event = event
    record.elem_fields = clean
    logging.getLogger("elemlaunch").handle(record)


def setup(state_dir: str) -> None:
    """Idempotent. Sets MUSEGADGET_STATE_DIR and installs safe logging.

    The sink is installed (and redaction armed) BEFORE anything else in
    the process can log, including upstream SDK initialization.
    """
    global _configured
    os.environ["MUSEGADGET_STATE_DIR"] = state_dir
    os.makedirs(state_dir, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
    if _configured:
        return
    _configured = True

    handler = _StructuredSink()
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    # SDK debug logging stays OFF (Spec Launcher section 1, step 7 of
    # the pairing flow): no musegadget logger goes below INFO here.
    for name in ("musegadget", "elemlaunch"):
        logging.getLogger(name).setLevel(logging.INFO)
    arm_redaction()


def arm_redaction() -> None:
    """Load current token values into the redaction filter. Called from
    setup() and after pairing changes. Values are never logged."""
    try:
        from musegadget import config

        token = None
        try:
            token = config.sdk_token()
        except Exception:
            token = None
        REDACT.add_secret(token)
        pairing = config.load_json(config.PAIRING_FILE) or {}
        REDACT.add_secret(pairing.get("access_token"))
        REDACT.add_secret(pairing.get("refresh_token"))
    except Exception:
        pass
