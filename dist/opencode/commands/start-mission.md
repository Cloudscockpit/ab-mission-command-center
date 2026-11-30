---
description: Form the Mission Formation — Black Agent drafts a Mission Brief, Agent Assignments, Skills Gap analysis, and Risk Register, then dispatches the four Agents after your go/no-go approval.
agent: black-agent
---

# Start Mission

The user has invoked ActionBoard V5-Agents to lead a mission. The mission objective is:

**$ARGUMENTS**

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
2. Dispatch the `green-agent` subagent for recon (the `task` tool, with `subagent_type` set to the agent name).
3. Draft Agent Assignments with file-ownership boundaries.
4. Perform Skills Gap analysis against the available skills/tools.
5. Draft the Risk Register.
6. Render the full four-part report and STOP at the go/no-go gate.

In every tier, do not dispatch Red/Blue/Yellow Agents until the user replies "go". When they do, continue
with the execution phase in this same session. A Tier 3 mission persisted to disk ends with three report
files in its mission directory: `mission-report.md`, `mission-report.jsonld`, and the dashboard
`mission-report.html`.
