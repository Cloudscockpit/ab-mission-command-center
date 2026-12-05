"""Build system: transforms, determinism, dist/ drift, and per-target schema lint."""

import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build  # noqa: E402
from aflib import frontmatter, render  # noqa: E402
from aflib.common import ACTIONBOARD_MCP_SOURCE  # noqa: E402
from aflib.model import Source  # noqa: E402

DIST = os.path.join(ROOT, "dist")


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read()


def walk(root, suffix):
    for dp, _, fn in os.walk(root):
        for f in fn:
            if f.endswith(suffix):
                yield os.path.join(dp, f)


class Transforms(unittest.TestCase):
    def test_frontmatter_roundtrip(self):
        text = ("---\nname: x\ndescription: \"A: quoted\"\ntargets: [claude, codex]\n"
                "capabilities:\n  read: true\n  bash: ask\nlist:\n  - a\n  - b\nn: 3\n---\nbody\n")
        meta, body = frontmatter.split(text)
        self.assertEqual(meta, {"name": "x", "description": "A: quoted", "targets": ["claude", "codex"],
                                "capabilities": {"read": True, "bash": "ask"}, "list": ["a", "b"], "n": 3})
        self.assertEqual(body, "body\n")
        self.assertEqual(frontmatter.split(frontmatter.join(meta, body)), (meta, body))

    def test_frontmatter_rejects_garbage(self):
        with self.assertRaises(ValueError):
            frontmatter.split("---\nnot a mapping line\n---\n")

    def test_conditionals(self):
        text = "a\n<!-- only:claude -->\nC\n<!-- /only -->\n<!-- not:claude -->\nN\n<!-- only:codex -->\nX\n<!-- /only -->\n<!-- /not -->\nz\n"
        self.assertEqual(render.strip_conditionals(text, "claude"), "a\nC\nz\n")
        self.assertEqual(render.strip_conditionals(text, "codex"), "a\nN\nX\nz\n")
        self.assertEqual(render.strip_conditionals(text, "opencode"), "a\nN\nz\n")
        with self.assertRaises(ValueError):
            render.strip_conditionals("<!-- only:claude -->\nx\n", "claude")

    def test_unknown_placeholder_fails(self):
        with self.assertRaises(KeyError):
            render.fill("{{tool:nope}}", {}, "t")
        self.assertEqual(render.fill("${{ vars.X }} {{a}}", {"a": "1"}), "${{ vars.X }} 1")


class Source_(unittest.TestCase):
    def test_src_is_cli_neutral(self):
        """Plan step 1.9: no CLI-specific references outside conditional blocks."""
        bad = re.compile(r"CLAUDE_PLUGIN_ROOT|`Agent` tool|`Skill` tool|/reload-plugins")
        for path in walk(os.path.join(ROOT, "src"), (".md", ".json")):
            text = render.strip_conditionals(read(path), "__none__")
            text = re.sub(r"(?s)^---\n.*?\n---\n", "", text)  # x-claude frontmatter is allowed
            self.assertIsNone(bad.search(text), path)

    def test_source_loads(self):
        src = Source()
        self.assertEqual({a.name for a in src.agents},
                         {"black-agent", "blue-agent", "green-agent", "red-agent", "sandbox-warden", "yellow-agent"})
        self.assertRegex(src.version, r"^\d+\.\d+\.\d+")


