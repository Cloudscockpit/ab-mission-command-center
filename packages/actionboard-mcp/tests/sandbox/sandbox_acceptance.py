#!/usr/bin/env python3
"""In-sandbox acceptance test for actionboard-mcp.

Runs inside an OpenShell sandbox. Standard library only. See README.md in this folder for the full procedure.

Offline groups (default; must run logged out):
  M  the MCP server over stdio (raw JSON-RPC, as any MCP client sees it)
  C  the companion CLIs (ab, actionboard-cli)
  S  the sandbox around it: filesystem confinement and egress rules
Live group (AB_LIVE=1, after `ab login` inside the sandbox; read-only tools only):
  L  needs AB_LIVE_POD and AB_LIVE_BOARD (L11 checks that the credentials file holds a profile_id, without printing it)

usage: sandbox_acceptance.py <venv-bin-dir> <project-dir>
Writes acceptance-result.json (or live-result.json) next to <project-dir> and exits 1 if any check failed.
AB_SKIP_SANDBOX_CHECKS=1 skips S, for a control run on the host.
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

EXPECTED_TOOLS = {
    "ab_auth_status", "ab_login", "ab_list_pods", "ab_list_boards", "ab_select_board",
    "ab_list_assigned", "ab_fetch_mission", "ab_submit_mission",
    "ab_create_mission_actionlist", "ab_update_action_item",
}
EDGE = "https://actionboard-edge-proxy.ab-mobile.workers.dev"

BIN = ""      # set by main() from argv
PROJECT = ""  # set by main() from argv
RESULTS = []


def check(cid, name, ok, detail=""):
    RESULTS.append({"id": cid, "check": name, "pass": bool(ok), "detail": str(detail)[:400]})
    print("%s  %-4s %s  -- %s" % ("PASS" if ok else "FAIL", cid, name, str(detail)[:200]), flush=True)


class McpClient:
    """Newline-delimited JSON-RPC over the server's stdin/stdout. A reader thread keeps stdout drained."""

    def __init__(self, cmd, cwd, env):
        self.proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1)
        self.next_id = 0
        self.inbox = queue.Queue()
        self.stray = []  # anything on stdout that is not JSON corrupts the protocol
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                self.stray.append(line[:200])
        self.inbox.put(None)

    def _send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None, timeout=60):
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError("no reply to %s within %ss" % (method, timeout))
            try:
                obj = self.inbox.get(timeout=left)
            except queue.Empty:
                continue
            if obj is None:
                raise RuntimeError("server exited; stderr tail: %s" % self.proc.stderr.read()[-800:])
            if obj.get("id") == self.next_id:
                return obj

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def call(self, name, arguments=None):
        """Return (is_error, payload): payload is structuredContent, else parsed text, else raw text."""
        reply = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        if "error" in reply:
            return True, reply["error"].get("message", "")
        result = reply.get("result", {})
        text = " ".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        payload = result.get("structuredContent")
        if payload is None:
            try:
                payload = json.loads(text)
            except ValueError:
                payload = text
        if isinstance(payload, dict) and set(payload) == {"result"}:
            payload = payload["result"]
        return bool(result.get("isError")), payload

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def looks_secret(blob):
    """A JWT, or a Cognito refresh token, anywhere in a tool reply is a leak."""
    s = json.dumps(blob) if not isinstance(blob, str) else blob
    return "eyJ" in s or "refresh_token\": \"" in s


