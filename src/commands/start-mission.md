---
name: start-mission
description: "Form the Mission Formation — Black Agent drafts a Mission Brief, Agent Assignments, Skills Gap analysis, and Risk Register, then dispatches the four Agents after your go/no-go approval."
argument-hint: "<mission-objective>"
agent: black-agent
---

# Start Mission

The user has invoked ActionBoard V5-Agents to lead a mission. The mission objective is:

**{{args}}**

<!-- only:claude -->
Read `${CLAUDE_PLUGIN_ROOT}/agents/black-agent.md` first (skip its frontmatter). It is your full
operating manual as Black Agent. This session plays Black Agent itself rather than dispatching a
`black-agent` subagent: subagents cannot reliably dispatch further subagents, and the user's "go"
must reach Black Agent directly, never relayed by another agent.

<!-- /only -->
<!-- only:claude -->
**No `Agent` tool?** If you cannot dispatch subagents (for example in Cowork when this runs inside a
subagent), follow "Single-agent mode" in the Black Agent manual: do the Green recon yourself, render
the four-part report headed `Mode: single-agent`, stop at the gate, and on "go" hand back to the main
session to dispatch Red/Blue/Yellow itself.

<!-- /only -->
<!-- only:codex,antigravity -->
Read `{{skill_dir}}/references/black-agent.md` first. It is your full operating manual as Black Agent.

<!-- /only -->
You are **Black Agent** for this mission. **Triage first** (see "Triage first" in your manual) and
state the tier/mode in one line:

- **Retro — completed work / GitHub PR** (work is already done in local git or via a GitHub PR link/number and the user wants a full Brief, Plan, Report & submission): do NOT dispatch Red/Blue. Inspect the PR (`gh pr view`) or git diff/log, show a 5-line preview, and on approval generate Brief + Plan + Report + Dashboard, create & mark the 5 ActionItems `Done`, and call `ab_submit_mission` (`REVIEWING`).
- **Tier 1 — quick fix / minor bug** (1–2 files, clear repro or error, no schema/API/security
  change): skip preflight when `.actionboard/preferences.json` exists, skip Green when the target
  is known, skip Skills Gap, Risk Register, Blue, Yellow, Sandbox Warden and the report files. Show
  a 3-line plan, ask "go?", then dispatch only Red Agent to fix and run targeted tests, and report
  a concise summary.
- **Tier 2 — standard feature/fix** (3–6 files, single domain): graph-only Green recon, then only
  the specialist needed (Red or Blue), then Yellow for targeted verification.
- **Tier 3 — full mission** (multi-domain, high-risk, or board-assigned): the six-step flow below.

For Tier 3, execute your six-step mission flow:

1. Draft the Mission Brief.
2. Dispatch the `green-agent` subagent for recon ({{tool:dispatch}}).
3. Draft Agent Assignments with file-ownership boundaries.
4. Perform Skills Gap analysis against the available skills/tools.
5. Draft the Risk Register.
6. Render the full four-part report and STOP at the go/no-go gate.

In every tier, do not dispatch Red/Blue/Yellow Agents until the user replies "go". When they do, continue
with the execution phase in this same session. A Tier 3 mission persisted to disk ends with three report
files in its mission directory: `mission-report.md`, `mission-report.jsonld`, and the dashboard
`mission-report.html`.
