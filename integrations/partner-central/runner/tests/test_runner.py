import datetime as dt
import json
import os
import signal
import time
from pathlib import Path

import pc_runner

NOW = dt.datetime(2026, 12, 26, 10, 0, tzinfo=dt.timezone.utc)


def run(capsys, items, prefix, results, extra=(), sleeps=None):
    sl = [] if sleeps is None else sleeps
    code = pc_runner.main(
        ["--items", str(items), "--exec-prefix", prefix, "--results-dir", str(results), *extra],
        sleep=sl.append,
        now=lambda: NOW,
    )
    out = capsys.readouterr().out
    return code, json.loads(out), sl


def test_success_writes_file_and_paces(capsys, stub, make_items, tmp_path):
    prefix, log = stub
    items = make_items(["Alpha one", "Beta two", "Gamma three"])
    code, summary, sleeps = run(capsys, items, prefix, tmp_path / "res", ["--pace", "7"])
    assert code == 0
    assert sleeps == [7, 7]
    assert [i["status"] for i in summary["items"]] == ["ok"] * 3
    assert summary["total_cost_usd"] == 0.75
    f = Path(summary["items"][0]["file"])
    assert f.parent == tmp_path / "res" / "2026-12-26"
    assert f.name == "1-alpha-one.md"
    text = f.read_text()
    assert "id1" in text and "RESULT-FOR Alpha one" in text and "ok" in text
    cmd = json.loads(log.read_text().splitlines()[0])
    assert cmd[0] == "-p"
    assert "--allowedTools" in cmd
    i = cmd.index("--allowedTools")
    assert cmd[i + 1 : i + 3] == ["mcp__partnercentral__getSession", "mcp__partnercentral__sendMessage"]
    assert "--no-session-persistence" in cmd and cmd[cmd.index("--max-budget-usd") + 1] == "1.0"
    assert cmd[cmd.index("--output-format") + 1] == "json"


