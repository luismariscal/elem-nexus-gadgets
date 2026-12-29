# Vendored upstream SDK — provenance record

## What is vendored

The Muse Gadget SDK (Python package `musegadget`, `__version__ = "0.1.0"`,
Apache License 2.0, Meta Platforms, Inc.) is vendored **unmodified** in
`sdk/` at the pinned commit required by Spec v1.4.1 (G1/G7/C7):

| Field | Value |
|---|---|
| Upstream repository | https://github.com/facebookincubator/muse-gadget-sdk |
| Pinned commit (full) | `b1a3822995a51c0203cd1f3d72c1c656b8c3e620` |
| Pinned commit (short) | `b1a3822` |
| Commit subject/date | "Add M5Stack Cardputer ADV support (#10)", 2026-10-03 |
| How obtained | `git clone` of https://github.com/0xConnorRhodes/android-muse-launcher, then `git submodule update --init vendor/muse-gadget-sdk` (that repo's submodule pin is exactly this commit); the checked-out tree was copied into `sdk/` excluding `.git` |
| Files | 458 |
| Tree SHA-256 | `694a9cd6ebbc713809a23db69e34e979bc085ca42ca0788c3cf20fc1f89e91b5` (over `find sdk -type f \| sort \| sha256sum` lines) |
| License | Apache-2.0 — see `sdk/LICENSE` |

## Rules

- **No file under `sdk/` may be edited.** App-side behavior lives in the
  app module (`app/src/main/python/elemlaunch/`, Kotlin sources) and in
  `transport/` adaptations inside the app module.
- Chaquopy source sets point at `sdk/linux/src` so the upstream
  `musegadget` package is imported straight from the vendored tree.
- A pin bump requires: re-vendoring at the new commit, updating this file
  and BUILD-LOG, re-running the overlay's upstream drift guard
  (`elemlaunch/compat.py::check_upstream_commands`, which fails at import
  if upstream renames or drops `system.run`, `file.read`, `file.write`,
  or `device.health`), and independent verification.

## Pin-specific notes (verified against the pinned source, Dec 28, 2026)

- Pairing/session: `sdk/linux/src/musegadget/{config,identity,pairing,service,link_client,muse_api}.py`.
  Cloud link is WSS to `hatch.metaaivm.com` (SDK `DEFAULT_NOISE_HOST`);
  sign-in/mint API base is `https://api.muse.ai`.
- BLE setup UUIDs **at this pin** come from
  `sdk/linux/src/musegadget/ble_server.py`: service
  `7fdd3d1c-38ea-46cf-8b46-314ecf5f240c`, RX (write)
  `4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01`, TX (read/notify)
  `d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c`. (The `protocols/mgcommands.h`
  UUIDs quoted in early research belong to the hardware protocol revision,
  not to this Python pin; the pinned source governs.)
- Upstream `Executor.run(command, params, timeout_ms)` does not receive
  the link layer's invoke id (`link_client.LinkSession._invoke` keeps it
  and echoes it in `link.result`). See BUILD-LOG for the resulting
  command-ID note.