class Dist(unittest.TestCase):
    def test_dist_is_up_to_date(self):
        self.assertEqual(build.main(["--check"]), 0, "run: python scripts/build.py --target all")

    def test_build_is_deterministic(self):
        a, b = tempfile.mkdtemp(), tempfile.mkdtemp()
        build.main(["--out", a])
        build.main(["--out", b])
        for t in build.TARGETS:
            files = build.build_target(Source(), t, {})
            self.assertEqual(build.diff_tree(os.path.join(a, t), files), [])
            self.assertEqual(build.diff_tree(os.path.join(b, t), files), [])

    def test_model_config_override(self):
        files = build.build_target(Source(), "opencode", {"models": {"opencode": {"strong": "anthropic/x", "lite": "anthropic/lite"}}})
        self.assertIn("\nmodel: anthropic/x\n", files["agents/black-agent.md"])
        self.assertIn("\nmodel: anthropic/lite\n", files["agents/green-agent.md"])
        self.assertIn("\nmodel: anthropic/lite\n", files["agents/sandbox-warden.md"])
        self.assertNotIn("\nmodel:", files["agents/red-agent.md"])

    def test_lite_tier_assigned_to_recon_and_sandbox_warden(self):
        claude = build.build_target(Source(), "claude", {})
        ag = build.build_target(Source(), "antigravity", {})
        for agent in ("green-agent", "sandbox-warden"):
            self.assertIn("\nmodel: haiku\n", claude["agents/%s.md" % agent])
            self.assertIn("\nmodel: flash_lite\n", ag["agents/%s.md" % agent])

    def test_token_and_speed_optimizations_reach_every_target(self):
        agent_dirs = {"claude": ("claude", "agents"), "opencode": ("opencode", "agents"),
                      "antigravity": ("antigravity", "agents"), "codex": ("codex", ".codex", "agents")}
        skill_dirs = {"claude": ("claude", "skills"), "opencode": ("opencode", "skills"),
                      "antigravity": ("antigravity", "skills"), "codex": ("codex", ".agents", "skills")}
        for t, parts in agent_dirs.items():
            for path in walk(os.path.join(DIST, *parts), (".md", ".toml")):
                self.assertIn("Bound reads and shell outputs.", read(path), path)
            black = read(DIST, *parts, "black-agent.md") if t != "codex" else \
                read(DIST, "codex", ".agents", "skills", "start-mission", "references", "black-agent.md")
            self.assertIn("Pass by reference:", black, t)
            self.assertIn("Prompt-cache order:", black, t)
            skills = os.path.join(DIST, *skill_dirs[t])
            self.assertTrue(os.path.exists(os.path.join(skills, "mission-report", "scripts", "compile_jsonld.py")), t)
            self.assertIn("compile_jsonld.py", read(skills, "mission-brief", "SKILL.md"), t)
            self.assertIn("compile_jsonld.py", read(skills, "mission-plan", "SKILL.md"), t)
            self.assertIn("compile_jsonld.py", read(skills, "mission-report", "SKILL.md"), t)
            # Keep every skill description concise so always-loaded prompt overhead stays small.
            for spath, meta in Lint().skills(skills):
                self.assertLessEqual(len(meta["description"]), 240, spath)

    def test_versions_stamped(self):
        version = read(ROOT, "src", "VERSION").strip()
        self.assertEqual(json.loads(read(DIST, "claude", ".claude-plugin", "plugin.json"))["version"], version)
        self.assertEqual(json.loads(read(DIST, "antigravity", "plugin.json"))["version"], version)
        market = json.loads(read(ROOT, ".claude-plugin", "marketplace.json"))
        self.assertEqual(market["plugins"][0]["version"], version)
        self.assertEqual(market["plugins"][0]["source"], "./dist/claude")
        self.assertEqual(json.loads(read(DIST, "opencode", "actionboard", "config.json"))["version"], version)

    def test_claude_manifest_directory_fields(self):
        # Anthropic's plugin directory wants a privacy policy for a plugin that reaches remote
        # services, and an install description that discloses the shell-command hook.
        manifest = json.loads(read(DIST, "claude", ".claude-plugin", "plugin.json"))
        self.assertTrue(manifest.get("privacyPolicyUrl", "").startswith("https://"), manifest.keys())
        self.assertIn("hook", manifest["description"])
        self.assertIn(".openshell-audit.log", manifest["description"])
        market = json.loads(read(ROOT, ".claude-plugin", "marketplace.json"))
        self.assertEqual(market["plugins"][0]["description"], manifest["description"])
        # The disclosure describes the gated Claude shim; other CLIs' hooks are not gated.
        self.assertNotIn(".openshell-audit.log", json.loads(read(DIST, "antigravity", "plugin.json"))["description"])

    def test_no_unrendered_placeholders(self):
        for path in walk(DIST, (".md", ".json", ".toml", ".ts")):
            self.assertNotRegex(read(path), r"\{\{[a-z_]+(:[a-z_]+)?\}\}", path)


