# ELEM Gadget — Launcher

Android gadget that lets elem (Muse) drive Luis's Pixel: open apps,
navigate to saved places, and fire owner-consented activity intents.
Built against the locked spec `../SPEC-v1.4.1.md` (Claude-verified
PASS). Build ID: **ELEM-GADGET-LAUNCHER-001**.

- Package: `com.elemnexus.gadget.launcher` · minSdk 26 · targetSdk 36
- Runtime: upstream Muse Gadget SDK (Python, Apache-2.0) via
  Chaquopy, vendored **unmodified** at commit `b1a3822` — see
  [VENDOR.md](VENDOR.md). Verify with `scripts/verify-sdk-pin.sh`.
- Commands (exactly six): `navigate`, `open`, `intent`, `places_list`,
  `places_set`, `places_delete`. Everything else — including the SDK's
  own `system.run`, `file.read`, `file.write`, `device.health` — is
  refused by name.
- Intents are ACTIVITY intents only (`startActivity`); no broadcasts,
  no service starts; no `QUERY_ALL_PACKAGES` (advisory pre-resolution;
  `NO_ACTIVITY` only on an actual failed start).
- Pairing: SDK token pasted in-app by Luis only (gadgets.muse.ai),
  then in-app sign-in mints the device token. Token is never logged.
  **This token + sign-in flow is the only certified pairing path.**
  Bluetooth (BLE) pairing is experimental: it is disabled in the
  certified build (`BLE_PAIRING_ENABLED=false`, a build-time
  constant), its code remains in tree for experimentation, and it is
  NOT part of the certified pairing claim (FIX-PASS-002,
  META-BRIDGE-014 §4).
- UI: AMOLED true black (#000).

## Build

CI (`.github/workflows/build.yml`) runs lint + `assembleRelease`
(unsigned). Luis signs install builds with **gadget.p12** on his own
machine — never the Nexus `owner.p12`, never in CI (Spec C3/C6).

Local build needs JDK 17, Gradle 8.11.1, Android SDK 36, and a
`python3.11` on PATH for Chaquopy:

```
gradle :launcher:lintRelease :launcher:assembleRelease
```

## Layout

- `app/src/main/java/.../launcher/` — Kotlin: executor, launch
  pipeline, places (Room), pairing, session service, BLE transport, UI
- `app/src/main/python/elemlaunch/` — Python overlay: catalog
  replacement, executor bridge, event pump (G7), pairing flows
- `sdk/` — vendored upstream SDK, byte-identical to the pin
- `lint-rules/` — `TokenSubmitCallers` + `BriefContentWriters` checks
- `ELEM-PAYLOAD-POLICY.md` — what may never appear in payloads/logs
