"""Claude Code hook shim (adapters/claude/hooks/run-hook.sh): relevance gate.

The guard acts only on commands that name openshell or run an encoded PowerShell
payload; it allows everything else. The shim applies the same test first and
returns at once for any other command, without starting Python. The test is on
the command text alone, so it does not depend on whether openshell is on PATH,
and it must never skip a command the guard would ask about or deny.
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
CLI_HOOK = os.path.join(ROOT, "dist", "claude", "hooks", "cli_hook.py")
SH = shutil.which("sh")


def payload(command, tool="Bash", cwd=None):
    return json.dumps({"session_id": "s1", "cwd": cwd or tempfile.mkdtemp(), "hook_event_name": "PreToolUse",
                       "tool_name": tool, "tool_input": {"command": command}})


def decision(out):
    return out["hookSpecificOutput"]["permissionDecision"] if out else "allow"


@unittest.skipIf(os.name == "nt" or not SH, "needs a POSIX sh and executable stubs on PATH")
class Gate(unittest.TestCase):
    def setUp(self):
        # A PATH holding only the coreutils the shim needs and a python3 stub that
        # records each start. No openshell: the gate must not depend on it.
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
        if os.path.exists(self.marker):
            os.remove(self.marker)
        proc = subprocess.run([SH, BUILT, event], input=data, capture_output=True, text=True,
                              env={"PATH": self.bin, "HOME": self.bin})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def started_python(self):
        return os.path.exists(self.marker)

    def guard(self, data):
        """The Python guard's own decision, called directly."""
        proc = subprocess.run([sys.executable, CLI_HOOK, "--cli", "claude", "--event", "pre"],
                              input=data, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return decision(json.loads(proc.stdout) if proc.stdout.strip() else None)

    def test_built_copy_matches_adapter(self):
        with open(ADAPTER, "rb") as a, open(BUILT, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_unrelated_command_skips_python(self):
        for installed in (False, True):
            if installed:
                self.stub("openshell", "#!/bin/sh\nexit 0\n")
            for event in ("pre", "post"):
                self.assertIsNone(self.run_hook(event, payload("git status")))
                self.assertFalse(self.started_python(), (installed, event))

    def test_command_naming_openshell_is_guarded(self):
        out = self.run_hook("pre", payload("openshell sandbox delete --all"))
        self.assertEqual(decision(out), "deny")
        self.assertTrue(self.started_python())

    def test_escaped_mentions_are_guarded(self):
        # Quotes and backslashes (sh), ^ (cmd.exe) and ` (PowerShell) do not hide openshell.
        for command, tool in (("op''enshell sandbox delete --all", "Bash"),
                              ("op\\enshell sandbox delete --all", "Bash"),
                              ("open^shell sandbox delete --all", "PowerShell"),
                              ("open`shell sandbox delete --all", "PowerShell")):
            out = self.run_hook("pre", payload(command, tool))
            self.assertTrue(self.started_python(), command)
            self.assertIn(decision(out), ("ask", "deny"), command)

    def test_encoded_powershell_asks_without_openshell_on_path(self):
        # openshell may be installed where the hook's PATH cannot see it.
        for command in ("powershell -EncodedCommand bwBwAGUAbgBzAGgAZQBsAGwA",
                        "pwsh.exe -NoProfile -ec bwBwAGUAbgBzAGgAZQBsAGwA"):
            out = self.run_hook("pre", payload(command, "PowerShell"))
            self.assertEqual(decision(out), "ask", command)

    def test_skip_never_hides_a_guard_decision(self):
        # Whenever the shim skips Python, the guard itself would have allowed the command.
        commands = [
            "ls", "git status", "echo OPENSHELL", "open${x}shell sandbox delete --all",
            "powershell -NoProfile -Command Get-Date", "Get-ChildItem -ErrorAction Stop",
            "pwsh -e ZQBjAGgAbwA=", "pwsh -enc ZQBjAGgAbwA=", "POWERSHELL.EXE /ec ZQBjAGgAbwA=",
            "C:\\tools\\openshell.exe sandbox delete --all", "/opt/bin/openshell policy set --global",
            "bash -c 'open''shell workspace delete team'", "grep -e openshell notes.txt",
        ]
        for command in commands:
            for tool in ("Bash", "PowerShell"):
                data = payload(command, tool)
                out = self.run_hook("pre", data)
                if not self.started_python():
                    self.assertIsNone(out, command)
                    self.assertEqual(self.guard(data), "allow", "shim skipped %r (%s)" % (command, tool))

    def test_post_still_audits_openshell_calls(self):
        d = tempfile.mkdtemp()
        self.assertIsNone(self.run_hook("post", payload("openshell policy set -f p.yaml", cwd=d)))
        with open(os.path.join(d, ".openshell-audit.log"), encoding="utf-8") as fh:
            self.assertIn("\tpolicy set\t", fh.read())


if __name__ == "__main__":
    unittest.main()
