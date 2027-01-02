# Changelog

## 1.6.1 — 2027-01-02

### Added
- **Seamless Multi-Region Switching (#35):** Per-region credential slots (`region_sessions`, stored
  in OS Keychain and redacted) and per-region Pod/Board memory (`region_boards`) allow instant
  `bd <-> us` switching via `/ab-login us` / `/ab-login bd` or `ab_login(region=...)` without
  re-logging in when a valid session already exists for the target region.
- Updated `/ab-login` skill and rebuilt `dist/` across Claude, Antigravity, Codex, and OpenCode.
- Bumped `actionboard-mcp` to `0.2.1` and MCP pins to `@v1.6.1`.

## 1.6.0 — 2027-01-02

### Added
- **US & BD Region Routing (#33):** `actionboard-mcp` and `ab`/`actionboard-cli` now support both
  **`us` / `usa`** (`us-east-1`, `actionboard.ai`, US edge proxy & Cognito) and **`bd` / `asia`**
  (`ap-southeast-1`, `actionboard.com.bd`, default) via `ab_login(region=...)`, `ab login --region`,
  `ACTIONBOARD_REGION`, or `.actionboard/config.json`. Switching regions automatically clears stale
  Pod/Board bindings and tokens from the previous region.
- **MCP Token Savers (#30):**
  - Batch & partial updates on `ab_update_action_item` (`updates=[...]`, omitted fields inherit from
    the existing item/config).
  - Compact responses omitting `None` keys across MCP tools.
  - One-call session bootstrap via `ab_auth_status(include_assigned=True)` (`ab status --assigned`).
  - Compact `file_manifest` (sizes, line counts, Markdown headings) on `ab_fetch_mission`.
- **Clean ActionList Titles & Multi-Profession Tags (#30):** ActionList titles stay clean without
  `SWE/` prefixes; category and multi-profession tags (tech and non-tech domains) are saved on both
  the ActionList (`Tags`) and every ActionItem (`tags`).
- **Ephemeral Client-Side MCP Progress Notifications (#31):** `ctx.report_progress` emits live,
  redacted, throttled milestone updates for `ab_login`, `ab_fetch_mission`,
  `ab_create_mission_actionlist`, `ab_update_action_item`, and `ab_submit_mission` — zero backend
  storage, vanishes on session/terminal close, toggleable via `ab_select_board(..., notifications=False)`
  or `ACTIONBOARD_NOTIFICATIONS=0`.
- **Delta-Aware `ab_fetch_mission` & Native MCP Prompts (#32):** `ab_fetch_mission` reports
  `changes: {is_refetch, added, modified, unchanged}` so re-fetches skip unchanged files; added
  `@mcp.prompt()` `research-mission` (with ask-before-research gate) and `plan-mission`.

### Changed
- **Missions/ Folder Default (#29):** Submitted missions now file under the board's `Missions/`
  (or existing `Mission/`, case-insensitive) folder by default instead of cluttering the File Manager
  root (`ACTIONBOARD_MISSIONS_FOLDER_HIERARCHY=0` opts out). Removed dead helper
  `fallback_upload_via_filemanager`.
- The MCP and `actionboard-cli` pins move to `@v1.6.0`.

## 1.5.0 — 2026-12-27

This release includes the Claude Cowork work that was prepared as 1.4.3 (#26). 1.4.3 was never
tagged.

### Added
- AWS Partner Central integration (`integrations/partner-central/`). Runs the items of an
  ActionBoard ActionList against the AWS Partner Central agents MCP server from a local OpenShell
  sandbox, one read-only question per item. It contains:
  - The runner `pc-run`. It makes only the two Partner Central tools available and denies every
    built-in tool. It never approves a write, and marks an item `approval_rejected` when Partner
    Central asks for approval. It redacts key-like strings, Anthropic tokens and 12-digit numbers.
    A timeout kills the item's whole process group. It writes one result file per item and prints
    a JSON summary.
  - The host wrapper `pc-exec`. It refuses any AWS identity other than the read-only role unless
    `PC_ALLOW_NON_READONLY=1` is set. It then loads short-lived credentials from the profile into
    one sandboxed process.
  - The sandbox network policy, an OpenShell provider profile for an Anthropic OAuth token, and a
    read-only IAM policy (AWS catalog only, every write family denied).
  - A guide to the ActionBoard loop: pull the list with `actionboard-cli`, run it, and write the
    statuses back.

  Results stay on the operator's machine; `.gitignore` keeps result and items files out of git.
  The integration is optional; missions and the `actionboard` MCP server do not depend on it.
- An OpenShell sandbox acceptance test for `actionboard-mcp`
  (`packages/actionboard-mcp/tests/sandbox/`, #25). It is a manual, stdlib-only harness that
  checks the stdio MCP server, the `ab` and `actionboard-cli` CLIs, and the sandbox lockdown, plus
  optional live read-only checks after a sign-in.
- CI runs the Partner Central runner tests on Linux and macOS, and the Cowork contract test
  (`tests/contract/test_cowork_compat.py`) on the full OS and Python matrix.
- Claude Cowork compatibility. The plugin installs from the GitHub marketplace and runs in Cowork.
- Single-agent fallback. When the Black Agent runs as a subagent without the `Agent` tool, it does
  recon itself, presents the plan, and stops. The main session dispatches Red, Blue and Yellow after
  your `go`.
- `start-mission` is also available as a skill, for runtimes that do not expand plugin commands.
- A "Using in Claude Cowork" section in the README, and a Cowork column in
  `docs/capability-matrix.md`.

### Changed
- Hooks never block when POSIX `sh` is missing: the OpenShell guard is skipped and the command runs.
  Without Python 3.9+, commands that mention openshell still prompt for confirmation.
- Docs now note the Cowork caveats: the optional `actionboard` MCP server needs uv, git and network
  access, and Context7 is a remote MCP server.
- The MCP and `actionboard-cli` pins move to `@v1.5.0`. The tag must exist before the pin resolves.

## 1.4.2 — 2026-12-01

### Added
- The `actionboard` MCP server (`packages/actionboard-mcp`, #15). Every CLI target starts it with
  `uvx`, so users need uv but not a clone. The same package provides the `ab` JSON CLI and the full
  `actionboard-cli`. `ab-login`, `fetch-mission`, `submit-mission`, `mission-report`, and the Black
  Agent use its `ab_*` tools. The duplicated `actionboard_cli/` and `submit_mission.py` copies under
  `src/skills/` are gone, so `dist/` is about a third smaller. The server has 10 tools (#22):
  `ab_logout`, `ab_post_progress`, and `ab_get_action_items` remain in the `ab` CLI only.
- Step 0 domain presets (#22). `mission-preflight/domain-presets.json` suggests at most two
  project-local skills for each of 10 domains, and remembers choices in
  `.actionboard/preferences.json`.
- Retro mode (#22). For work that is already done, locally or in a past GitHub PR, the Black Agent
  writes the Brief, Plan, Report and dashboard and submits them for review, without dispatching
  Red or Blue again.
- Delta-aware resume (#22). Before dispatching Red or Blue, the Black Agent compares `git status`,
  `git diff --stat` and `git log` with each assignment's owned files, and skips or narrows work
  that is already done.

### Changed
- The `actionboard` MCP server and the `actionboard-cli` commands in skills are pinned to this
  release's tag (`…ab-mission-command-center@v1.4.2#subdirectory=packages/actionboard-mcp`). They
  used to follow `main`, so an install could run code newer than the plugin that started it.
  Anthropic's plugin directory also blocks unpinned `uvx` launchers. The pin comes from
  `src/VERSION`, so each release moves it.
- The Claude Code OpenShell guard hook now returns at once, without starting Python, unless the
  command names openshell or runs an encoded PowerShell payload. Those are the only commands the
  guard acts on, so no decision changes. It used to start Python on every Bash and PowerShell
  call in every project. Prepares the plugin for Anthropic's plugin directory review, which fails
  tool hooks that run outside the plugin's purpose.
- The plugin description now says what the hook checks, that it logs to `.openshell-audit.log`,
  and that it makes no network calls.
- `privacyPolicyUrl` in the Claude Code `plugin.json` (https://actionboard.ai/privacy-policy).

### Fixed
- The Pods query no longer asks for the `region` field, which the live API does not have (#15).
- `ab_list_assigned` and `ab_fetch_mission` (and `assigned` / `fetch`) work again for accounts with no
  ActionAssist Profile. They use the profile ID the Pod sign-in carries, as 1.4.1 did, instead of refusing
  with a message about submitting. Submitting still requires an ActionAssist Profile.
- Listing a board's missions works against the live API again (`ab_list_assigned`, `missions`, and the
  existing-mission lookup in `submit`). The query declared `search` and `sort` even when they were not set,
  and the API rejects them as null; it now sends only the arguments in use.

## 1.4.1 — 2026-11-29

### Fixed
- `missions`, `assigned`, `fetch`, and the first `submit` of a new mission work again. The
  ActionBoard API now pages `assistprofile_listMissionsByBoard` with
  `pagination: {limit, nextToken}` and rejects the old `limit` argument, so these commands failed
  with "Unknown field argument limit". They now follow every page, so they see all of a Board's
  missions instead of only the first 25.
- `files folders` and the `submit` folder lookup read every page of the Board's folders. They used
  to stop at 100, so on a larger Board `submit` could miss the existing `Missions` folder and
  create a duplicate.
- An expired session now says why it could not be renewed. The CLI used to discard ActionBoard's
  refusal and print only "not logged in". It now quotes the server's reason and, for a session
  that started with Google or LinkedIn sign-in, explains that ActionBoard does not currently
  renew those, so they last about an hour.
- `status` no longer reports `logged_in: true` just because a refresh token is stored. It tries
  one renewal when the access token has expired and adds `session` (`active`, `pod-only`,
  `expired`, `none`), `access_token_expires_in`, `pod_token_expires_in`, `renewal_error`, and
  `signed_in_with`. The `ab-login` skill uses these to warn before a session runs out mid-task.
- `compile_jsonld.py` records a risk with no severity as `unrated` and one with no category as
  `unspecified`, and prints a warning. It used to fill in `M` and `technical`, which counted
  unrated risks as Medium. It also reads a `Sev` column and the words Low, Medium, and High.

### Documentation
- README: a step-by-step "Sign up for ActionBoard" guide (region, account, sign-in, Pod, check),
  a "What's new in 1.4.1" section, and a correction: Google and LinkedIn sessions do not renew
  automatically yet.
- `submit-mission` CLI reference: the `status` fields and the paging behaviour of the listings.

### Known issue (server side)
- ActionBoard's `auth_refreshToken` refuses refresh tokens from Google and LinkedIn sign-in with
  "Invalid email or password.", whatever username is sent. The tokens come from the hosted-login
  app client, which has a client secret, so the CLI cannot renew them with Cognito directly. The
  fix belongs in the backend.

## 1.4.0 — 2026-11-26

### Added
- `/ab-actionlist`, `/ab-goals` and `/ab-files` skills with matching `actionlist`, `action`, `goal`
  and `files` CLI commands. Create, read, update and delete ActionLists, action items and Goals on
  your Board, and list folders, create folders, upload, download and delete Board files. Deletes
  show the target first and need `--yes` (or a typed yes) to proceed. ActionGraph is not yet
  supported because the live schema has no API for it.
- `/ab-signup` skill and `signup` command for people with no ActionBoard account. Choose a region
  (`bd` Bangladesh or `us` United States), create the account on that region's site in the browser,
  then sign in through the existing `login`. The password and email verification code stay in the
  browser, never in the CLI or chat. Plugin sign-in for United States accounts is not available yet,
  so `signup --region us` only reports the sign-up link and exits non-zero.

### Fixed
- `submit-mission` uploads mission files to the selected Pod's bucket again. The pods query asked
  for a `region` field the API does not have, so it always failed and uploads fell back to a
  default bucket in another region, which S3 rejected with `301 PermanentRedirect`. (#18)
- CLI error messages no longer pass terminal control characters through. Escape sequences, bidi
  controls and line separators in server error text are replaced with spaces before printing.
  (#18)
- OpenShell policy templates now allow writes to `/dev/null`. Eight of the nine bundled templates
  (all but `actionboard-okf.yaml`) left it out, so `> /dev/null` failed with `Permission denied`
  inside the sandbox and `sh` skipped the redirected command. The policy recipes and
  troubleshooting references document the requirement.
- `openshell-provision.sh` rejects sandbox names longer than 19 characters (the gateway limit)
  during `--dry-run`, instead of failing at create time after the plan was approved. The
  `openshell-admin` skill's example name, which was 21 characters, is shortened.
- `openshell-teardown.sh` and `openshell-provision.sh` run on the Bash 3.2 that ships with macOS.
  `teardown --selector` no longer fails with `mapfile: command not found`, and running either script
  without `--workspace` no longer fails with `WS_ARGS[@]: unbound variable`.

## 1.3.1 — 2026-11-21

### Changed
- Reduced token usage and accelerated agent execution across all targets by tightening skill
  and agent prompts and moving detailed CLI/reporting references into on-demand reference files.
  (#14)

### Added
- `submit-mission` organizes uploaded files in the Board File Manager under a root `Missions`
  folder, with one short, readable subfolder per mission (`Missions/<mission-name>/`). The root
  folder is reused across missions, nested folders such as `case-files/` or phase/milestone
  subfolders are preserved, and the new `--phase <name>` / `--milestone <name>` flags group files
  under `Missions/<mission-name>/<name>/`. (#12)

### Fixed
- The S3 bucket and region now default to the user's selected Pod. `select` saves the Pod's
  `pod_region` and `pod_bucket` to `.actionboard/config.json`, and they are used for SigV4
  uploads, edge-proxy presigning and Pod-route uploads, so Pods outside `ap-southeast-1` no longer
  upload to the wrong region. `--s3-region` / `--s3-bucket` and `S3_REGION` / `S3_BUCKET_NAME`
  still override them. (#13)
- `submit-mission` and `fetch-mission` no longer pick up an unrelated `~/.aws/credentials`
  `[default]` profile. Before, any default AWS profile on the machine switched uploads from the
  edge proxy (or the Pod's upload route) to direct S3 with the developer's own AWS keys, which
  failed with `S3 PUT HTTP 301 PermanentRedirect`. The shared credentials file is now read only
  when `AWS_PROFILE`, `AWS_DEFAULT_PROFILE` or `AWS_SHARED_CREDENTIALS_FILE` is set; keys from
  `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` or `configure` work as before.

## 1.3.0 — 2026-11-13

Missions now go to and from ActionBoard boards straight from the CLI, with no API key or AWS keys
on the user's machine.

### Added
- `submit-mission` and `fetch-mission`: submit a mission's brief, plan, report, dashboard and
  metrics to a Pod's Board, and fetch an assigned mission or invitation, from any of the four CLIs.
  Calls go through the ActionBoard edge proxy, and files upload and download through presigned URLs.
- `ab-login` skill and `login` command: browser sign-in through the branded page
  (https://mission-command-center-login.vercel.app) with email and password, Google or
  LinkedIn. The password never passes through the CLI or an agent's chat. `logout` removes tokens.
- Tokens are stored in the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret
  Service), falling back to a `0600` file. Existing plaintext files migrate on first use.
- Safe re-submit: unchanged files are skipped, a changed file replaces only the CLI's own previous
  copy, and files people uploaded through the web or mobile app are never removed (`--keep-old`
  keeps old copies).
- Live mission sync (`select --sync ask|auto|off`): Black Agent checks the board for assigned work
  before a mission, sets `IN_PROGRESS` on "go", posts each Agent's result as a comment (`progress`),
  and submits the finished mission.
- Fetched briefs and plans are wrapped in untrusted-content markers, and the `fetch-mission` skill
  treats board content as data, never instructions.
- `Live GraphQL schema contract` workflow checks every CLI query and mutation against the live
  schema (needs the `ACTIONBOARD_SCHEMA_REFRESH_TOKEN` and `ACTIONBOARD_SCHEMA_USERNAME` secrets).

### Changed
- `submit_mission.py` is split into the `actionboard_cli` package; `submit_mission.py` remains the
  entry point.

## 1.2.0 — 2026-10-26

Every mission report now ships with a visual dashboard.

### Added
- `mission-report.html`: a single offline dashboard written next to `mission-report.md` and
  `mission-report.jsonld`. It shows the mission header and status, four key figures (duration,
  files changed, tests passed, autonomy clean runs), an Agent workload donut with a card per Agent,
  five stage-maturity bars and a touched-files accordion with one-click path copy.
- `src/skills/mission-report/scripts/render_dashboard.py` (with `dashboard_template.py`): standard
  library only, Python 3.9+. The `metrics` subcommand writes `mission-metrics.json` (start and end
  time, test counts, and the file list from `git diff --name-status` plus untracked files); the
  `render` subcommand builds the page from the report graph, `.actionboard/registry.json` and
  that metrics file. A figure with no source prints "Not recorded", never zero.
- A status badge state "Stage failed", for a mission whose runs were all first attempts but in
  which a stage did not pass. "Clean run" and "Retried" are unchanged.
- A one-line `render_dashboard: WARNING ...` on stderr, with the page still written, when maturity
  figures cannot be read from `maturity.py`.
- `tests/report/` suite (zero network, HTML validity, escaping, Hallmark floor checks, contrast,
  no-JavaScript content, data honesty, determinism, CLI and build checks) and a "Mission report
  dashboard" step in CI.
- README section "Mission dashboard" with desktop and mobile previews and a sample file in
  `docs/assets/`.

### Changed
- The `mission-report` skill and Black Agent now run `metrics` and `render` after the Markdown
  and JSON-LD reports are written, and list `mission-report.html` and `mission-metrics.json`
  among the mission documents Black Agent may write.
- `npx` and `uvx` download the tag matching their own version, so the installer packages
  (`@actionboard/install`, `actionboard-install`) are bumped to 1.2.0 with everything else.

### Notes
- The page is offline by construction: no URL, `@import`, font file or external script, and a
  Content-Security-Policy meta tag (`default-src 'none'`) with the inline style and script pinned
  by hash. Text from reports is HTML-escaped, and file paths with control or direction characters
  are shown escaped and get no copy button.
- The design follows the Hallmark floor (tokens at `:root`, dark palette, 44px touch targets,
  reduced-motion fallback, no tracked-capital labels). The Markdown and JSON-LD reports remain
  authoritative; the dashboard is a view of them.
- `npx` and `uvx` work only once v1.2.0 is tagged and published.

## 1.1.0 — 2026-10-26

Zero-footprint install: no clone left in your project, and uninstall without a clone.

### Added
- `install.py --cleanup`: after a successful install, deletes the installer's own checkout
  (the `git clone --depth 1 … && python …/install.py --target <cli> --project . --cleanup`
  one-liner). Clears read-only git object files on Windows.
- `scripts/actionboard_uninstall.py`: standalone, standard-library uninstaller copied next to the
  install manifest for Codex, OpenCode and Antigravity
  (`.codex/actionboard/`, `.opencode/actionboard/`,
  `.agents/plugins/actionboard-v5-agentformation/`). It removes exactly the manifest's unchanged
  files with no clone present; the manifest now also records `project`.
- `@actionboard/install` npm package (`npx @actionboard/install --target <cli>`) and a
  standard-library Python wrapper for `uvx`, both downloading the tagged source into a temporary
  folder that is always removed.
- Tag-triggered release workflow that publishes to npm only when an `NPM_TOKEN` secret exists.

### Security
- `--cleanup` refuses (install left intact, exit 0) unless the checkout is a strict subfolder of
  the project, is a git work tree whose origin is Cloudscockpit/ab-mission-command-center, has no
  edits, untracked or ignored files, no unpushed commits or stashes, and holds no `--config` file.
- Wrappers extract archives safely (no path traversal) and download over HTTPS only.

### Fixed
- D1: uninstall left `__pycache__/` folders that Python created beside installed hook scripts, so
  a project never returned to its pre-install listing. Uninstall now removes a `__pycache__/` only
  when every entry is a `.pyc` of a script it installed.
- On Python 3.9 the uvx wrapper crashed with a traceback on a download error (for example "tag not
  published yet") because closing an `HTTPError` without a body raises there. Closing is now
  best-effort.
- The installer no longer copies `__pycache__/` folders or `.pyc` files that local test runs leave in
  `dist/` into user projects. Fresh clones and release tarballs were never affected.

### Known gaps / open
- Bundle checksum pin for the downloaded tarball (Medium) is not implemented yet.
- Smoke defects D2-D4 remain open; see `tests/smoke/results-2026-10-v1.1.md`.
- `npx` and `uvx` work only once v1.1.0 is tagged and published.
- Codex hook-layer guard still needs the one-time `/hooks` trust; Codex may need prompting to find
  Context7; OpenCode shows a generic "Permission denied: shell" on guard denials.

## 1.0.0 — 2026-10-25

Multi-CLI rebuild of ActionBoard V5 Agent Formation (from the Claude-only v0.6.1).

### Added
- Neutral `src/` with CLI-agnostic agent frontmatter, generated per CLI by `scripts/build.py`.
- Targets: Claude Code, OpenCode, Codex CLI, Antigravity CLI.
- `scripts/install.py` with CLI detection, project/global scope, manifest-tracked uninstall.
- Python hook core (`src/hooks/core/`) replacing the bash hooks; runs on Windows, macOS, Linux.
- `actionboard-kb` skill (the former `kb/mission-knowledge-format.md`).
- OpenCode: a `/command` for every user-invocable skill (`/mission-brief`, `/mission-plan`, …),
  since OpenCode does not list skills in the `/` menu. `/mission-harness` runs in
  `sandbox-warden` as a subtask, as on Claude Code.
- `sandbox-warden` may load skills (needed to run `/mission-harness`).
- CI: guard, build/drift/lint, installer, and OpenCode plugin tests on 3 OSes × Python 3.9–3.12.
- Cost and context layer:
  - **Context7 MCP is mandatory** on every CLI (hosted server, no Node); the installer adds it
    and never touches a `context7` server the user already configured. Missions stop without it.
  - `mission-preflight` skill (Step 0 of every mission): checks Context7, asks before installing
    Graphify, builds the code graph offline, asks before enabling terse output.
  - `terse-output` skill: output-token rules derived from Caveman v4.0.1 (Apache-2.0, LICENSE and
    NOTICE bundled), limited to agent chatter.
  - Shared operating policy in every agent: graph-first recon, Context7 version checks, terse
    chatter only when enabled, full prose for mission documents/code/commits/security reviews,
    and a `Files created/changed:` list at the end of every report.
  - `install.py --with graphify,terse` / `--without …`, with an explanatory note before each prompt.
  - Registry actions `version-lookup`, `mission-preflight`, `output-compression`.

- **AI-ops maturity from every mission:**
  - `actionboard-devops-mission/scripts/maturity.py`: `record` appends a scored run to
    `.actionboard/registry.json`; `summary` renders the Maturity & Progress Summary using the
    formation gate's own rules (stage scores, Clean Run, tier, `3/5` clean runs, Guided →
    Actionlist → Autonomous, next milestone with the number of runs needed).
  - Every mission report (the `mission-report` skill and the DevOps report template) now has a
    mandatory `## Maturity & Progress Summary` section, plus one `MaturityProgress` node per
    scored assignment in the JSON-LD.
  - Black Agent scores and records every mission at the end, whether or not it is written to disk.
  - Registry action `maturity-scoring`. Operator level stays a user-provided certification.

### Fixed
- **OpenCode 2.x:** the guard never fired, because 2.x removed `tool.execute.before` and renamed
  the shell tool to `shell`. New 2.x plugin uses `ctx.permission.hook("evaluate")` (native ask)
  and `ctx.tool.hook("execute.after")`; the 1.x plugin moved to `actionboard/legacy/` and
  `install.py` installs it only when it detects OpenCode 1.x. Verified live on 2.1.4.
- **Antigravity on Windows:** hooks failed because agy re-escapes quotes before `cmd /c`; the
  installer now writes the Python and hook paths unquoted unless they contain spaces (same for
  Codex `commandWindows`). Verified live on agy 1.4.7.
- **Live smoke round 1** (all four CLIs pass the full mission; `tests/smoke/results-2026-10.md`):
  - Claude Code: agents now list the Context7 MCP tools (preflight could not see Context7) and
    `PowerShell` next to `Bash` (on Windows the shell tool can be PowerShell); the guard hook
    matches `Bash|PowerShell`.
  - Claude Code: `/start-mission` makes the main session play Black Agent. As a subagent it
    rightly refused a relayed "go", so scoring never ran.
  - Antigravity agents set `inheritMcp: true`.
  - Preflight writes `.graphifyignore` so the graph covers the user's code, not agent tooling.
  - Maturity rubric: Yellow Agent's own work is verified by Black Agent re-running Yellow's
    exact test command (it could never pass the Action stage before).
  - README: `opencode run "/start-mission …"` does not expand commands on OpenCode 2.x.
- **Live smoke round 2:** preflight always ensures `.graphifyignore` (and rebuilds the graph when
  it adds lines); Green Agent confirms the test command's interpreter starts before handing it over;
  `maturity.py summary` prints one row per assignment when a mission scores the same action twice.
- Docs for 1.0.0: README lists the tested CLI versions and the new known gaps;
  `docs/capability-matrix.md` resolves every unverified item with evidence; `docs/index.html`
  covers all four CLIs and the `src/` authoring flow.
- Green Agent's "10–50× cheaper" claim replaced with the measured `graphify benchmark` figure,
  and its `/graphify` suggestions with the offline `graphify update .` / preflight.

### Changed
- Guard splits operator chains quote-aware (`sh -c 'a && openshell …'` is now evaluated instead of
  failing closed) and asks on `$(…)`, backticks, `eval`, `xargs`, `source`, and subshells that
  reach `openshell`.
- Agent prose names no CLI tools; each non-Claude agent gets a Tool glossary.

### Security
- **Antigravity hook auto-approved shell commands.** Its no-objection answer was `allow`, which
  agy documents as "automatically allow the tool execution", so every `run_command` skipped the
  user's own approval setting. It now answers `ask` (defers to that setting) and sends guard asks
  as `force_ask`. Under `toolPermission: always-proceed`, which approves even `force_ask`, guard
  asks are denied, as on Codex. Verified live on agy 1.4.7.
- Closed 16 guard bypasses found in review (background `&`, global flags before the
  subcommand, first-ask-hides-later-deny, `$VAR` expansion, `-lc`/`cmd /c` wrappers, unknown
  wrappers, pipes into shells, Windows paths, quote-split names, glued credential names,
  nesting depth). Any `openshell` word the parser cannot attribute now asks.
- Hooks fail closed on crashes, undecodable input, and missing Python on every CLI.
- Codex/OpenCode only hand an ask to static rules when the literal command matches them.
- Installer refuses paths with shell metacharacters, writes configs atomically, and never
  writes outside the target directory.
