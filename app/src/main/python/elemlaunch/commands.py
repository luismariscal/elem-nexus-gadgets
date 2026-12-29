"""The launcher command catalog — exactly six commands (Spec section 0.1).

This catalog REPLACES upstream's wholesale before gadget registration
(see elemlaunch.service), so the register envelope Muse receives can
never contain system.run, file.read, file.write, or device.health.

FIX-PASS-001 step 6 (C1-M04, A2-02): validation here is a real
contract check, not a structural sniff. For catalog commands it
verifies that params is an object, that every key is declared, that
required keys are present, and that values match their declared types.
A failed check REJECTS the command — invalid params are never
forwarded to the executor. The Kotlin executor enforces the identical
contract (catalog parity is covered by tests_python).
"""

from __future__ import annotations

import json

MAX_PARAMS_BYTES = 128 * 1024

CATALOG = {
    "navigate": {
        "description": (
            "Open Google Maps turn-by-turn navigation. Exactly one of "
            "place_label (a saved place), query (free-text address or "
            "search, up to 300 chars), or uri (a google.navigation: URI "
            "or an HTTPS Google Maps URL, passed through unbuilt). "
            "Returns the launch outcome: launched_direct, "
            "fallback_notification, or failed, with a machine reason "
            "and whether the phone was locked."
        ),
        "required": {},
        "optional": {
            "place_label": {"type": "string", "description": "Saved place label."},
            "query": {"type": "string", "description": "Free-text destination."},
            "uri": {"type": "string", "description": "Ready navigation URI / Maps URL."},
        },
        "timeout_ms": 30000,
    },
    "open": {
        "description": (
            "Open an app by package name, or a URI whose scheme is one of "
            "http, https, tel, mailto, geo, market. Returns the launch "
            "outcome like navigate."
        ),
        "required": {},
        "optional": {
            "package": {"type": "string", "description": "Android package to launch."},
            "uri": {"type": "string", "description": "URI to open."},
        },
        "timeout_ms": 30000,
    },
    "intent": {
        "description": (
            "Fire a raw Android ACTIVITY intent (startActivity only — no "
            "broadcasts, no service starts). Requires the device owner's "
            "in-app consent; without it the command is refused with "
            "CONSENT_REQUIRED. Intents targeting this gadget app itself "
            "are refused. Action or an explicit component is required; "
            "uri, mime_type, package, categories, flags, and typed "
            "extras (scalars, arrays, bundles to depth 2, at most 64 "
            "entries / 64 KiB) are optional."
        ),
        "required": {},
        "optional": {
            "action": {"type": "string", "description": "Intent action."},
            "uri": {"type": "string", "description": "Data URI, any scheme."},
            "mime_type": {"type": "string", "description": "MIME type or wildcard."},
            "package": {"type": "string", "description": "Target package."},
            "component": {"type": "object", "description": "{package, class} explicit activity."},
            "categories": {"type": "array", "description": "Category strings (max 16)."},
            "flags": {"type": "integer_or_string_array", "description": "Flag bits (integer), or an array of flag names."},
            "extras": {"type": "object", "description": "Typed extras map."},
        },
        "timeout_ms": 30000,
    },
    "places_list": {
        "description": (
            "List saved place labels: configured labels and unconfigured "
            "labels, each sorted. Addresses are never returned."
        ),
        "required": {},
        "optional": {},
        "timeout_ms": 10000,
    },
    "places_set": {
        "description": (
            "Create or replace a saved place. Label must match "
            "^[a-z0-9-]{1,32}$; address is free text up to 300 chars and "
            "is stored only on the device."
        ),
        "required": {
            "label": {"type": "string", "description": "Place label."},
            "address": {"type": "string", "description": "Address or search text."},
        },
        "optional": {},
        "timeout_ms": 10000,
    },
    "places_delete": {
        "description": "Delete a saved place label. Reports whether it existed.",
        "required": {
            "label": {"type": "string", "description": "Place label."},
        },
        "optional": {},
        "timeout_ms": 10000,
    },
}


def _type_ok(value, declared: str) -> bool:
    if declared == "string":
        return isinstance(value, str)
    if declared == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if declared == "integer_or_string_array":
        if isinstance(value, bool):
            return False
        if isinstance(value, int):
            return True
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if declared == "object":
        return isinstance(value, dict)
    if declared == "array":
        return isinstance(value, list)
    return False


def validate(command: str, params) -> str | None:
    """Full contract validation for a CATALOG command. Returns an
    error string or None. Callers check catalog membership FIRST
    (FIX-PASS-001 step 6: membership before params)."""
    if not isinstance(params, dict):
        return "params must be an object"
    spec = CATALOG.get(command)
    if spec is None:
        return "command not in catalog"
    declared = dict(spec["required"])
    declared.update(spec["optional"])
    for key in params:
        if key not in declared:
            return f"undeclared param: {key}"
    for key in spec["required"]:
        if key not in params:
            return f"missing required param: {key}"
    for key, value in params.items():
        if not _type_ok(value, declared[key]["type"]):
            return f"param {key} has the wrong type"
    try:
        encoded = json.dumps(params, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return "params are not JSON-serializable"
    if len(encoded) > MAX_PARAMS_BYTES:
        return "params too large"
    return None