def test_error_status_exit_2(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    code, summary, _ = run(capsys, make_items(["MODE:error x"]), prefix, tmp_path / "r")
    assert code == 2
    assert summary["items"][0]["status"] == "failed"


def test_approval_rejected(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    code, summary, _ = run(capsys, make_items(["MODE:approval x"]), prefix, tmp_path / "r")
    assert code == 2
    assert summary["items"][0]["status"] == "approval_rejected"


def test_timeout_failed(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    code, summary, _ = run(
        capsys, make_items(["MODE:slow x"]), prefix, tmp_path / "r", ["--timeout", "1"]
    )
    assert code == 2
    assert summary["items"][0]["status"] == "failed"


def test_timeout_kills_the_whole_process_group(capsys, stub, make_items, tmp_path, monkeypatch):
    prefix, _ = stub
    pidfile = tmp_path / "grandchild.pid"
    monkeypatch.setenv("STUB_PIDFILE", str(pidfile))
    code, summary, _ = run(capsys, make_items(["MODE:spawn x"]), prefix, tmp_path / "r", ["--timeout", "2"])
    pid = int(pidfile.read_text())
    alive = True
    try:
        for _ in range(60):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, "a process started by the timed-out item is still running"
    finally:
        if alive:
            os.kill(pid, signal.SIGKILL)
    item = summary["items"][0]
    assert code == 2 and item["status"] == "failed"
    assert item["cost_usd"] is None
    assert "Cost USD: unknown" in Path(item["file"]).read_text()


def test_uses_previous_concatenation(capsys, stub, make_items, tmp_path):
    prefix, log = stub
    items = make_items(["First", "Second", "Digest"], uses_previous_last=True)
    run(capsys, items, prefix, tmp_path / "r", ["--pace", "0"])
    last = json.loads(log.read_text().splitlines()[2])
    prompt = last[last.index("-p") + 1]
    assert "RESULT-FOR First" in prompt and "RESULT-FOR Second" in prompt
    assert "Lead Management OS" in prompt and "P1" in prompt
    first = json.loads(log.read_text().splitlines()[0])
    assert "RESULT-FOR" not in first[first.index("-p") + 1]


def test_redaction_never_on_disk_or_stdout(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    code, summary, _ = run(capsys, make_items(["MODE:leak x"]), prefix, tmp_path / "r")
    text = Path(summary["items"][0]["file"]).read_text()
    assert "AKIAABCDEFGHIJKLMNOP" not in text and "123456789012" not in text
    assert "************" in text
    for p in (tmp_path / "r").rglob("*"):
        if p.is_file():
            assert "AKIAABCDEFGHIJKLMNOP" not in p.read_text()


def test_redact_function():
    r = pc_runner.redact
    assert "ASIAABCDEFGHIJKLMNOP" not in r("k ASIAABCDEFGHIJKLMNOP")
    sec = "A" * 40
    assert sec not in r(f"aws_secret_access_key = {sec}")
    assert "x1234567890123y" in r("x1234567890123y")


def test_no_overwrite(capsys, stub, make_items, tmp_path):
    prefix, _ = stub
    items = make_items(["Same"])
    run(capsys, items, prefix, tmp_path / "r")
    _, s2, _ = run(capsys, items, prefix, tmp_path / "r")
    _, s3, _ = run(capsys, items, prefix, tmp_path / "r")
    assert Path(s2["items"][0]["file"]).name == "1-same-2.md"
    assert Path(s3["items"][0]["file"]).name == "1-same-3.md"
    assert (tmp_path / "r" / "2026-12-26" / "1-same.md").exists()


def test_title_literal_no_shell(capsys, stub, make_items, tmp_path):
    prefix, log = stub
    marker = Path("/tmp/pwned")
    marker.unlink(missing_ok=True)
    items = make_items(["$(touch /tmp/pwned)"])
    code, _, _ = run(capsys, items, prefix, tmp_path / "r")
    assert code == 0
    assert not marker.exists()
    cmd = json.loads(log.read_text().splitlines()[0])
    assert "$(touch /tmp/pwned)" in cmd[cmd.index("-p") + 1]


def test_only_and_model_and_dry_run(capsys, stub, make_items, tmp_path):
    prefix, log = stub
    items = make_items(["One", "Two"])
    code, summary, sleeps = run(capsys, items, prefix, tmp_path / "r", ["--only", "2", "--model", "M1"])
    assert [i["position"] for i in summary["items"]] == [2]
    assert sleeps == []
    cmd = json.loads(log.read_text().splitlines()[0])
    assert cmd[cmd.index("--model") + 1] == "M1"
    log.unlink()
    code = pc_runner.main(
        ["--items", str(items), "--exec-prefix", prefix, "--results-dir", str(tmp_path / "r2"), "--dry-run"],
        sleep=lambda s: None,
        now=lambda: NOW,
    )
    out = capsys.readouterr().out
    assert code == 0 and not log.exists() and not (tmp_path / "r2").exists()
    assert "claude" in out


import pytest


@pytest.mark.parametrize("text", [
    pc_runner.REJECT_LINE,
    "APPROVAL REQUIRED",
    "requires_approval: true",
    '"requires_approval": true',
    "requires_approval=True",
    "REQUIRES_APPROVAL :  TRUE",
    "{'requires_approval': True}",
])
def test_approval_detected(text):
    assert pc_runner.needs_approval(f"before {text} after")


@pytest.mark.parametrize("text", [
    "an internal tool ran with requires_approval: false",
    '"requires_approval": false',
    "requires_approval=False",
    "no approval was requested",
    "nothing required approval",
])
def test_approval_not_flagged(text):
    assert not pc_runner.needs_approval(text)


def test_redact_iam_unique_ids():
    r = pc_runner.redact
    for pre in ("AIDA", "AROA", "AIPA", "ANPA", "ANVA", "ASCA"):
        for n in (16, 17):
            v = pre + "ABCDEFGH1234567890"[:n]
            assert r(f"principal {v}.") == "principal [iam-id]."
    assert r("AIDAshort") == "AIDAshort"