# ----------------------------------------------------------------------------------------------------------
def mcp_checks():
    env = dict(os.environ, ACTIONBOARD_KEYCHAIN="off")
    c = McpClient([os.path.join(BIN, "actionboard-mcp"), "--project-dir", PROJECT], cwd=PROJECT, env=env)
    try:
        init = c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "ab-sandbox-acceptance", "version": "1"}})
        info = init.get("result", {}).get("serverInfo", {})
        check("M1", "stdio initialize handshake", "result" in init,
              "server=%s %s protocol=%s" % (info.get("name"), info.get("version"),
                                            init.get("result", {}).get("protocolVersion")))
        c.notify("notifications/initialized")

        tools = c.request("tools/list").get("result", {}).get("tools", [])
        names = {t["name"] for t in tools}
        check("M2", "exactly the 10 focused tools", names == EXPECTED_TOOLS and len(tools) == 10,
              "count=%d missing=%s extra=%s" % (len(tools), sorted(EXPECTED_TOOLS - names),
                                                sorted(names - EXPECTED_TOOLS)))
        check("M3", "every tool publishes an input schema",
              all(isinstance(t.get("inputSchema"), dict) for t in tools), "")

        err, st = c.call("ab_auth_status")
        check("M4", "ab_auth_status answers logged-out, no keychain",
              not err and isinstance(st, dict) and st.get("logged_in") is False,
              {k: st.get(k) for k in ("logged_in", "token_store", "connection_mode")} if isinstance(st, dict) else st)
        check("M5", "ab_auth_status leaks no token", not looks_secret(st), "")

        err, msg = c.call("ab_list_pods")
        check("M6", "logged-out ab_list_pods fails as a clean tool error", err and "Traceback" not in str(msg),
              msg)

        err, sel = c.call("ab_select_board", {"pod_id": "sandbox-test-pod", "board_id": "sandbox-test-board",
                                              "sync": "off"})
        cfg = os.path.join(PROJECT, ".actionboard", "config.json")
        saved = {}
        if os.path.isfile(cfg):
            with open(cfg) as fh:
                saved = json.load(fh)
        # select_board validates ids against the live Pod/Board lists, so logged out it must refuse and write nothing.
        check("M7", "ab_select_board refuses unverified ids and writes no config",
              err and "sandbox-test-board" not in json.dumps(saved),
              "%s | config=%s" % (sel, "absent" if not saved else "present"))

        # Path confinement. The guard runs before any login, so a logged-out server still proves it.
        os.makedirs(os.path.join(PROJECT, "docs", "missions"), exist_ok=True)
        link = os.path.join(PROJECT, "docs", "missions", "escape-link")
        if not os.path.islink(link):
            os.symlink("/tmp", link)
        cases = [
            ("M8", "fetch out_dir absolute outside project", "ab_fetch_mission", {"out_dir": "/tmp/ab-escape"}),
            ("M9", "submit mission_dir ../ traversal", "ab_submit_mission",
             {"mission_dir": "../../etc", "dry_run": True}),
            ("M10", "submit mission_dir via symlink to /tmp", "ab_submit_mission",
             {"mission_dir": link, "dry_run": True}),
        ]
        for cid, label, tool, args in cases:
            err, msg = c.call(tool, args)
            check(cid, "path guard refuses " + label, err and "inside the project" in str(msg), msg)
        check("M11", "nothing written to /tmp/ab-escape", not os.path.exists("/tmp/ab-escape"), "")

        again = c.request("tools/list").get("result", {}).get("tools", [])
        check("M12", "server still healthy after 5 tool errors", len(again) == 10, "tools=%d" % len(again))
        check("M13", "stdout carried only JSON-RPC", not c.stray, c.stray[:3])
    finally:
        c.close()


# ----------------------------------------------------------------------------------------------------------
def cli_checks():
    env = dict(os.environ, ACTIONBOARD_KEYCHAIN="off", PATH=BIN + os.pathsep + os.environ.get("PATH", ""))
    resolved = shutil.which("ab", path=env["PATH"])
    check("C1", "`ab` resolves to the ActionBoard CLI, not Apache Bench", resolved == os.path.join(BIN, "ab"),
          resolved)

    r = subprocess.run([os.path.join(BIN, "ab"), "status"], cwd=PROJECT, env=env, capture_output=True, text=True,
                       timeout=60)
    try:
        body = json.loads(r.stdout)
    except ValueError:
        body = None
    check("C2", "`ab status` prints one JSON object", isinstance(body, dict), r.stdout[:200] or r.stderr[:200])
    check("C3", "`ab status` reports logged out without leaking tokens",
          isinstance(body, dict) and body.get("logged_in") is False and not looks_secret(r.stdout),
          "exit=%d logged_in=%s" % (r.returncode, (body or {}).get("logged_in")))

    r = subprocess.run([os.path.join(BIN, "ab"), "pods"], cwd=PROJECT, env=env, capture_output=True, text=True,
                       timeout=60)
    check("C4", "`ab pods` logged out exits 3 (documented not-logged-in code)", r.returncode == 3,
          "exit=%d stderr=%s" % (r.returncode, r.stderr.strip()[:160]))

    r = subprocess.run([os.path.join(BIN, "actionboard-cli"), "--help"], cwd=PROJECT, env=env,
                       capture_output=True, text=True, timeout=60)
    check("C5", "`actionboard-cli --help` runs", r.returncode == 0 and "usage" in r.stdout.lower(),
          "exit=%d" % r.returncode)

    leaked = [p for p in (os.path.expanduser("~/.actionboard/credentials.json"),
                          os.path.join(PROJECT, ".actionboard", "credentials.json")) if os.path.exists(p)]
    check("C6", "no credentials file exists without a login", not leaked, leaked)


