"""Cowork-compatibility contract for the Claude Code / Cowork plugin (dist/claude).

Stdlib only: needs neither graphql-core nor a built CLI. Run with
    python -m unittest discover -s tests/contract
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "dist" / "claude"
TEXT_SUFFIXES = {".md", ".json", ".sh", ".py", ".txt", ".toml", ".yml", ".yaml"}
REF_RE = re.compile(r"\$\{CLAUDE_PLUGIN_ROOT\}/([A-Za-z0-9_./\-]+)")


def _read(path):
    return Path(path).read_text(encoding="utf-8")


def _plugin_text_files():
    for p in sorted(PLUGIN.rglob("*")):
        if p.is_file() and p.suffix in TEXT_SUFFIXES and "__pycache__" not in p.parts:
            yield p


def collect_plugin_root_refs(base=None):
    """Yield (file, referenced relative path) for every ${CLAUDE_PLUGIN_ROOT}/... use."""
    for f in _plugin_text_files() if base is None else base:
        for m in REF_RE.finditer(_read(f)):
            rel = m.group(1).rstrip(".,:;")  # sentence punctuation, not part of the path
            yield f, rel


class PluginRootPaths(unittest.TestCase):
    def test_plugin_exists(self):
        self.assertTrue((PLUGIN / ".claude-plugin" / "plugin.json").is_file())

    def test_refs_found(self):
        # Guards against the regex silently matching nothing.
        self.assertGreater(len(list(collect_plugin_root_refs())), 10)

    def test_every_plugin_root_path_resolves(self):
        missing = [
            "%s -> %s" % (f.relative_to(PLUGIN), rel)
            for f, rel in collect_plugin_root_refs()
            if not (PLUGIN / rel).exists()
        ]
        self.assertEqual(missing, [], "dangling ${CLAUDE_PLUGIN_ROOT} references")

    def test_detector_catches_a_broken_path(self):
        # Self-check: a synthetic file with a bad reference must be flagged.
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.md"
            f.write_text("run ${CLAUDE_PLUGIN_ROOT}/skills/nope/missing.py now", encoding="utf-8")
            refs = list(collect_plugin_root_refs([f]))
            self.assertEqual([r for _, r in refs], ["skills/nope/missing.py"])
            self.assertFalse((PLUGIN / refs[0][1]).exists())


class StartMissionIsSkill(unittest.TestCase):
    def test_skill_present_with_frontmatter(self):
        skill = PLUGIN / "skills" / "start-mission" / "SKILL.md"
        self.assertTrue(skill.is_file())
        text = _read(skill)
        self.assertTrue(text.startswith("---\n"))
        fm = text.split("---", 2)[1]
        self.assertRegex(fm, r"(?m)^name:\s*start-mission\s*$")
        self.assertRegex(fm, r"(?m)^description:\s*\S")

    def test_no_conflicting_command(self):
        self.assertFalse((PLUGIN / "commands" / "start-mission.md").exists())

    def test_skill_reads_agent_manual_from_plugin_root(self):
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/agents/black-agent.md", _read(PLUGIN / "skills" / "start-mission" / "SKILL.md"))


class VersionsConsistent(unittest.TestCase):
    def test_versions_match(self):
        want = _read(ROOT / "src" / "VERSION").strip()
        self.assertRegex(want, r"^\d+\.\d+\.\d+$")

        market = json.loads(_read(ROOT / ".claude-plugin" / "marketplace.json"))
        market_versions = [p.get("version") for p in market.get("plugins", [])]
        plugin = json.loads(_read(PLUGIN / ".claude-plugin" / "plugin.json"))
        npm = json.loads(_read(ROOT / "packages" / "installer" / "package.json"))
        pyproject = _read(ROOT / "packages" / "installer-py" / "pyproject.toml")
        py_m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
        mcp = json.loads(_read(PLUGIN / ".mcp.json"))
        pin = re.search(r"@v(\d+\.\d+\.\d+)#", " ".join(mcp["mcpServers"]["actionboard"]["args"]))

        self.assertTrue(market_versions, "marketplace lists no plugins")
        for v in market_versions:
            self.assertEqual(v, want, "marketplace.json")
        self.assertEqual(plugin["version"], want, "plugin.json")
        self.assertEqual(npm["version"], want, "installer/package.json")
        self.assertIsNotNone(py_m)
        self.assertEqual(py_m.group(1), want, "installer-py/pyproject.toml")
        self.assertIsNotNone(pin, ".mcp.json has no @vX.Y.Z pin")
        self.assertEqual(pin.group(1), want, ".mcp.json pin")


class HooksFailOpen(unittest.TestCase):
    def test_all_hook_commands_fail_open(self):
        hooks = json.loads(_read(PLUGIN / "hooks" / "hooks.json"))["hooks"]
        cmds = [h["command"] for groups in hooks.values() for g in groups for h in g["hooks"] if h.get("type") == "command"]
        self.assertTrue(cmds)
        for c in cmds:
            self.assertTrue(c.rstrip().endswith("|| exit 0"), c)
            self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.sh", c)

    def test_hook_target_exists(self):
        self.assertTrue((PLUGIN / "hooks" / "run-hook.sh").is_file())
        self.assertTrue((PLUGIN / "hooks" / "cli_hook.py").is_file())


class BlackAgentFallback(unittest.TestCase):
    def test_single_agent_fallback(self):
        text = _read(PLUGIN / "agents" / "black-agent.md")
        self.assertIn("Single-agent mode", text)
        self.assertIn("Mode: single-agent", text)
        self.assertIn("Agent", text)


if __name__ == "__main__":
    unittest.main()
