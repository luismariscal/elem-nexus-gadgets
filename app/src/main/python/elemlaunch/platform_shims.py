"""Platform shims for stdlib modules the shipped interpreter lacks.

FIX-PASS-009 (PREMORTEM-001 PM-01). The vendored SDK's executor does
``import pwd`` at module top level (sdk/.../musegadget/executor.py:27).
Chaquopy's Android stdlib ships no ``pwd`` (and no ``grp``) — verified
against the LAUNCHER-009 APK's stdlib archive namelists — so on device
the session thread died with ImportError on its first executor import,
the moment it tried to start. Locally the host has ``pwd``, which is
why the whole suite passed while the device could never start.

The overlay-only fix (the vendored SDK is never modified): before any
``musegadget.executor`` import in the session process, install a
minimal ``pwd`` stub into ``sys.modules`` — ONLY when the real module
cannot be imported, so dev/local behavior is untouched.

The stub's surface is exactly what executor.py references:
``getpwnam`` (executor.py:110) and ``getpwuid`` (executor.py:115),
both inside upstream account resolution (``Account.lookup`` /
``Account.current``). That path is unreachable from the overlay:
``elemlaunch.compat.android_account`` constructs ``Account`` directly
and never calls either lookup.

FIX-PASS-010 (META-BRIDGE-018 Q5): the stub lookups raise
``KeyError`` — the truthful "no such entry" the stdlib contract
expects (the app uid has no passwd entry). The FIX-PASS-009
semantics (``NotImplementedError``) violated that contract:
incidental stdlib callers such as ``os.path.expanduser``,
``getpass`` and ``tarfile`` handle ``KeyError`` for a missing entry
and do NOT handle ``NotImplementedError``, so the stub could have
manufactured a crash in an unrelated path. Each lookup first emits
one label-only diagnostic line — ``ElemShim: module=pwd
lookup=miss`` (labels only; the queried name/uid is never printed)
— so the miss stays observable, then raises ``KeyError``. The stub
also provides ``struct_passwd`` (the standard namedtuple) in case
any annotation referencing it is evaluated at import time. It never
fabricates a passwd entry.

``grp`` was re-checked for this pass: nothing in the vendored SDK or
the overlay imports it (grep: no hits), so no stub is installed for
it. If a future SDK pin adds a ``grp`` import, the parity test's
shipped-universe blocker will fail locally and this module is where
its stub belongs.
"""

from __future__ import annotations

import collections
import importlib
import sys
import types

__all__ = ["install_all"]

# The standard pwd.struct_passwd shape, provided on the stub in
# case an annotation referencing it is evaluated at import time.
struct_passwd = collections.namedtuple(
    "struct_passwd",
    ["pw_name", "pw_passwd", "pw_uid", "pw_gid", "pw_gecos", "pw_dir", "pw_shell"],
)


def _emit_lookup_miss() -> None:
    """One label-only line per stub lookup. Never raises; never
    emits the queried name/uid or any other value."""
    try:
        print("ElemShim: module=pwd lookup=miss", file=sys.stderr, flush=True)
    except Exception:
        pass  # Diagnostics must never break the flow they observe.


def _getpwnam(name):
    _emit_lookup_miss()
    raise KeyError(name)


def _getpwuid(uid):
    _emit_lookup_miss()
    raise KeyError(uid)


def _make_pwd_stub() -> types.ModuleType:
    module = types.ModuleType("pwd")
    module.__doc__ = (
        "elemlaunch shim: the shipped interpreter has no pwd module; "
        "see elemlaunch.platform_shims."
    )
    module.getpwnam = _getpwnam
    module.getpwuid = _getpwuid
    module.struct_passwd = struct_passwd
    module.__elem_shim__ = True
    return module


def _install_stub_if_missing(name: str, factory) -> None:
    """Install factory() as sys.modules[name] ONLY when the real
    module cannot be imported. Idempotent: a module already present
    (real or stub) is left exactly as it is."""
    if name in sys.modules:
        return
    try:
        importlib.import_module(name)
        return  # Real module available (dev/local): untouched.
    except ImportError:
        pass
    sys.modules[name] = factory()


def install_all() -> None:
    """Install every platform shim. Called at the top of
    elemlaunch.service.start() and again at the _run() prologue, so
    the stub is in place before ANY musegadget.executor import in the
    session process, whichever entry ran first. Cheap and idempotent:
    repeat calls after the first successful import are no-ops."""
    _install_stub_if_missing("pwd", _make_pwd_stub)
