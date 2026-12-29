"""Kotlin -> Python call contract test (FIX-PASS-002).

META-BRIDGE-014's two P0/P1 defects were the same class twice over:
Kotlin called a Python function through a STRING name (PyCall /
callAttr) with the wrong number of positional arguments, and nothing
on either side could see it — Kotlin has no signature to check, and
the Python tests never looked at the Kotlin call sites. The
stop_and_wait(stateDir, 10.0) call against stop_and_wait(timeout_s)
shipped exactly that way.

This test closes the class: it statically enumerates EVERY
PyCall.call / PyCall.callString / callAttr site in the Kotlin
sources (module name, function name, positional argument count) and
matches each against the real Python def signatures in elemlaunch/,
failing on any mismatch — wrong arity, unknown module, or unknown
function.
"""

import _bootstrap  # noqa: F401

import ast
import os
import re
import unittest

from _bootstrap import LAUNCHER_DIR

KOTLIN_ROOT = os.path.join(LAUNCHER_DIR, "app", "src", "main", "java")
PYTHON_ROOT = os.path.join(LAUNCHER_DIR, "app", "src", "main", "python")


# -- Kotlin call-site extraction --------------------------------------


def _balanced(text, open_index):
    """Return (inner_text, end_index) for the paren group opening at
    open_index, string/char aware."""
    depth = 0
    i = open_index
    in_str = False
    in_char = False
    escaped = False
    while i < len(text):
        ch = text[i]
        if escaped:
            escaped = False
        elif ch == "\\" and (in_str or in_char):
            escaped = True
        elif in_str:
            if ch == '"':
                in_str = False
        elif in_char:
            if ch == "'":
                in_char = False
        elif ch == '"':
            in_str = True
        elif ch == "'":
            in_char = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1 : i], i
        i += 1
    raise ValueError("unbalanced parens")


def _split_args(inner):
    """Split a Kotlin argument list on top-level commas."""
    args = []
    depth = 0
    in_str = False
    in_char = False
    escaped = False
    current = []
    for ch in inner:
        if escaped:
            escaped = False
            current.append(ch)
            continue
        if ch == "\\" and (in_str or in_char):
            escaped = True
            current.append(ch)
            continue
        if in_str:
            current.append(ch)
            if ch == '"':
                in_str = False
            continue
        if in_char:
            current.append(ch)
            if ch == "'":
                in_char = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "'":
            in_char = True
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail:
        args.append(tail)
    return [a for a in args if a]


_STRING_RE = re.compile(r'^"((?:[^"\\]|\\.)*)"$')


def _string_literal(arg):
    match = _STRING_RE.match(arg.strip())
    return match.group(1) if match else None


def _kotlin_files():
    for root, _dirs, files in os.walk(KOTLIN_ROOT):
        for name in files:
            if name.endswith(".kt"):
                yield os.path.join(root, name)


def extract_call_sites():
    """All (module, function, argc, where) Kotlin->Python call sites."""
    sites = []
    for path in _kotlin_files():
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        rel = os.path.relpath(path, LAUNCHER_DIR)
        # PyCall.call / PyCall.callString: (module, function, args...)
        for match in re.finditer(r"PyCall\.call(?:String)?\s*\(", text):
            inner, _ = _balanced(text, match.end() - 1)
            args = _split_args(inner)
            if len(args) < 2:
                continue
            module = _string_literal(args[0])
            function = _string_literal(args[1])
            if module is None or function is None:
                continue
            sites.append((module, function, len(args) - 2, rel))
        # Direct callAttr("fn", args...) with the module resolved from
        # the nearest preceding getModule("...") in the same file.
        for match in re.finditer(r"\.callAttr\s*\(", text):
            inner, _ = _balanced(text, match.end() - 1)
            args = _split_args(inner)
            if not args:
                continue
            function = _string_literal(args[0])
            if function is None:
                continue  # PyCall's own definition passes a variable
            preceding = text[: match.start()]
            modules = re.findall(r'getModule\("([^"]+)"\)', preceding)
            if not modules:
                continue
            sites.append((modules[-1], function, len(args) - 1, rel))
    return sites


# -- Python signature extraction ---------------------------------------


def python_signatures():
    """{(module, function): (min_args, max_args)} for elemlaunch."""
    signatures = {}
    package_dir = os.path.join(PYTHON_ROOT, "elemlaunch")
    for name in os.listdir(package_dir):
        if not name.endswith(".py"):
            continue
        module = "elemlaunch." + name[:-3]
        with open(os.path.join(package_dir, name), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                positional = list(node.args.posonlyargs) + list(node.args.args)
                min_args = len(positional) - len(node.args.defaults)
                max_args = float("inf") if node.args.vararg else len(positional)
                signatures[(module, node.name)] = (min_args, max_args)
    return signatures


class PyCallContractTest(unittest.TestCase):
    def test_every_kotlin_python_call_matches_its_def(self):
        sites = extract_call_sites()
        signatures = python_signatures()
        # Guard against the extractor silently finding nothing (the
        # failure mode that let the original defects ship).
        self.assertGreaterEqual(
            len(sites), 14, f"too few call sites extracted: {sites}"
        )
        problems = []
        for module, function, argc, where in sites:
            key = (module, function)
            if key not in signatures:
                problems.append(f"{where}: no Python def for {module}.{function}")
                continue
            min_args, max_args = signatures[key]
            if not (min_args <= argc <= max_args):
                problems.append(
                    f"{where}: {module}.{function} called with {argc} "
                    f"positional args; def takes {min_args}..{max_args}"
                )
        self.assertEqual(problems, [])

    def test_stop_and_wait_is_called_with_the_timeout_only(self):
        # The exact META-BRIDGE-014 N-02 regression: the reset path
        # must call stop_and_wait(timeout) — never (state_dir, ...).
        sites = [
            s for s in extract_call_sites()
            if s[0] == "elemlaunch.service" and s[1] == "stop_and_wait"
        ]
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0][2], 1)


if __name__ == "__main__":
    unittest.main()
