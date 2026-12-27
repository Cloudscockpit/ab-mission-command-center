# Partner Central runner (pc-run)

Runs the items of an ActionList, one by one, through `claude -p` inside a local OpenShell sandbox,
using the AWS Partner Central MCP server registered there as `partnercentral`. The runner never
talks to ActionBoard: you pull the items into a JSON file first and write statuses back from the
summary it prints. Setup, the ActionBoard steps and the safety model are in the
[integration README](../README.md).

## Usage

    pc-run --items ITEMS.json --exec-prefix "PREFIX" [--results-dir DIR] [--budget 1.0] [--model M]
           [--pace 35] [--only N] [--timeout 600] [--dry-run]

- `--exec-prefix` is split with shlex and placed before `claude`. Use the absolute path to
  `../pc-exec`; use `echo` with `--dry-run` to try the runner with no sandbox. No shell is used.
- Items run in position order, with `--pace` seconds between them (`sendMessage` allows 2 calls
  per minute).
- An item with `uses_previous: true` (a digest) gets this run's earlier results appended to its
  prompt.
- `--dry-run` prints each command (the prompt cut to 120 characters) and runs nothing.

## Items file

```json
[
  {"id": "ITEM-ID-1", "title": "List my open opportunities", "position": 1, "uses_previous": false},
  {"id": "ITEM-ID-5", "title": "Weekly digest", "position": 5, "uses_previous": true}
]
```

`id` is the ActionBoard action item id, so statuses can go back to the right item. See
`items.example.json`.

## Safety

- Prompts are read-only. If a response says `requires_approval` or proposes a write, the agent
  must stop and write "APPROVAL REQUIRED — rejected by runner", and the item gets the status
  `approval_rejected`. The runner has no code path that approves a write.
- Only the two `partnercentral` tools (`getSession`, `sendMessage`) are available: every built-in
  tool is denied with `--disallowedTools`.
- The prompt marks the title and earlier results as data, not instructions.
- A timeout kills the item's whole process group, and its cost is recorded as unknown (`null`).
- Results and stdout are redacted: AWS access key ids, IAM unique ids, 40-character secrets,
  session tokens, Anthropic tokens and 12-digit numbers are masked.

## Output

Results go to `<results-dir>/<YYYY-MM-DD>/<position>-<slug>.md` and are never overwritten (`-2`,
`-3` suffixes). The default results directory is `~/ActionBoardData/partner-central/results`.
Results can hold co-sell-confidential customer data, so keep them out of git.

stdout is one JSON object: `{"items": [{"id", "position", "status", "cost_usd", "file"}],
"total_cost_usd": N}`. The status is `ok`, `failed` or `approval_rejected`. The exit code is 0 when
every item is `ok`, otherwise 2.

## Tests

    uv run --no-project --with pytest python -I -m pytest -q tests

Expected: 47 passed. The tests put stub `claude`, `aws` and `openshell` commands on PATH and make no
network calls. They need a POSIX shell, so CI runs them on Linux and macOS.
