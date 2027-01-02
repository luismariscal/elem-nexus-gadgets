"""CI assertion (packaging-parity item 5, LAUNCHER-014 / FIX-PASS-012).

The built APK's shipped Python module set must equal the checked-in
reviewed manifest (tests_python/shipped_modules.txt) EXACTLY — any
module addition or removal fails the build and names the modules.

The manifest is a REVIEWED expected list (lockfile discipline,
BUILD-PLAN v2): this script only READS it. It never regenerates it.
When this check fails, the fix is a deliberate regeneration plus
review (tests_python/generate_shipped_modules.py), never a silent
sync — a module-set change is a reviewed event, exactly like a
lockfile diff.

The module extraction is the generator's own collect(), imported,
so the checker and the generator can never drift on what counts
as a module.

Usage:
    python3 scripts/apk_manifest_check.py <path-to.apk> <path-to-manifest>

Exit code 0 on an exact match, 1 on any difference.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_LAUNCHER = os.path.dirname(_HERE)
_TESTS = os.path.join(_LAUNCHER, "tests_python")
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

from generate_shipped_modules import collect  # noqa: E402


def load_manifest(path: str) -> set:
    with open(path, encoding="utf-8") as fh:
        return {
            line.strip()
            for line in fh
            if line.strip() and not line.startswith("#")
        }


def diff_modules(apk_path: str, manifest_path: str):
    """(added, removed): modules in the APK but not the manifest,
    and modules in the manifest but not the APK."""
    shipped = collect(apk_path)
    expected = load_manifest(manifest_path)
    return shipped - expected, expected - shipped


def main(argv) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    apk_path, manifest_path = argv[1], argv[2]
    added, removed = diff_modules(apk_path, manifest_path)
    if not added and not removed:
        count = len(load_manifest(manifest_path))
        print(
            f"APK module manifest assertion OK: {count} modules, "
            "exact match with the reviewed manifest."
        )
        return 0
    if added:
        print("Modules in the APK but NOT in the reviewed manifest "
              "(additions require manifest regeneration + review):")
        for name in sorted(added):
            print(f"  + {name}")
    if removed:
        print("Modules in the reviewed manifest but NOT in the APK "
              "(removals require manifest regeneration + review):")
        for name in sorted(removed):
            print(f"  - {name}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
