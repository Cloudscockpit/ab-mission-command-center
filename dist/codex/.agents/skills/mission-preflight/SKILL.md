---
name: mission-preflight
description: Step 0 cost-efficiency preflight — verify Context7 MCP, check Graphify code graph nodes, offer terse output, check context budget, and preset up to 2 project-local domain skills.
---

> Paths written `<skill-dir>/...` are relative to the directory that contains this SKILL.md.

# Mission preflight

Run once at the start of a mission (Black Agent, Step 0). Each check is fast when it has already
passed. Write this report in full prose; it is a mission document.

Preferences live in `.actionboard/preferences.json` in the project root:

```json
{
  "graphify": "enabled",
  "terse_output": "declined",
  "domain_skills": { "status": "enabled", "domain": "backend", "stack": "python", "skills": ["backend-architecture", "backend-security-perf"] }
}
```

Values are `enabled` or `declined`. A missing key means the user has not been asked yet.

## 1. Context7 MCP (mandatory)

Check that the Context7 MCP tools are available to you (`resolve-library-id` and `query-docs`;
the exact tool name carries a prefix that depends on the CLI). Call `resolve-library-id` once
with any well-known library to prove the server answers.

- **Available:** continue.
- **Missing or failing:** STOP the mission. Tell the user, in full sentences, that Context7 is
  required so agents can verify current library, MCP, and plugin versions, and how to fix it:
  re-run `python scripts/install.py --target <cli> ...` from the ActionBoard repository, which
  configures the hosted server `https://mcp.context7.com/mcp`, then restart the CLI. An optional
  `CONTEXT7_API_KEY` raises rate limits. Do not continue without it.

## 2. Graphify (ask before installing)

Goal: agents read a lightweight code graph instead of raw files.

0. **Whenever Graphify is used**, first make sure `.graphifyignore` lists the agent tooling
   folders (see step 5). If you had to create it or add lines, an existing graph still contains
   the tooling: rebuild it with step 5 instead of updating it.
1. `./graphify-out/graph.json` exists → run `graphify update .` (offline, no LLM, only changed
   files) if `graphify` is on PATH, then continue.
2. `graphify` is on PATH but there is no graph → build it offline (step 5).
3. `graphify` is not on PATH and preferences say `"graphify": "declined"` → skip; recon falls
   back to reading files.
4. `graphify` is not on PATH and the user has not been asked → show this note, then ask:

   > **Graphify** indexes your code into a lightweight graph map. Agents then read that map
   > instead of raw files, which saves input tokens and significantly reduces API cost. It is an
   > open-source Python package (`graphifyy`, Apache-2.0, no telemetry) and builds the code graph
   > offline without any API key.
   >
   > Install Graphify (`graphifyy` 0.9.95) now? **yes / no**

   Record the answer in preferences. On **yes**, install with the first tool that exists:

   ```sh
   uv tool install "graphifyy==0.9.95"
   pipx install "graphifyy==0.9.95"
   python -m pip install --user "graphifyy==0.9.95"     # Windows: py -m pip ...
   ```

   Before pinning, check the current release with Context7 or `https://pypi.org/pypi/graphifyy/json`
   and tell the user if a newer version exists; install the version the user agrees to.
5. Build the graph offline (zero tokens, no API key). First make sure `.graphifyignore` in the
   project root keeps agent tooling out of the graph: create it, or append only the lines that
   are missing, so that it contains:

   ```text
   # ActionBoard: keep agent CLI tooling out of the code graph
   .opencode/
   .agents/
   .codex/
   .claude/
   .actionboard/
   graphify-out/
   opencode.json
   ```

   Without it, the graph indexes the installed ActionBoard hooks and plugins instead of the
   user's code. Then build:

   ```sh
   graphify extract . --code-only
   graphify cluster-only . --no-label --no-viz
   ```

   On Windows the shell tool may be PowerShell rather than Bash; the commands are the same.

   Confirm `graphify-out/GRAPH_REPORT.md` exists. Suggest adding `graphify-out/` to
   `.gitignore`; do not edit `.gitignore` without asking.

