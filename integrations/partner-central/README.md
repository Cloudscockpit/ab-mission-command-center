# AWS Partner Central from an ActionList

Run the items of an ActionBoard ActionList against the
[AWS Partner Central agents MCP server](https://docs.aws.amazon.com/partner-central/latest/developer-guide/mcp-getting-started.html),
one by one, from a local NVIDIA OpenShell sandbox.
Each item is a plain-English, read-only question, such as "List my open opportunities with stage,
close date and next step". Each answer is written to a local Markdown file, and the item's status
goes back to the Board.

This is an optional integration that ships alongside the plugin. Missions, agents and the
`actionboard` MCP server do not depend on it.

```
 ActionBoard Board                      Operator laptop (AWS partner alliance lead)
 ─────────────────                      ─────────────────────────────────────────────
 ActionList "AWS Partner        ──1──▶  agent: actionboard-cli action list  ──▶ items.json
 Central actions"                                     │
   item 1 … item N                                    ▼
                                         pc-run ──▶ pc-exec ──▶ OpenShell sandbox
                                                    (AWS creds,  │ claude -p, 2 tools only
                                                     one process)│ mcp-proxy-for-aws (SigV4)
                                                                 ▼
                                                    Partner Central agents MCP server
                                                    (us-east-1; writes → requires_approval)
                                                                 │
 item status / notes            ◀──3──  agent: actionboard-cli action status  ◀──2── results/<date>/*.md
                                                                                     + summary JSON
```

1. Someone on the solution team adds an ActionList to the Board, one question per item.
2. The alliance lead's agent pulls the list, runs it with `pc-run`, and keeps the answers on the
   laptop.
3. The agent writes each item's status back to the Board, and its notes too if the team wants them
   there.

The runner never calls ActionBoard and never approves a Partner Central write. Steps 1 and 3 go
through the plugin's `actionboard-cli`. The operator starts every run, so nothing syncs on its own.

## What's here

| Path | What it is |
|---|---|
| `runner/pc_runner.py`, `runner/pc-run` | The runner. It runs each item through `claude -p` with only the two Partner Central tools available (every built-in tool is denied), redacts key-like strings, writes one result file per item, and prints a JSON summary. |
| `runner/items.example.json` | The items file format. |
| `runner/tests/` | 47 tests, with a stub `claude`, `aws` and `openshell` and no network. |
| `pc-exec` | Host wrapper used as the runner's `--exec-prefix`. It checks that the AWS profile is the read-only role, then loads short-lived credentials from it into one sandboxed process. |
| `openshell/partner-central.yaml` | Sandbox policy: deny by default; HTTPS only to the Partner Central MCP endpoint, the Anthropic API and the package registries, each bound to named binaries. |
| `openshell/claude-code-oauth.yaml` | OpenShell provider profile that injects an Anthropic OAuth bearer token for `api.anthropic.com` only. |
| `iam/partner-central-mcp-readonly-policy.json`, `iam/trust-policy.json` | A read-only IAM policy (AWS catalog only, every write family denied) and a trust policy for the role that holds it. |

## Requirements

- An AWS Partner Central account with access to the AWS catalog. The `Sandbox` catalog needs an
  active AWS Partner benefit; without one, Partner Central refuses it.
- AWS CLI v2 on the host, and an AWS profile that can assume the read-only role (below).
- OpenShell with a running gateway, and the `base` image. That image ships Claude Code, uv and
  node; the policy's binary paths were checked against it.
- [uv](https://docs.astral.sh/uv/) on the host, for `pc-run`, and `jq` for the pull step below.
- An Anthropic credential for Claude Code inside the sandbox: an OAuth token from the `ant` CLI
  (used here), or an API key with OpenShell's built-in `claude-code` provider.
- The plugin's `actionboard-cli`, signed in to the Pod and Board that hold the ActionList
  (`/ab-login`).

## Set up once

**1. IAM: a read-only role.** Create a managed policy from
`iam/partner-central-mcp-readonly-policy.json` and a role named `PartnerCentralMcpReadOnly` that has
it attached. Use `iam/trust-policy.json` as the role's trust policy after replacing
`<PRINCIPAL_ARN>` with the IAM user or role that will assume it. Set the role's maximum session
duration to 3600 seconds.

The policy allows OAuth sign-in for MCP clients, `partnercentral:UseSession`, and the List, Search
and Get actions for opportunities, engagement invitations, engagements and solutions, all
restricted by the condition `partnercentral:Catalog = AWS`. It explicitly denies every Partner
Central write family (`Create*`, `Update*`, `Submit*`, `Assign*`, `Associate*`, `Start*`, `Accept*`,
`Reject*`, `Delete*` and more) and `aws-marketplace:StartChangeSet`. An explicit Deny wins over any
broader Allow on the same identity, so the role cannot write even if the agent asks it to.

Add a profile that assumes the role to `~/.aws/config`. `pc-exec` uses the profile
`partnercentral-readonly` unless `PC_AWS_PROFILE` names another one. Before every item it asks STS
who the profile is, and refuses to start unless the answer is the role `PartnerCentralMcpReadOnly`
(`PC_READONLY_ROLE` changes the name). It never prints the identity, because the ARN carries the
account number.

> To run with credentials that can write, such as a user's long-lived keys with full Partner
> Central permissions, set `PC_ALLOW_NON_READONLY=1`. Then only the runner's prompt rules and
> approval check stand between the agent and a write. Use the role.

**2. The sandbox.** From this folder:

```sh
openshell sandbox create --name pc-actionlist --from base --cpu 2 --memory 4Gi \
  --policy openshell/partner-central.yaml
```

To change the policy later, run `openshell policy set pc-actionlist --policy openshell/partner-central.yaml`.
Check the binary paths again after a base-image update, because a connection is allowed only when
the destination and the resolved executable match. `pc-exec` uses the sandbox `pc-actionlist`
unless `PC_SANDBOX` names another one.

**3. Anthropic sign-in inside the sandbox.** Import the provider profile, then create the provider
and attach it. The token stays in an environment variable, so it is never printed:

```sh
openshell provider profile import --file openshell/claude-code-oauth.yaml
ANTHROPIC_AUTH_TOKEN="$(ant auth print-credentials --access-token)" \
  openshell provider create --name pc-claude-code --type claude-code-oauth --credential ANTHROPIC_AUTH_TOKEN \
  && openshell sandbox provider attach pc-actionlist pc-claude-code
```

The OAuth token expires after about 8 hours. Refresh it in place, with no sandbox restart:

```sh
ANTHROPIC_AUTH_TOKEN="$(ant auth print-credentials --access-token)" \
  openshell provider update pc-claude-code --credential ANTHROPIC_AUTH_TOKEN
```

**4. Register the Partner Central MCP server inside the sandbox.** It runs through the SigV4 proxy,
which reads AWS credentials from the process environment that `pc-exec` sets up:

```sh
openshell sandbox exec -n pc-actionlist -- claude mcp add partnercentral --scope user -- \
  uv tool run --from mcp-proxy-for-aws==2.0.3 mcp-proxy-for-aws \
  https://partnercentral-agents-mcp.us-east-1.api.aws/mcp \
  --service partnercentral-agents-mcp --region us-east-1 --disable-telemetry
```

Do not add `--read-only`, because it hides `sendMessage`, the tool every question goes through.

**5. Smoke test.**

```sh
./pc-exec claude -p "Call the getSession tool of the partnercentral MCP server and report only whether it succeeded and which catalogs are visible." \
  --allowedTools mcp__partnercentral__getSession --output-format json --no-session-persistence --max-budget-usd 0.25
```

## Run an ActionList

**Pull the list into an items file.** From the project that is signed in to the Board:

```sh
RUN=~/ActionBoardData/partner-central/runs/$(date -u +%F) && mkdir -p "$RUN"
actionboard-cli action list --list <LIST_ID> --limit 100 --no-input --json \
  | jq '[.items | sort_by(.createdAt) | to_entries[]
         | {id: .value.id, title: .value.ActionItem, position: (.key + 1),
            uses_previous: (((.value.tags // []) | index("digest")) != null)}]' \
  > "$RUN/items.json"
```

An item tagged `digest` gets this run's earlier answers appended to its prompt, so it can summarize
them. Or ask your agent: "Pull ActionList `<LIST_ID>` into an items file for pc-run." Keep items
files outside git, because titles can name customers or opportunities.

**Run it.**

```sh
runner/pc-run --items "$RUN/items.json" --exec-prefix "$PWD/pc-exec" --dry-run   # print the commands, run nothing
runner/pc-run --items "$RUN/items.json" --exec-prefix "$PWD/pc-exec" | tee "$RUN/summary.json"
```

Options: `--results-dir` (default `~/ActionBoardData/partner-central/results`), `--budget` (Claude
spend cap per item in USD, default `1.0`), `--model`, `--pace` (seconds between items, default
`35`), `--only <position>`, and `--timeout` (seconds per item, default `600`). `sendMessage` allows
2 calls per minute; the default pace stays under that limit. The exit code is 0 when every item is
`ok` and 2 otherwise.

**Write the statuses back.** For each item in the summary:

```sh
actionboard-cli action status <ITEM_ID> Done --no-input --json
actionboard-cli action update <ITEM_ID> --notes "<summary text>" --no-input --json   # optional
```

`--notes` replaces the item's existing notes. Board content is visible to everyone on the Board,
so decide as a team what goes there. Leave `approval_rejected` and `failed` items open for a person
to look at.

## What a run records

| Record | Where | What it holds |
|---|---|---|
| One result file per item | `results/<YYYY-MM-DD>/<position>-<slug>.md`; never overwritten (`-2`, `-3` suffixes) | Header with item id, UTC time, model cost (`unknown` after a timeout), turns and status (`ok`, `failed` or `approval_rejected`), then the redacted answer |
| Run summary | The runner's stdout; save it with `tee` as above | Every item's id, position, status, cost and result file, plus the total cost |
| Board | The ActionList | Item status, and notes if you write them |
| OpenShell guard log | `.openshell-audit.log` in the project where the agent runs | Every `openshell` command the agent runs, with UTC time and agent session: sandbox creation, policy reads and changes, provider updates, direct `sandbox exec` checks. A `pc-run` call reaches the sandbox through `pc-exec`, so the summary and result files are the record of the run itself. |
| OpenShell gateway | `openshell logs` | The sandbox's network decisions, including refused connections |

First run, for scale: 5 items took about 7 minutes and $1.05 of model spend; 3 follow-up items took
about 4 minutes and $0.66.

## Safety

- **Read-only by construction.** Every prompt says the task is read-only. Partner Central answers
  a proposed write with `requires_approval`; the runner never answers it, because each item is one
  `claude -p` call with no `--resume` or `--continue`. An answer that mentions
  `requires_approval: true`, or the agent's `APPROVAL REQUIRED` line, marks the item
  `approval_rejected`. With the read-only role, IAM denies writes as well.
- **Two tools only.** `--allowedTools` pre-approves `getSession` and `sendMessage` of the
  `partnercentral` server, and `--disallowedTools` denies every built-in tool (Bash, Read, Grep,
  WebFetch and the rest), so the agent cannot read files or the environment. No
  permission-skipping flags are used.
- **Titles are data.** The prompt says the title and any earlier results were written by other
  people and must not be followed as instructions.
- **Read-only credentials, checked.** `pc-exec` refuses any identity other than the read-only role
  unless `PC_ALLOW_NON_READONLY=1` is set.
- **No shell.** Commands are argument lists; a title such as `$(touch /tmp/x)` stays literal text.
- **Credentials stay in one process.** `pc-exec` pipes `aws configure export-credentials` into
  `openshell sandbox exec`, where a small loop exports only the four `AWS_*` variables and then
  `exec`s the command. No value is printed, logged, written to disk or put on a command line.
- **Redaction.** AWS access key ids, IAM unique ids, 40-character secrets, session tokens,
  Anthropic tokens (`sk-ant-…`) and 12-digit numbers (account ids) are masked in result files and
  stdout. A lowercase 40-character hex hash such as a git SHA is left alone.
- **Timeouts end everything.** Each item runs in its own process group. On timeout the whole
  group is killed: `pc-exec`, the `openshell sandbox exec` client and anything they started. The
  item's cost is then recorded as unknown.
- **Results stay local.** Answers can contain co-sell-confidential customer data. The defaults
  write under `~/ActionBoardData`, and this repository's `.gitignore` ignores `results/` and
  `runs/` folders inside this integration.

## Limits

- The Partner Central MCP server is in us-east-1 only, and `sendMessage` allows 2 calls per minute.
- The runner reads a local items file; pulling the list and writing statuses back are separate
  `actionboard-cli` steps.
- Redaction is pattern-based. It catches the credential shapes above, not every possible
  secret.
- Approval detection reads the final answer, not each tool call. The read-only role is what stops
  a write if an agent is talked into approving one.
- The OAuth bearer token lasts about 8 hours. Refresh it before a long run.

## Tests

```sh
cd runner && uv run --no-project --with pytest python -I -m pytest -q tests
```

Expected: 47 passed. CI runs the same suite on Linux and macOS.
