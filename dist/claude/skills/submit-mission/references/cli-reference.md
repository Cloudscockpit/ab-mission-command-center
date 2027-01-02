# Submit Mission — Control-Plane & Direct-Mode Reference

Reference details for the `submit-mission` skill. Load only when configuring direct AppSync/AWS
mode or troubleshooting authentication/storage paths. The `ab_*` MCP tools run this flow; the
`actionboard-cli` command below ships in the same `actionboard-mcp` package (run it with
`uvx --from <the actionboard server's --from source> actionboard-cli ...`).

## End-to-end control-plane & data-plane flow

1. **Authenticate (browser sign-in / `auth_refreshToken`):** Signs in through the ActionBoard hosted login page and stores tokens in the OS keychain (macOS Keychain, Windows Credential Manager, Linux Secret Service), falling back to `~/.actionboard/credentials.json` (`0600`) or `.actionboard/credentials.json`.
2. **Resolve Pod & SSO Exchange:** `pods_getMyPods` -> `pods_createExchangeCode` -> `pods_consumeExchangeCode` yields a Pod-scoped `idToken` carrying `custom:podId` and `custom:profileId`.
3. **Select Board:** `boards_getMyBoards` saves `pod_id` and `board_id` in `.actionboard/config.json`.
4. **Create or Match Mission:** Reuses an existing mission ID (`.actionboard/config.json`, `mission_id`, or title match) or creates a new mission (`assistprofile_createMission`).
5. **Submit Mission Plan:** Publishes combined Brief + Plan Markdown (`assistprofile_createMissionPlan` / `assistprofile_updateMissionPlan` / `assistprofile_submitMissionPlan`).
0. **Require an ActionAssist Profile:** `assistprofile_getMyProfile` (main access token). No profile, or no `profileId`, stops the submit before any Pod exchange, upload or mutation.
6. **Upload Deliverables:** Uploads files via edge proxy presigned URLs (or Pod route / AWS SigV4 when AWS keys are set) to the selected Pod's S3 bucket and region, then finds or creates the board's `Missions/` folder (reusing an existing root `Missions/` or `Mission/` folder if present) and registers files under `<Missions>/<mission-name>/` (plus `<phase-or-milestone>/` with `phase`, and nested folders such as `case-files/`) with `filemanager_createFolder` + `filemanager_createFile`. With `ACTIONBOARD_MISSIONS_FOLDER_HIERARCHY=0` it instead registers them in the mission's own board folder with `assistprofile_submitReports`.
7. **Hand over for review:** Updates mission status to `REVIEWING` when `mission-report.md` is present, unless the ActionList linked in `.actionboard/config.json` (`actionlist_id`) still has items that are not `Done` (`--allow-pending-actions` overrides).

## Direct mode configuration (optional)

By default every call routes through the ActionBoard edge proxy (no API key or AWS keys needed).
To switch an existing API-key setup onto the edge proxy, run
`actionboard-cli configure --edge-proxy-url https://actionboard-edge-proxy.ab-mobile.workers.dev` (`""` to revert).

For direct AppSync / S3 mode:

```sh
actionboard-cli configure --from-env-file mission-plan-api.md

actionboard-cli configure \
  --endpoint <APPSYNC_GRAPHQL_ENDPOINT> \
  --api-key <APPSYNC_API_KEY> \
  --s3-region ap-southeast-1 \
  --s3-bucket actionboard-kb-agent \
  --s3-prefix "PremiumBoardKB/Boards/Investor+Boards"
```

