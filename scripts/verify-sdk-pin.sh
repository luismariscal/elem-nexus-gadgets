#!/usr/bin/env bash
# Verifies the vendored SDK tree matches the recorded pin manifest.
# The SDK was vendored from 0xConnorRhodes/android-muse-launcher at
# submodule commit b1a3822995a51c0203cd1f3d72c1c656b8c3e620 (see
# VENDOR.md). The tree hash uses the exact method recorded there:
# from the project root, `find sdk -type f | sort | xargs sha256sum |
# sha256sum`. Fails if any SDK file drifted.
set -euo pipefail
cd "$(dirname "$0")/.."

EXPECTED="694a9cd6ebbc713809a23db69e34e979bc085ca42ca0788c3cf20fc1f89e91b5"
ACTUAL=$(find sdk -type f | sort | xargs sha256sum | sha256sum | cut -d' ' -f1)

if [ "$ACTUAL" != "$EXPECTED" ]; then
  echo "SDK TREE DRIFT: expected $EXPECTED, got $ACTUAL" >&2
  echo "The vendored SDK must stay byte-identical to the pinned commit." >&2
  exit 1
fi
echo "SDK pin OK (b1a3822, tree $ACTUAL)"