Never run `graphify install`, `graphify <cli> install`, or `graphify hook install`: they change
global CLI configuration and are out of scope for a mission.

## 3. Terse output (ask before enabling)

If preferences have no `terse_output` key, show this note, then ask:

> **Terse output** (rules derived from Caveman, bundled with ActionBoard, nothing to download)
> optimizes and cuts down output tokens to reduce generation cost. It applies only to background
> agent chatter. Mission plans, mission reports, source code, commit messages, and security
> reviews always stay in full, standard prose.
>
> Enable terse output for this project? **yes / no**

Record the answer. When `enabled`, add the line `Terse output: on` to every assignment you
dispatch, and follow the `terse-output` skill for your own chatter.

## 4. Context budget (automatic, zero-install)

Check whether a context-budgeting MCP (such as `context-mode` tools `ctx_execute` / `ctx_search`) is
available in this session. Do not install anything; simply note `active` or `built-in policy only`.
All Agents automatically follow the bounded-read (`<= 300` lines) and filtered-output (`-q --tb=short`,
`--stat`, `tail -n 50`) operating policy regardless.

## 5. Domain & stack skill preset (max 2, project-local — ask before installing)

Goal: equip the project with **at most 2** high-signal skills tailored to the user's domain and
stack without bloating global configuration or every-turn context.

1. Read `<skill-dir>/domain-presets.json`.
2. Detect the user's **domain and stack** from the mission objective and project root signals
   (`package.json`, `pyproject.toml`, `pubspec.yaml`, `Dockerfile`, `docs/`, etc.). Supported
   domains: `backend`, `frontend`, `mobile`, `cloud-devops`, `video-editing`, `sales-marketing`,
   `ngo`, `content-creation`, `product-management`, and `hr-admin`.
3. Check `.actionboard/preferences.json` for `domain_skills`:
   - If `domain_skills.status` is `"enabled"` or `"declined"` for the same `domain`, skip asking
     and report the existing preset.
   - Otherwise, propose the **2 skills** for the detected domain (tailored to the detected stack)
     and ask:
     > Detected domain: **<domain>** (<stack or focus>). Install/preset these 2 project-local
     > skills in `<project-skill-dir>`?
     > 1. `<skill-1>` — <purpose>
     > 2. `<skill-2>` — <purpose>
     >
     > Proceed? **yes / no**
4. On **yes**:
   - Install or scaffold **inside the project repo only** (`.claude/skills/` for Claude Code,
     `.agents/skills/` for Codex/Antigravity, `.opencode/skills/` for OpenCode — never globally).
   - **Cowork / no writable project repo:** these skill directories assume a Claude Code project
     checkout. If the session has no project folder you can write to (for example a Cowork
     session with no folder selected), do not scaffold; say so, record `"domain_skills": { "status": "declined", "domain": "<id>" }`,
     and continue. The presets file itself is always read from the plugin (`<skill-dir>/domain-presets.json`),
     never from the project.
   - If a vetted registry skill matches the stack, install it project-locally; otherwise scaffold
     concise (`<= 80` lines) project-local `SKILL.md` files using the domain preset's `purpose`
     and `focus` areas tailored to this repo's stack.
   - Record `"domain_skills": { "status": "enabled", "domain": "<id>", "stack": "<stack>", "skills": ["<s1>", "<s2>"] }`
     in `.actionboard/preferences.json`.
5. On **no**, record `"domain_skills": { "status": "declined", "domain": "<id>" }`.

## 6. Preflight report

Write the preferences file, then report in full prose:

| Check | Result | Detail |
|---|---|---|
| Context7 MCP | ready / missing | tool that answered |
| Graphify | graph ready / declined / install failed | version, node count from GRAPH_REPORT.md |
| Terse output | on / off | |
| Context budget | active / built-in policy only | MCP name if present, plus bounded reads & quiet logs |
| Domain skills | preset (2) / declined / skipped | domain, stack, and project-local skill names |

End with `Files created/changed:` listing `.actionboard/preferences.json`, `graphify-out/` if it
was built, any project-local skills created, or `none`.
