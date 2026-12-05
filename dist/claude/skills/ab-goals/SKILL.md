---
name: ab-goals
description: Create, read, update, and delete Goals on an ActionBoard board. Use for "ab-goals", "add a goal", "list my goals", "set a goal to completed", or "change a goal's priority".
---

# ActionBoard Goals

All commands run `actionboard-cli` from the `actionboard-mcp` package (the same package as the
`actionboard` MCP server). It needs [uv](https://docs.astral.sh/uv/); below, `actionboard-cli` is short for
`uvx --from "git+https://github.com/Cloudscockpit/ab-mission-command-center@v1.4.2#subdirectory=packages/actionboard-mcp" actionboard-cli`. The Pod and Board come from the project
config (`.actionboard/config.json`); pass `--board <id>` to override. Add `--no-input --json` when
you run commands, because an agent session cannot prompt.

If a command says you are not signed in, or no Pod or Board is selected, follow the ab-login skill
first.

## Rules

- Before any `delete`, show the user the target (id and title) and get their explicit yes in the
  conversation. Only then re-run it with `--yes`. Without `--yes` and with `--no-input`, delete
  refuses and changes nothing.
- Create commands are not idempotent: running one twice makes two records.
- Never print tokens or Authorization values.

## Commands

```sh
actionboard-cli goal list --no-input --json [--status S]
actionboard-cli goal get <id> --no-input --json
actionboard-cli goal create --title "TEXT" --priority P --no-input --json [--description TEXT] [--status S] [--due ISO] [--start ISO] [--user-id ID]
actionboard-cli goal update <id> --no-input --json [--title] [--priority] [--description] [--status] [--due] [--start]
actionboard-cli goal status <id> <STATUS> --no-input --json
actionboard-cli goal delete <id> --no-input --json [--yes]
```

Status values: `PENDING`, `IN_PROGRESS`, `COMPLETED`. Priority values: `LOW`, `MEDIUM`, `HIGH`.

`goal list` shows up to 100 goals and warns on stderr if more exist, because server-side paging is
not available. `--status` filters on the client. A new goal belongs to the signed-in user unless
`--user-id` is given.
