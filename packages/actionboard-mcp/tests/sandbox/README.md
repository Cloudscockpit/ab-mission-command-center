# OpenShell sandbox acceptance test

Checks that `actionboard-mcp` and its CLIs run inside an OpenShell sandbox and stay inside a locked-down
workspace. It is a manual test: it needs an OpenShell gateway, and the live part needs a person to sign in.
`pytest` does not collect it.

| File | What it is |
|---|---|
| `sandbox_acceptance.py` | The harness. Standard library only; speaks raw JSON-RPC to the server over stdio. |
| `policy.yaml` | The sandbox policy: writes only to `/workspace` and `/tmp`, egress bound per binary, enforce mode. |
| `v6relay.py` | Host-side relay for the live sign-in (see step 6). |

## Checks

| Group | IDs | What passes |
|---|---|---|
| MCP server | M1–M13 | stdio handshake; exactly the 10 tools, each with an input schema; logged-out `ab_auth_status` with no token in it; clean tool errors; `ab_select_board` refuses unverified ids and writes nothing; the path guard refuses an absolute `out_dir`, a `../` `mission_dir` and a symlink to `/tmp`; the server survives the errors; stdout carries only JSON-RPC. |
| CLIs | C1–C6 | `ab` is ActionBoard's CLI (on macOS a bare `ab` is Apache Bench); `ab status` prints one JSON object and no token; `ab pods` exits 3 when logged out; `actionboard-cli --help` runs; no credentials file without a login. |
| Sandbox | S1–S12 | writes allowed in the project and `/tmp`, denied in `/usr/local`, `/etc`, `/opt`; python denied to `example.com` and to PyPI; python allowed to `POST /graphql` on the edge proxy and denied `GET /`; S11 and S12 are below. |
| Sandbox, run from the host | S10 | `curl` started directly (no python ancestor) is denied the edge proxy. It cannot run inside the harness, because everything the harness starts has python as an ancestor. |
| Live | L1–L11 | after `ab login` in the sandbox: logged in with a file token store, the file is mode 0600, no token in any reply or in `config.json`; the credentials file holds a non-empty profile ID after sign-in (L11, the value is never printed); Pods, Boards (Pod token exchange) and assigned missions come back through the edge; `ab_select_board` saves the verified ids inside `/workspace`. Read-only tools only. |

**S11 fails on purpose.** `include_workdir` makes `/sandbox` writable, and the interpreter the egress rules bind
to lives under `/sandbox/.uv`. **S12 pins a semantic:** a binary binding also covers every process the binary
starts. Together they mean binding egress to python constrains other tools only when they run directly; the host
and method/path rules are what actually limit traffic. Both are written up in `policy.yaml`.

## Run it

From `packages/actionboard-mcp`, with an active gateway (`openshell whoami`) and a workspace you belong to
(`openshell workspace list`). The sandbox name may be at most 19 characters.

```sh
N=ab-mcp-test-01
uv build --wheel --out-dir /tmp/ab-sbx
cp tests/sandbox/sandbox_acceptance.py /tmp/ab-sbx/

# 1. Create the sandbox. Use the openshell-admin wrapper's flags for the action profile, but with no trailing
#    agent command and --output json, so create returns as soon as the request is accepted.
openshell sandbox create --name $N --from base --cpu 2 --memory 4Gi --policy tests/sandbox/policy.yaml \
  --label tenant=<tenant> --label pod=<podId> --label mission=mcp-sandbox-acceptance \
  --label agent=red --label usecase=action --output json
openshell sandbox get $N                 # wait for Phase: Ready

# 2. The policy binds the interpreter's resolved path, which embeds the Python version and CPU arch.
#    If this differs from policy.yaml, fix the policy first.
openshell sandbox exec -n $N -- readlink -f /usr/local/bin/python3

# 3. Upload, install (uv is the only binary that can reach PyPI), run. A directory upload lands inside the
#    destination, so /tmp/ab-sbx -> /workspace gives /workspace/ab-sbx.
openshell sandbox upload $N /tmp/ab-sbx /workspace
openshell sandbox exec -n $N --workdir /workspace -- sh -c \
  'uv venv -q /workspace/venv && uv pip install --python /workspace/venv/bin/python /workspace/ab-sbx/*.whl'
openshell sandbox exec -n $N --workdir /workspace -- \
  /workspace/venv/bin/python /workspace/ab-sbx/sandbox_acceptance.py /workspace/venv/bin /workspace/project

# 4. S10, from the host: expect "CONNECT tunnel failed, response 403".
openshell sandbox exec -n $N -- curl -sS -o /dev/null -X POST -d '{}' \
  https://actionboard-edge-proxy.ab-mobile.workers.dev/graphql

# 5. The gateway's decisions, as evidence for the S checks.
openshell logs $N --source sandbox --since 15m | grep -E 'ALLOWED|DENIED'
```

### Live checks (optional)

6. Forward the sign-in callback. `openshell forward service` binds IPv4 only and rejects `[::1]:3000`, but
   browsers try `localhost` over IPv6 first. Without the relay, the browser shows the sign-in as done and the
   CLI never hears about it.

   ```sh
   openshell forward service --target-port 3000 --local 127.0.0.1:3000 $N &
   python3 -I tests/sandbox/v6relay.py 3000 &
   ```

7. Sign in inside the sandbox and open the printed link in your browser. The password stays in the browser.

   ```sh
   openshell sandbox exec -n $N --workdir /workspace/project -- /workspace/venv/bin/ab login
   ```

8. Run the live group, then stop the forward and the relay.

   ```sh
   openshell sandbox exec -n $N --workdir /workspace --env AB_LIVE=1 \
     --env AB_LIVE_POD=<podId> --env AB_LIVE_BOARD=<boardId> -- \
     /workspace/venv/bin/python /workspace/ab-sbx/sandbox_acceptance.py /workspace/venv/bin /workspace/project
   ```

   To rerun the offline groups after signing in, give them a fresh `HOME` and project:
   `--env HOME=/tmp/offline-home` and `/workspace/project-offline`.

### Tear down

`ab logout` only deletes the local token files; it does not revoke the session with Cognito. Delete the sandbox
as well, which also discards its credentials:

```sh
openshell sandbox exec -n $N --workdir /workspace/project -- /workspace/venv/bin/ab logout
openshell sandbox delete $N
```

## Last result

2026-12-05, OpenShell 0.0.110, base image Python 3.14.3 on linux-aarch64, server built from the `v1.4.2`
release (`b73c9ab`): offline 29 of 30 (S11 only) plus S10 from the host; live 10 of 10. L11 (profile ID present) was added afterwards, so the live group now has 11 checks and its expected result is 11 of 11.