class Lint(unittest.TestCase):
    """Phase 9.3: frontmatter schema per target."""

    def skills(self, root):
        for path in walk(root, "SKILL.md"):
            meta, _ = frontmatter.split(read(path))
            yield path, meta

    def test_skill_frontmatter(self):
        roots = {"claude": os.path.join(DIST, "claude", "skills"),
                 "opencode": os.path.join(DIST, "opencode", "skills"),
                 "codex": os.path.join(DIST, "codex", ".agents", "skills"),
                 "antigravity": os.path.join(DIST, "antigravity", "skills")}
        for target, root in roots.items():
            names = set()
            for path, meta in self.skills(root):
                name = os.path.basename(os.path.dirname(path))
                names.add(name)
                self.assertEqual(meta.get("name"), name, path)
                self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")
                self.assertTrue(1 <= len(meta.get("description", "")) <= 1024, path)
                if target != "claude":
                    self.assertEqual(set(meta), {"name", "description"}, path)
            if target in ("codex", "antigravity"):
                self.assertIn("start-mission", names)
            self.assertEqual("browser-actions" in names, target == "claude")

    def test_opencode_agents(self):
        for path in walk(os.path.join(DIST, "opencode", "agents"), ".md"):
            meta, _ = frontmatter.split(read(path))
            self.assertIn(meta["mode"], ("primary", "subagent"))
            self.assertLessEqual(set(meta), {"description", "mode", "model", "permission"})
            for key, value in meta["permission"].items():
                values = value.values() if isinstance(value, dict) else [value]
                self.assertTrue(set(values) <= {"allow", "ask", "deny"}, (path, key))
        cmd, _ = frontmatter.split(read(DIST, "opencode", "commands", "start-mission.md"))
        self.assertEqual(cmd["agent"], "black-agent")
        for path in walk(os.path.join(DIST, "opencode", "commands"), ".md"):
            meta, _ = frontmatter.split(read(path))
            self.assertLessEqual(set(meta), {"description", "agent", "subtask"}, path)

    def test_opencode_skill_commands(self):
        """Every user-invocable skill is in the / menu, and its agent may load skills."""
        cmds = os.path.join(DIST, "opencode", "commands")
        for s in Source().skills:
            exists = os.path.exists(os.path.join(cmds, s.name + ".md"))
            wanted = s.for_target("opencode") and s.meta.get("invocation") != "model"
            self.assertEqual(exists, wanted, s.name)
            if exists:
                meta, body = frontmatter.split(read(cmds, s.name + ".md"))
                self.assertIn("`%s` skill" % s.name, body)
                agent = meta.get("agent")
                if agent:
                    ameta, _ = frontmatter.split(read(DIST, "opencode", "agents", agent + ".md"))
                    self.assertEqual(ameta["permission"]["skill"], "allow", agent)
        for name in ("mission-brief", "mission-plan", "mission-report"):
            self.assertTrue(os.path.exists(os.path.join(cmds, name + ".md")), name)

    def test_cost_and_context_rules_reach_every_target(self):
        agent_dirs = {"claude": ("claude", "agents"), "opencode": ("opencode", "agents"),
                      "antigravity": ("antigravity", "agents"), "codex": ("codex", ".codex", "agents")}
        skill_dirs = {"claude": ("claude", "skills"), "opencode": ("opencode", "skills"),
                      "antigravity": ("antigravity", "skills"), "codex": ("codex", ".agents", "skills")}
        for t, parts in agent_dirs.items():
            for path in walk(os.path.join(DIST, *parts), (".md", ".toml")):
                text = read(path)
                self.assertIn("## Operating policy (cost and accuracy)", text, path)
                self.assertIn("Never compress these.", text, path)
                self.assertIn("Files created/changed:", text, path)
            black = read(DIST, *parts, "black-agent.md") if t != "codex" else \
                read(DIST, "codex", ".agents", "skills", "start-mission", "references", "black-agent.md")
            self.assertIn("Step 0 — Preflight", black, t)
            skills = os.path.join(DIST, *skill_dirs[t])
            for doc in ("mission-brief", "mission-plan", "mission-report"):
                self.assertIn("**Full prose, always.**", read(skills, doc, "SKILL.md"), (t, doc))
            for f in ("SKILL.md", "LICENSE.txt", "NOTICE.txt"):
                self.assertTrue(os.path.exists(os.path.join(skills, "terse-output", f)), (t, f))
            self.assertTrue(os.path.exists(os.path.join(skills, "mission-preflight", "SKILL.md")), t)

    def test_maturity_summary_reaches_every_target(self):
        skill_dirs = {"claude": ("claude", "skills"), "opencode": ("opencode", "skills"),
                      "antigravity": ("antigravity", "skills"), "codex": ("codex", ".agents", "skills")}
        for t, parts in skill_dirs.items():
            skills = os.path.join(DIST, *parts)
            report = read(skills, "mission-report", "SKILL.md")
            self.assertIn("## Maturity & Progress Summary", report, t)
            self.assertIn("actionboard-devops-mission/scripts/maturity.py", report, t)
            self.assertTrue(os.path.exists(os.path.join(
                skills, "actionboard-devops-mission", "scripts", "maturity.py")), t)
            self.assertIn("## Maturity & Progress Summary", read(
                skills, "actionboard-devops-mission", "assets", "mission-report-template.md"), t)

    def test_round2_fixes_reach_every_target(self):
        """Smoke round 2: preflight skipped .graphifyignore when a graph existed, and Green handed
        over a test command whose interpreter did not start on Windows."""
        skill_dirs = {"claude": ("claude", "skills"), "opencode": ("opencode", "skills"),
                      "antigravity": ("antigravity", "skills"), "codex": ("codex", ".agents", "skills")}
        green = {"claude": ("claude", "agents", "green-agent.md"),
                 "opencode": ("opencode", "agents", "green-agent.md"),
                 "antigravity": ("antigravity", "agents", "green-agent.md"),
                 "codex": ("codex", ".codex", "agents", "green-agent.toml")}
        for t, parts in skill_dirs.items():
            preflight = read(DIST, *parts, "mission-preflight", "SKILL.md")
            self.assertIn("**Whenever Graphify is used**", preflight, t)
            self.assertIn("py --version", read(DIST, *green[t]), t)

    def test_context7_configured_for_every_target(self):
        url = "https://mcp.context7.com/mcp"
        self.assertEqual(json.loads(read(DIST, "claude", ".mcp.json"))["mcpServers"]["context7"],
                         {"type": "http", "url": url})
        self.assertEqual(json.loads(read(DIST, "antigravity", "mcp_config.json"))["mcpServers"]["context7"],
                         {"url": url})
        self.assertEqual(json.loads(read(DIST, "opencode", "actionboard", "mcp.json"))["mcp"]["context7"]["url"], url)
        self.assertIn('url = "%s"' % url, read(DIST, "codex", ".codex", "actionboard", "mcp.toml"))

    def test_actionboard_mcp_pinned_to_release_tag(self):
        # Anthropic's plugin directory blocks unpinned uvx launchers. Each release runs the
        # server from its own tag, so bumping src/VERSION moves the pin with it.
        version = read(ROOT, "src", "VERSION").strip()
        self.assertEqual(ACTIONBOARD_MCP_SOURCE,
                         "git+https://github.com/Cloudscockpit/ab-mission-command-center@v%s"
                         "#subdirectory=packages/actionboard-mcp" % version)
        for path in walk(DIST, (".json", ".toml", ".md", ".ts")):
            self.assertNotIn("ab-mission-command-center#subdirectory=", read(path), path)
        for parts in (("claude", "skills"), ("opencode", "skills"), ("antigravity", "skills"),
                      ("codex", ".agents", "skills")):
            self.assertIn(ACTIONBOARD_MCP_SOURCE, read(DIST, *parts, "ab-goals", "SKILL.md"), parts)

    def test_actionboard_mcp_configured_for_every_target(self):
        args = ["--from", ACTIONBOARD_MCP_SOURCE, "actionboard-mcp"]
        for parts in (("claude", ".mcp.json"), ("antigravity", "mcp_config.json")):
            self.assertEqual(json.loads(read(DIST, *parts))["mcpServers"]["actionboard"],
                             {"command": "uvx", "args": args}, parts)
        self.assertEqual(json.loads(read(DIST, "opencode", "actionboard", "mcp.json"))["mcp"]["actionboard"],
                         {"type": "local", "command": ["uvx"] + args, "enabled": True})
        toml = read(DIST, "codex", ".codex", "actionboard", "mcp.toml")
        self.assertIn('[mcp_servers.actionboard]\ncommand = "uvx"\nargs = %s\n' % json.dumps(args), toml)
        self.assertIn("tool_timeout_sec = 330", toml)  # ab_login waits for the browser sign-in
        # The skills drive the board only through these tools, never the bundled CLI script.
        for skill in ("ab-login", "fetch-mission", "submit-mission"):
            text = read(DIST, "claude", "skills", skill, "SKILL.md")
            self.assertIn("ab_", text, skill)
            self.assertNotIn("submit_mission.py", text, skill)
        self.assertNotIn("submit_mission.py", read(DIST, "claude", "agents", "black-agent.md"))

    def test_codex_agents(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11+")
        for path in walk(os.path.join(DIST, "codex", ".codex", "agents"), ".toml"):
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
            self.assertTrue({"name", "description", "developer_instructions"} <= set(data), path)
            self.assertNotIn("sandbox_mode", data)
        self.assertFalse(os.path.exists(os.path.join(DIST, "codex", ".codex", "agents", "black-agent.toml")))

    def test_antigravity_agents(self):
        known = {"view_file", "list_dir", "find_by_name", "grep_search", "write_to_file",
                 "replace_file_content", "multi_replace_file_content", "run_command",
                 "read_url_content", "search_web", "invoke_subagent"}
        for path in walk(os.path.join(DIST, "antigravity", "agents"), ".md"):
            meta, body = frontmatter.split(read(path))
            self.assertTrue(set(meta["tools"]) <= known, path)
            self.assertIn(meta["model"], ("inherit", "flash_lite", "flash", "pro"))
            self.assertTrue(body.lstrip("\n").startswith("# "), path)

    def test_claude_agents(self):
        context7 = {"mcp__plugin_actionboard-v5-agentformation_context7__*", "mcp__context7__*"}
        actionboard = {"mcp__plugin_actionboard-v5-agentformation_actionboard__*", "mcp__actionboard__*"}
        allowed = {"Read", "Write", "Edit", "Bash", "PowerShell", "Glob", "Grep", "WebFetch", "WebSearch",
                   "Agent", "Skill"} | context7 | actionboard
        for path in walk(os.path.join(DIST, "claude", "agents"), ".md"):
            meta, _ = frontmatter.split(read(path))
            tools = set(meta["tools"].split(", "))
            self.assertTrue(tools <= allowed, path)
            # Smoke 2026-10-25: a tools list without MCP entries hid Context7 from Black Agent.
            self.assertTrue(context7 <= tools, path)
            # Smoke 2026-10-25: on Windows the shell tool can be PowerShell; Bash alone left none.
            self.assertEqual("Bash" in tools, "PowerShell" in tools, path)
            # Only the commander talks to the board; it needs the ActionBoard MCP tools as a subagent too.
            self.assertEqual(actionboard <= tools, path.endswith("black-agent.md"), path)
            self.assertIn(meta["model"], ("opus", "sonnet", "haiku", "inherit"))
        for path in walk(os.path.join(DIST, "antigravity", "agents"), ".md"):
            meta, _ = frontmatter.split(read(path))
            self.assertIs(meta.get("inheritMcp"), True, path)


if __name__ == "__main__":
    unittest.main()
