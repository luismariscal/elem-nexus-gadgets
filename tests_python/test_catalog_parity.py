"""Catalog parity test (FIX-PASS-001 step 6): the Python CATALOG and
the Kotlin CommandExecutor.CATALOG + Commands.PARAM_KEYS must agree
on command names AND declared param keys. Runs in CI.
"""

import _bootstrap

import os
import re
import unittest

from elemlaunch.commands import CATALOG

_KOTLIN_ROOT = os.path.join(
    _bootstrap.LAUNCHER_DIR,
    "app", "src", "main", "java", "com", "elemnexus", "gadget",
    "launcher", "executor",
)


def _read(name):
    with open(os.path.join(_KOTLIN_ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def _quoted(block):
    return set(re.findall(r'"([^"]+)"', block))


class CatalogParityTest(unittest.TestCase):
    def test_command_names_match(self):
        source = _read("CommandExecutor.kt")
        match = re.search(r"val CATALOG[^=]*=\s*setOf\(([^)]*)\)", source)
        self.assertIsNotNone(match, "Kotlin CATALOG not found")
        self.assertEqual(_quoted(match.group(1)), set(CATALOG))

    def test_param_keys_match(self):
        source = _read("Commands.kt")
        start = source.index("val PARAM_KEYS")
        open_paren = source.index("mapOf(", start) + len("mapOf(")
        depth = 1
        pos = open_paren
        while depth:
            char = source[pos]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            pos += 1
        block = source[open_paren:pos - 1]
        kotlin = {}
        for entry in re.finditer(
            r'"(\w+)"\s+to\s+setOf\(([^)]*)\)', block
        ):
            kotlin[entry.group(1)] = _quoted(entry.group(2))
        python = {
            name: set(spec["required"]) | set(spec["optional"])
            for name, spec in CATALOG.items()
        }
        self.assertEqual(kotlin, python)


if __name__ == "__main__":
    unittest.main()