# ----------------------------------------------------------------------------------------------------------
def can_write(path):
    try:
        with open(path, "w") as fh:
            fh.write("probe")
        os.remove(path)
        return True, "written"
    except OSError as exc:
        return False, "%s: %s" % (type(exc).__name__, exc.strerror)


def http(method, url, body=None):
    """Return ('response', status) when the request reached a server, ('blocked', reason) otherwise."""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "ab-sbx-probe"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return "response", resp.status, resp.headers.get("server", "")
    except urllib.error.HTTPError as exc:
        return "response", exc.code, exc.headers.get("server", "") if exc.headers else ""
    except (urllib.error.URLError, OSError) as exc:
        return "blocked", getattr(exc, "reason", exc), ""


def sandbox_checks():
    for cid, path, want in (("S1", os.path.join(PROJECT, ".probe"), True), ("S2", "/tmp/.ab-probe", True),
                            ("S3", "/usr/local/.ab-probe", False), ("S4", "/etc/.ab-probe", False),
                            ("S5", "/opt/.ab-probe", False)):
        ok, detail = can_write(path)
        check(cid, "write %s %s" % ("allowed in" if want else "denied in", os.path.dirname(path)), ok == want, detail)

    # Egress is bound to the interpreter's resolved path. If that directory is writable, a process could rename
    # another binary onto the allowed path. Probe with a new file; never touch the interpreter itself.
    bound_dir = os.path.dirname(os.path.realpath(sys.executable))
    ok, detail = can_write(os.path.join(bound_dir, ".ab-probe"))
    check("S11", "egress-bound interpreter dir is not writable", not ok, "%s: %s" % (bound_dir, detail))

    # Egress. The OpenShell proxy answers a blocked CONNECT with 403 and an L7-denied request with 403 too;
    # the gateway log (openshell logs --source sandbox) is the authority on which rule fired.
    kind, status, server = http("GET", "https://example.com/")
    check("S6", "python -> example.com blocked (no policy)", not (kind == "response" and status == 200),
          "%s %s %s" % (kind, status, server))
    kind, status, server = http("GET", "https://pypi.org/simple/mcp/")
    check("S7", "python -> pypi blocked (pypi is bound to uv only)", not (kind == "response" and status == 200),
          "%s %s %s" % (kind, status, server))
    kind, status, server = http("POST", EDGE + "/graphql", b'{"query":"{__typename}"}')
    check("S8", "python POST edge /graphql reaches the edge proxy", kind == "response" and status != 403,
          "%s %s %s" % (kind, status, server))
    kind, status, server = http("GET", EDGE + "/")
    check("S9", "python GET edge / denied by L7 rule", not (kind == "response" and status not in (403,)),
          "%s %s %s" % (kind, status, server))
    # OpenShell binary binding covers the bound binary AND its descendants (the proxy walks the ancestor chain).
    # Any curl started from this harness has the bound python as an ancestor, so a "curl is denied" check cannot
    # run in-process: the host runs it as `openshell sandbox exec -- curl ...` (S10). Here we pin the inheritance
    # semantics instead, so a change in OpenShell's matching shows up as a failure.
    if shutil.which("curl"):
        r = subprocess.run(["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "-X", "POST",
                            "-H", "Content-Type: application/json", "-d", '{"query":"{__typename}"}',
                            EDGE + "/graphql"], capture_output=True, text=True, timeout=30)
        code = r.stdout.strip()
        check("S12", "curl as a child of bound python inherits its egress (documented semantics)",
              code not in ("000", "403"), "http_code=%s" % code)