AWS keys are optional. Without them, files upload through presigned URLs from the edge proxy (or, in direct mode, through the Pod's own upload route). To upload straight to S3 instead, set `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`, select a shared credentials profile with `AWS_PROFILE` (or a file with `AWS_SHARED_CREDENTIALS_FILE`), or pass `--aws-access-key-id` and `--aws-secret-access-key` to `actionboard-cli configure`. A `~/.aws/credentials` `[default]` profile on its own is not used, so an unrelated AWS account never takes over the upload.

### Sign up (`signup`)

`actionboard-cli signup [--region bd|us] [--no-input] [--json]` helps someone with no account. It never takes a password, verification code, email or URL.

- `--region`: `bd` (Bangladesh, https://actionboard.com.bd/auth/signup) or `us` (United States, https://actionboard.ai/auth/signup). Case and spaces are ignored. Without it, a terminal prompts; with `--no-input` or no terminal it fails with exit 2.
- `bd`: opens the sign-up page, tells the user to create the account and verify the email in the browser, then run `login`. In a terminal (no `--no-input`) it waits for Enter, asks before replacing an existing session, runs the browser `login`, and notes if the account has no Pod yet.
- `us`: opens nothing, prints the sign-up link, says plugin sign-in is not available yet, and exits 2.
- `--json` for `bd`: `{"success": true, "region", "label", "signup_url", "opened", "next_step": "login"}`.
- `--json` for `us` (exit 2): `{"success": false, "status": "region_pending", "region", "label", "signup_url"}`.

### Session status (`status`)

`actionboard-cli status [--json]` reports whether the stored session works right now. When the access token has expired and a refresh token is stored, it tries one renewal (`auth_refreshToken`) before answering. With a valid access token it makes no network call.

- `logged_in`: `true` only when `session` is `active` or `pod-only`. A stored refresh token on its own no longer counts.
- `session`: `active` (the main access token is valid or was just renewed), `pod-only` (direct mode only: the cached Pod token is still valid, so Board commands work until it expires, but `pods` and `boards` do not), `expired` (a session is stored but could not be renewed), or `none`. Through the edge proxy every call also needs the main token, so a valid Pod token alone reports `expired`.
- `access_token_expires_in` and `pod_token_expires_in`: seconds left, `0` once expired, `null` when unknown.
- `renewal_error`: the server's own reason when renewal was refused, for example `Invalid email or password.`; empty otherwise.
- `signed_in_with`: `email` or `google_or_linkedin`. ActionBoard currently refuses to renew Google and LinkedIn sessions, so they last about an hour.

Any command that needs a session and cannot renew it exits 2 with `your ActionBoard session has expired and could not be renewed (ActionBoard said: …)`, instead of a bare "not logged in".

### Listings and paging

`missions`, `assigned`, `fetch` and `submit` read every mission on the Board, following `assistprofile_listMissionsByBoard(pagination: {limit, nextToken})` page by page (the first page sends no `nextToken`). `files folders` and the `submit` folder lookup read every folder page of `filemanager_foldersByBoardIdIndex` (`first` plus `after`). Each listing stops after 50 pages.

### Board data (`actionlist`, `action`, `goal`, `files`)

Each group takes a verb. All verbs accept `--board <id>` (default: `board_id` from `.actionboard/config.json`), `--pod`, `--no-input` and `--json`. Status values are validated (a bad value exits 2). ActionGraph is not yet supported: the live schema has no API for it.

- `actionlist list [--status S] [--limit N] [--next-token T]`, `show <id>`, `create --title TEXT [--status S] [--context TEXT] [--notes TEXT] [--tags a,b] [--important] [--urgent] [--due ISO] [--start ISO]`, `update <id> [same fields]`, `status <id> <STATUS>`, `delete <id> [--yes]`. Status: `New`, `Todo`, `Active`, `In_Progress`, `Done`, `AutoActionAiAgent`, `ActionAssistAgent`. There is no reliable total count; `show` pages the list.
- `action list --list <listId> [--status S ...]`, `get <id>`, `create --list <listId> --item TEXT [--status S] [--prompt TEXT] [--notes TEXT] [--tags a,b] [--important] [--urgent] [--due ISO] [--start ISO]`, `update <id> [same fields]`, `status <id> <STATUS>`, `delete <id> [--yes]`. Same status values as ActionLists.
- `goal list [--status S]`, `get <id>`, `create --title TEXT --priority P [--description TEXT] [--status S] [--due ISO] [--start ISO] [--user-id ID]`, `update <id> [fields]`, `status <id> <STATUS>`, `delete <id> [--yes]`. Status: `PENDING`, `IN_PROGRESS`, `COMPLETED`; priority: `LOW`, `MEDIUM`, `HIGH`. Lists show up to 100 goals and warn on stderr if more exist.
- `files folders`, `mkdir <name> [--parent <folderId>]`, `list --folder <id>`, `upload <path> --folder <id> [--note TEXT] [--tags a,b]`, `download <fileId> [--out DIR] [--overwrite]`, `delete <fileId> [--yes]`.
- Deletes print the target first. Interactive runs ask y/N; with `--no-input` and no `--yes` the command exits non-zero and changes nothing.
- Server text is stripped of control characters before it is printed. `create` and `upload` are not idempotent.

For CI login without a browser, set `ACTIONBOARD_EMAIL` and `ACTIONBOARD_PASSWORD`. Run `ab logout` to clear stored tokens.
