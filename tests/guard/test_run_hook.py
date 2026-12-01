"""Claude Code hook shim (adapters/claude/hooks/run-hook.sh): relevance gate.

The shim only hands a payload to the Python guard when the openshell CLI is on
PATH or the payload names openshell. Everywhere else it returns at once, so the
hook neither starts Python nor reads the command any further.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ADAPTER = os.path.join(ROOT, "adapters", "claude", "hooks", "run-hook.sh")
BUILT = os.path.join(ROOT, "dist", "claude", "hooks", "run-hook.sh")
SH = shutil.which("sh")


def payload(command, tool="Bash"):
    return json.dumps({"session_id": "s1", "cwd": tempfile.mkdtemp(), "hook_event_name": "PreToolUse",
                       "tool_name": tool, "tool_input": {"command": command}})


@unittest.skipIf(os.name == "nt" or not SH, "needs a POSIX sh and executable stubs on PATH")
class Gate(unittest.TestCase):
    def setUp(self):
        # A PATH holding only the coreutils the shim needs, a python3 stub that
        # records each start, and (per test) an openshell stub.
        self.bin = tempfile.mkdtemp()
        self.marker = os.path.join(self.bin, "python-started")
        for tool in ("cat", "dirname", "tr", "grep"):
            os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        self.stub("python3", '#!/bin/sh\n: > "%s"\nexec "%s" "$@"\n' % (self.marker, sys.executable))

    def stub(self, name, body):
        path = os.path.join(self.bin, name)
        with open(path, "w") as fh:
            fh.write(body)
        os.chmod(path, 0o755)

    def run_hook(self, event, data):
        proc = subprocess.run([SH, BUILT, event], input=data, capture_output=True, text=True,
                              env={"PATH": self.bin, "HOME": self.bin})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def started_python(self):
        return os.path.exists(self.marker)

    def test_built_copy_matches_adapter(self):
        with open(ADAPTER, "rb") as a, open(BUILT, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_unrelated_command_skips_python_without_openshell(self):
        for event in ("pre", "post"):
            self.assertIsNone(self.run_hook(event, payload("git status")))
        self.assertFalse(self.started_python())

    def test_command_naming_openshell_is_guarded_without_openshell(self):
        out = self.run_hook("pre", payload("openshell sandbox delete --all"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertTrue(self.started_python())

    def test_quoted_mention_is_guarded_without_openshell(self):
        out = self.run_hook("pre", payload("op''enshell sandbox delete --all"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_unrelated_command_reaches_guard_when_openshell_installed(self):
        self.stub("openshell", "#!/bin/sh\nexit 0\n")
        self.assertIsNone(self.run_hook("pre", payload("git status")))
        self.assertTrue(self.started_python())

    def test_encoded_powershell_asks_only_when_openshell_installed(self):
        # Without openshell an encoded payload cannot reach it, so the gate lets it pass.
        command = "powershell -EncodedCommand bwBwAGUAbgBzAGgAZQBsAGwA"
        self.assertIsNone(self.run_hook("pre", payload(command, "PowerShell")))
        self.stub("openshell", "#!/bin/sh\nexit 0\n")
        out = self.run_hook("pre", payload(command, "PowerShell"))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")


if __name__ == "__main__":
    unittest.main()
