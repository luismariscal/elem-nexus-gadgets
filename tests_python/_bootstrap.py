"""Path bootstrap for the overlay tests.

Inserts the vendored SDK source tree and the app's Python overlay
into sys.path. The SDK is imported read-only; nothing here (or in any
test) writes into sdk/.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAUNCHER = os.path.dirname(_HERE)

for _path in (
    os.path.join(_LAUNCHER, "sdk", "linux", "src"),
    os.path.join(_LAUNCHER, "app", "src", "main", "python"),
):
    if _path not in sys.path:
        sys.path.insert(0, _path)

LAUNCHER_DIR = _LAUNCHER