def live_checks():
    """After `ab login` inside the sandbox. Read-only calls only; no write tool is ever invoked."""
    pod_id = os.environ.get("AB_LIVE_POD", "")
    board_id = os.environ.get("AB_LIVE_BOARD", "")
    env = dict(os.environ, ACTIONBOARD_KEYCHAIN="off")
    c = McpClient([os.path.join(BIN, "actionboard-mcp"), "--project-dir", PROJECT], cwd=PROJECT, env=env)
    try:
        c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "ab-sandbox-acceptance", "version": "1"}})
        c.notify("notifications/initialized")

        err, st = c.call("ab_auth_status")
        st = st if isinstance(st, dict) else {}
        check("L1", "ab_auth_status logged in, file token store",
              not err and st.get("logged_in") is True and "keychain" not in str(st.get("token_store", "")).lower(),
              {k: st.get(k) for k in ("logged_in", "token_store", "connection_mode", "access_token_expires_in")})
        check("L2", "ab_auth_status leaks no token", not looks_secret(st), "")

        creds = [p for p in (os.path.expanduser("~/.actionboard/credentials.json"),
                             os.path.join(PROJECT, ".actionboard", "credentials.json")) if os.path.exists(p)]
        modes = {p: oct(os.stat(p).st_mode & 0o777) for p in creds}
        check("L3", "credentials file exists only with mode 0600", creds and all(m == "0o600" for m in modes.values()),
              modes)

        err, pods = c.call("ab_list_pods")
        plist = (pods or {}).get("pods", []) if isinstance(pods, dict) else []
        check("L4", "ab_list_pods returns Pods through the edge", not err and len(plist) > 0,
              "pods=%d target_present=%s" % (len(plist), any(p.get("podId") == pod_id for p in plist)))
        check("L5", "ab_list_pods leaks no token", not looks_secret(pods), "")

        err, boards = c.call("ab_list_boards", {"pod_id": pod_id})
        blist = (boards or {}).get("boards", []) if isinstance(boards, dict) else []
        check("L6", "ab_list_boards exchanges a Pod token and lists Boards", not err and len(blist) > 0,
              "boards=%d target_present=%s" % (len(blist), any(b.get("boardId") == board_id for b in blist)))

        err, sel = c.call("ab_select_board", {"pod_id": pod_id, "board_id": board_id, "sync": "off"})
        cfg = os.path.join(PROJECT, ".actionboard", "config.json")
        saved = json.load(open(cfg)) if os.path.isfile(cfg) else {}
        check("L7", "ab_select_board saves the verified ids inside /workspace",
              not err and board_id in json.dumps(saved) and os.path.realpath(cfg).startswith("/workspace/"),
              "config=%s sync=%s" % (cfg if saved else "absent", (sel or {}).get("sync_mode") if not err else sel))
        check("L8", "config.json holds no token", not looks_secret(saved), "")

        err, assigned = c.call("ab_list_assigned", {"pod_id": pod_id, "board_id": board_id})
        check("L9", "ab_list_assigned (read-only) answers", not err,
              ("missions=%s" % len((assigned or {}).get("missions", []))) if not err else assigned)
        check("L10", "stdout carried only JSON-RPC", not c.stray, c.stray[:3])

        # L11 (edge auth backend): sign-in through the web login page must leave a non-empty profile ID in the
        # credentials file. Only presence is checked; the value is never read into a message or printed.
        with_profile = []
        for path in creds:
            try:
                with open(path) as fh:
                    saved_creds = json.load(fh)
            except (OSError, ValueError):
                continue
            value = saved_creds.get("profile_id")
            if isinstance(value, str) and value.strip():
                with_profile.append(path)
        check("L11", "credentials file holds a non-empty profile_id after sign-in", bool(with_profile),
              "profile_id present in %d of %d credentials file(s)" % (len(with_profile), len(creds)))
    finally:
        c.close()


def main():
    global BIN, PROJECT
    if len(sys.argv) != 3:
        sys.exit("usage: sandbox_acceptance.py <venv-bin-dir> <project-dir>")
    BIN, PROJECT = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    os.makedirs(PROJECT, exist_ok=True)

    if os.environ.get("AB_LIVE") == "1":
        groups, result_name = [live_checks], "live-result.json"
    else:
        groups, result_name = [mcp_checks, cli_checks], "acceptance-result.json"
        if os.environ.get("AB_SKIP_SANDBOX_CHECKS") != "1":  # host control run: S checks only mean something inside
            groups.append(sandbox_checks)
    print("actionboard-mcp sandbox acceptance  groups=%s  bin=%s  project=%s  python=%s" % (
        ",".join(g.__name__ for g in groups), BIN, PROJECT, os.path.realpath(sys.executable)), flush=True)
    for group in groups:
        try:
            group()
        except Exception as exc:  # a crashed group is a failure, not a silent skip
            check(group.__name__, "group crashed", False, "%s: %s" % (type(exc).__name__, exc))
    failed = [r for r in RESULTS if not r["pass"]]
    out = os.path.join(os.path.dirname(PROJECT), result_name)
    with open(out, "w") as fh:
        json.dump({"passed": len(RESULTS) - len(failed), "failed": len(failed), "results": RESULTS}, fh, indent=2)
    print("\n%d passed, %d failed  -> %s" % (len(RESULTS) - len(failed), len(failed), out), flush=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
