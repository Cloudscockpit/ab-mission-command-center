"""Security tests for pc_runner: redaction, argv hygiene, tool allowlist, no shell, no approval path."""
import ast
import inspect
import json
import re
from pathlib import Path

import pytest

import pc_runner

AKIA = "AKIA" + "ABCDEFGHIJKLMNOP"
ASIA = "ASIA" + "ABCDEFGHIJKLMNOP"
SECRET40 = "wJalrXUtnFEMI" + "K7MDENGbPxRfiCYEXAMPLEKEY12"
ACCT = "123456789" + "012"
SKANT = "sk-ant-" + "oat01-abcdefghijklmnopqrstuvwxyz0123456789"
TOKEN = "IQoJb3JpZ2luX2Vj" + "EXAMPLETOKENVALUE0123456789"

CRED_RE = re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b|sk-ant-|(?<![A-Za-z0-9/+=])[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])")


@pytest.mark.parametrize("kid", [AKIA, ASIA])
def test_redacts_access_key_ids(kid):
    out = pc_runner.redact(f"key {kid} end")
    assert kid not in out


def test_redacts_secret_near_keyword():
    assert len(SECRET40) == 40
    out = pc_runner.redact(f"aws_secret_access_key = {SECRET40}")
    assert SECRET40 not in out


def test_redacts_12_digit_account_id():
    out = pc_runner.redact(f"arn:aws:iam::{ACCT}:user/x")
    assert ACCT not in out


def test_does_not_redact_other_digit_lengths():
    assert pc_runner.redact("id 12345678901 and 1234567890123") == "id 12345678901 and 1234567890123"


def test_redacts_session_token():
    assert TOKEN not in pc_runner.redact(f"AWS_SESSION_TOKEN={TOKEN}")


def test_redaction_applied_to_result_file_and_title(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    items = make_items([f"leak MODE:leak {ACCT}"])
    code = pc_runner.main(["--items", str(items), "--exec-prefix", prefix, "--results-dir", str(tmp_path / "r")])
    capsys.readouterr()
    text = next((tmp_path / "r").rglob("*.md")).read_text()
    assert AKIA not in text and "123456789012" not in text and ACCT not in text


def test_redacts_anthropic_tokens():
    assert SKANT not in pc_runner.redact(f"token {SKANT}")


def test_redacts_bare_40_char_secret():
    assert SECRET40 not in pc_runner.redact(f"value {SECRET40}")


def test_does_not_redact_a_lowercase_hex_sha():
    sha = "0123456789abcdef" * 2 + "01234567"
    assert pc_runner.redact(f"commit {sha}") == f"commit {sha}"


def test_builtin_tools_are_disallowed():
    # --allowedTools only pre-approves; read-only built-ins such as Read and Grep would still run.
    cmd = pc_runner.build_cmd("pc-exec", "prompt", 1.0, None)
    i = cmd.index("--disallowedTools")
    denied = []
    for c in cmd[i + 1:]:
        if c.startswith("--"):
            break
        denied.append(c)
    for tool in ("Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch", "Task", "Agent", "NotebookEdit"):
        assert tool in denied
    assert not set(denied) & set(pc_runner.TOOLS)


def test_tools_allowlist_exactly_two_partnercentral_tools():
    assert pc_runner.TOOLS == ["mcp__partnercentral__getSession", "mcp__partnercentral__sendMessage"]
    cmd = pc_runner.build_cmd("pc-exec", "prompt", 1.0, None)
    i = cmd.index("--allowedTools")
    after = []
    for c in cmd[i + 1:]:
        if c.startswith("--"):
            break
        after.append(c)
    assert after == pc_runner.TOOLS
    assert "--dangerously-skip-permissions" not in cmd and "--permission-mode" not in cmd


def test_argv_has_no_credential_looking_values():
    cmd = pc_runner.build_cmd("pc-exec", pc_runner.build_prompt({"title": "T", "uses_previous": False}, [], "2026-12-27"), 1.0, "m")
    for arg in cmd:
        assert not CRED_RE.search(arg), "credential-looking value in argv"
        assert not arg.startswith("AWS_")


def test_dry_run_output_has_no_credentials(capsys, make_items, tmp_path):
    items = make_items(["One", "Two"])
    pc_runner.main(["--items", str(items), "--exec-prefix", "pc-exec", "--dry-run", "--results-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert not CRED_RE.search(out)


def test_exec_is_argument_list_without_shell():
    src = inspect.getsource(pc_runner)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"run", "Popen", "call", "check_output", "check_call"}:
            for kw in node.keywords:
                assert not (kw.arg == "shell" and getattr(kw.value, "value", False) is True)
            assert not isinstance(node.args[0], ast.Constant), "command must not be a string literal"
    assert "os.system" not in src and "shell=True" not in src


def test_prompt_with_shell_metacharacters_stays_one_argument():
    title = "x; rm -rf / $(id) `id`"
    cmd = pc_runner.build_cmd("pc-exec", pc_runner.build_prompt({"title": title, "uses_previous": False}, [], "2026-12-27"), 1.0, None)
    assert sum(title in c for c in cmd) == 1


def test_no_code_path_sends_approval():
    src = inspect.getsource(pc_runner)
    # no resume/continue: the runner cannot answer a requires_approval prompt in a later turn
    assert "--resume" not in src and "--continue" not in src
    # the only claude invocation is build_cmd, and run_item is the only subprocess user
    assert src.count("subprocess.run(") + src.count("subprocess.Popen(") == 1
    cmd = pc_runner.build_cmd("pc-exec", "p", 1.0, None)
    assert not any("approve" in c.lower() for c in cmd if c != "p")


def test_run_issues_one_command_per_item(capsys, stub, make_items, tmp_path):
    prefix, log = stub
    items = make_items(["A", "B"])
    pc_runner.main(["--items", str(items), "--exec-prefix", prefix, "--results-dir", str(tmp_path / "r"), "--pace", "0"],
                   sleep=lambda s: None)
    capsys.readouterr()
    lines = [json.loads(l) for l in log.read_text().splitlines()]
    assert len(lines) == 2
    assert all("--resume" not in l and "--continue" not in l for l in lines)
