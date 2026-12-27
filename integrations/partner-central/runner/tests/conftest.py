import json
import os
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STUB = '''#!{py}
import json, os, sys, time
args = sys.argv[1:]
log = os.environ.get("STUB_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps(args) + "\\n")
prompt = args[args.index("-p") + 1]
base = {{"is_error": False, "total_cost_usd": 0.25, "num_turns": 3, "permission_denials": []}}
if "MODE:slow" in prompt:
    time.sleep(30)
if "MODE:spawn" in prompt:
    import subprocess
    child = subprocess.Popen(["sleep", "60"])
    with open(os.environ["STUB_PIDFILE"], "w") as f:
        f.write(str(child.pid))
    time.sleep(30)
if "MODE:error" in prompt:
    base.update(is_error=True, result="boom")
elif "MODE:approval" in prompt:
    base.update(result="status requires_approval: true for update")
elif "MODE:leak" in prompt:
    base.update(result="key AKIAABCDEFGHIJKLMNOP account 123456789012 ok")
else:
    base.update(result="RESULT-FOR " + prompt.split("TITLE:")[1].split("\\n")[0].strip())
print(json.dumps(base))
'''


@pytest.fixture
def stub(tmp_path):
    d = tmp_path / "stubbin"
    d.mkdir()
    p = d / "claude"
    p.write_text(STUB.format(py=sys.executable))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "stub.log"
    prefix = f"env PATH={d}:{os.environ['PATH']} STUB_LOG={log}"
    return prefix, log


@pytest.fixture
def make_items(tmp_path):
    def _make(titles, uses_previous_last=False):
        items = [
            {"id": f"id{i}", "title": t, "position": i, "uses_previous": False}
            for i, t in enumerate(titles, 1)
        ]
        if uses_previous_last:
            items[-1]["uses_previous"] = True
        p = tmp_path / "items.json"
        p.write_text(json.dumps(items))
        return p

    return _make
