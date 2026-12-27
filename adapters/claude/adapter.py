"""Claude Code: a plugin (dist/claude) plus a single-plugin marketplace at the
repository root (.claude-plugin/marketplace.json -> ./dist/claude)."""

import json
from collections import OrderedDict

from aflib import frontmatter
from aflib.common import ACTIONBOARD_MCP_SOURCE, mcp_json
from aflib.model import adapter_file, adapter_tree, bash_mode, caps, render_text, render_tree, target_meta

NAME = "claude"
LABEL = "Claude Code"
MODELS = {"strong": "opus", "fast": "sonnet", "lite": "haiku", "inherit": "inherit"}
# Plugin-bundled MCP tools are named mcp__plugin_<plugin>_<server>__<tool>.
CONTEXT7_PLUGIN_TOOLS = "mcp__plugin_actionboard-v5-agentformation_context7__*"
ACTIONBOARD_TOOLS = ["mcp__plugin_actionboard-v5-agentformation_actionboard__*", "mcp__actionboard__*"]

TOOLS = {
    "dispatch": "the `Agent` tool",
    "parallel": "Use multiple `Agent` tool calls in a single message.",
    "skill": "the `Skill` tool",
    "skill_creator": "the `skill-creator` skill via the `Skill` tool",
    "reload": "after /reload-plugins",
    "read": "the `Read` tool",
    "glob": "`Glob`",
    "grep": "`Grep`",
    "shell": "`Bash`",
    "webfetch": "`WebFetch`",
}


def description(p):
    """Install description plus the Claude-only hook disclosure: Anthropic's directory review
    fails a plugin whose description does not tell users what its tool hooks do."""
    return "%s %s" % (p["description"], p["claudeHookDisclosure"])


def values(skill=None):
    v = {"tool:" + k: t for k, t in TOOLS.items()}
    v["skills_root"] = "${CLAUDE_PLUGIN_ROOT}/skills"
    v["args"] = "$ARGUMENTS"
    v["actionboard_mcp_source"] = ACTIONBOARD_MCP_SOURCE
    if skill:
        v["skill_dir"] = "${CLAUDE_PLUGIN_ROOT}/skills/" + skill
    return v


def tools(agent):
    c = caps(agent)
    bash = bash_mode(c["bash"])
    out = []
    if c["read"]:
        out.append("Read")
    if c["write"]:
        out.append("Write")
    if c["edit"]:
        out.append("Edit")
    if bash != "deny":
        # Claude Code on Windows may expose the shell as PowerShell instead of
        # Bash; a subagent listing only Bash then has no shell at all.
        out += ["Bash", "PowerShell"]
    if c["read"]:
        out += ["Glob", "Grep"]
    if c["webfetch"]:
        out.append("WebFetch")
    if c["websearch"]:
        out.append("WebSearch")
    if c["delegate"]:
        out.append("Agent")
    if c["skills"]:
        out.append("Skill")
    # Context7 is mandatory for every agent (operating policy). A tools list
    # without MCP entries hides it from subagents, so name both the server this
    # plugin bundles and a user-configured `context7` server.
    out += [CONTEXT7_PLUGIN_TOOLS, "mcp__context7__*"]
    if c["delegate"]:  # only the commander (Black Agent) talks to the ActionBoard board
        out += ACTIONBOARD_TOOLS
    return out


def build(src, out, models):
    models = dict(MODELS, **models)
    for a in src.agents:
        if not a.for_target(NAME):
            continue
        meta = OrderedDict(name=a.name, description=a.meta["description"])
        meta["tools"] = ", ".join(tools(a))
        meta["model"] = models[a.meta.get("model_tier", "inherit")]
        meta.update(target_meta(a.meta, NAME))
        out.add("agents/%s.md" % a.name, frontmatter.join(
            meta, render_text(a.body, NAME, values(), "agents/" + a.name)))

    # Commands ship as skills: Cowork loads skills, and a same-named command plus skill
    # would collide. A skill named start-mission is still invoked as /start-mission.
    for c in src.commands:
        meta = OrderedDict(name=c.name, description=c.meta["description"])
        meta.update(target_meta(c.meta, NAME, drop=("name", "description", "targets", "agent")))
        out.add("skills/%s/SKILL.md" % c.name, frontmatter.join(
            meta, render_text(c.body, NAME, values(c.name), "commands/" + c.name)))

    for s in src.skills:
        if not s.for_target(NAME):
            continue
        meta = OrderedDict(name=s.name, description=s.meta["description"])
        inv = s.meta.get("invocation")
        if inv == "model":
            meta["user-invocable"] = False
        elif inv == "user":
            meta["disable-model-invocation"] = True
        for k, v in target_meta(s.meta, NAME).items():
            meta[k] = render_text(v, NAME, values(s.name), s.name) if isinstance(v, str) else v
        vals = values(s.name)
        out.add("skills/%s/SKILL.md" % s.name, frontmatter.join(
            meta, render_text(s.body, NAME, vals, "skills/" + s.name)))
        out.add_tree("skills/%s/" % s.name, render_tree(s.files, NAME, vals, "skills/" + s.name))

    out.add("hooks/hooks.json", adapter_file("claude", "hooks", "hooks.json"))
    out.add("hooks/run-hook.sh", adapter_file("claude", "hooks", "run-hook.sh"))
    out.add_tree("hooks/", adapter_tree("common", "hooks"))
    out.add_tree("hooks/core/", src.hooks_core)

    p = src.package
    manifest = OrderedDict([
        ("name", p["name"]), ("displayName", p["displayName"]), ("version", src.version),
        ("description", description(p)), ("author", p["author"]),
        ("homepage", p["homepage"]), ("repository", p["repository"]),
        ("license", p["license"]), ("privacyPolicyUrl", p["privacyPolicyUrl"]),
        ("keywords", p["keywords"]),
    ])
    out.add(".claude-plugin/plugin.json", json.dumps(manifest, indent=2, ensure_ascii=False))
    out.add(".mcp.json", mcp_json("claude"))


def root_files(src):
    """Files written at the repository root (outside dist/)."""
    p = src.package
    market = OrderedDict([
        ("$schema", "https://anthropic.com/claude-code/marketplace.schema.json"),
        ("name", p["name"]),
        ("description", "Single-plugin marketplace for %s: mission-style multi-agent "
                        "orchestration with a Black planner agent and four specialist "
                        "agents (Red/Blue/Green/Yellow)." % p["displayName"]),
        ("owner", p["owner"]),
        ("plugins", [OrderedDict([
            ("name", p["name"]), ("displayName", p["displayName"]),
            ("description", description(p)), ("author", p["author"]),
            ("category", p["category"]), ("source", "./dist/claude"),
            ("version", src.version), ("license", p["license"]),
            ("homepage", p["homepage"]), ("repository", p["repository"]),
            ("keywords", p["keywords"]),
        ])]),
    ])
    return {".claude-plugin/marketplace.json": json.dumps(market, indent=2, ensure_ascii=False) + "\n"}
