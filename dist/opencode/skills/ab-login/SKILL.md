---
name: ab-login
description: Log in to ActionBoard, switch regions (bd/us), and select a Pod and Board through the ActionBoard MCP tools. Use for "ab-login", region/pod/board switching, or "Not logged in" errors from submit or fetch.
---

# ActionBoard Login, Pod and Board Selection

No ActionBoard account yet? Use the ab-signup skill first, then come back here.

Signs the user in once, then saves the Pod and Board that `submit-mission` and `fetch-mission`
use. Everything goes through the `actionboard` MCP server's `ab_*` tools, which ActionBoard
configures on install. Tokens are cached and the server tries to renew them when they expire. ActionBoard currently
refuses to renew sessions that started with Google or LinkedIn sign-in, so those last about an
hour and the user signs in again after that.

If no `ab_*` tools are available, the `actionboard` MCP server is not running: tell the user it
needs [uv](https://docs.astral.sh/uv/) (`uvx`) and a restart of this agent session, then stop.

## Step 1: Check the current state

Call `ab_auth_status`.

- If the user asked to **switch region** (e.g. `/ab-login us`, `/ab-login bd`, "switch to US/BD"):
  call `ab_login` with `region: "us"` (or `"bd"`). If that region already has a valid saved session,
  it switches immediately without opening a browser and restores that region's Pod/Board; if a Board
  is already restored, confirm the active region/Pod/Board and stop, otherwise continue to Step 3.
- `logged_in` is `true` (and no region switch was requested): keep the current `region` — do NOT ask
  for the region again. Skip to Step 3. Before a long task, check `access_token_expires_in`
  (seconds); if it is under about 10 minutes, offer to sign in again now rather than mid-task.
- `logged_in` is `false`: continue with Step 2. If `renewal_error` is set, the stored session
  expired and ActionBoard refused to renew it; tell the user that in one line (quote
  `renewal_error`), then sign in again.

## Step 2: Choose region (first login only) and log in through the browser

If the user did not specify a region and has never logged in before, ask once which region their
ActionBoard account is in: `bd` (Bangladesh & Asia-Pacific, `actionboard.com.bd`) or `us` (United
States & Europe, `actionboard.ai`). Once logged in, the region is remembered globally so they will
not be asked again.

First tell the user: "A browser tab will open. Sign in to ActionBoard there (email and password,
Google, or LinkedIn)." Then call `ab_login` with `region: "bd"` or `"us"` (and `provider: "Google"`
or `"LinkedIn"` when the user says which one they use). It waits up to five minutes and returns
once they have signed in.

**Never ask for the password in this conversation.** `ab_login` takes none: the password stays in
the browser. If login fails or times out, show the error and offer to try again; do not guess.

Over SSH or on a headless machine no local browser can open: ask the user to connect with
`ssh -L 3000:localhost:3000 -L 3001:localhost:3001 <host>`, run `ab login` there, and open the printed link locally.

## Step 3: Choose the Pod

Call `ab_list_pods`. Show the pod names and ask which one to use. If there is exactly one pod,
use it and say so. Keep the chosen `podId`.

## Step 4: Choose the Board

Call `ab_list_boards` with that `pod_id`. Show the board names and ask which one to use. If there is
exactly one board, use it and say so.

## Step 5: Save the selection and the sync mode

Ask the user how missions should reach this board:

- `ask` (default): Black Agent asks once per mission.
- `auto`: every mission syncs its status, Agent progress, and final report without asking.
- `off`: never sync; the user submits by hand.

Call `ab_select_board` with `pod_id`, `board_id`, and `sync`. It writes the selection to
`.actionboard/config.json`. Confirm which account, region, Pod, Board and sync mode are now active.

## Security rules

- Never commit `.actionboard/credentials.json` or `~/.actionboard/credentials.json`.
- Tokens are kept in the OS keychain when one exists; `ab_auth_status` shows where (`token_store`).
  Run `ab logout` in a terminal to remove them.
- The tools never return tokens. Never print a token or a password.
