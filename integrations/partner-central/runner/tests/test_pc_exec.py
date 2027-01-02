"""pc-exec runs only with the read-only role unless the operator opts out, and never prints the identity."""
import stat
import subprocess
from pathlib import Path

import pytest

PC_EXEC = Path(__file__).resolve().parents[2] / "pc-exec"
ACCT = "123456789" + "012"
READONLY = f"arn:aws:sts::{ACCT}:assumed-role/PartnerCentralMcpReadOnly/pc-session"
USER = f"arn:aws:iam::{ACCT}:user/partnercentral"

AWS_STUB = """#!/bin/sh
case "$1 $2" in
  "configure list-profiles") echo "${STUB_PROFILE:-partnercentral-readonly}" ;;
  "sts get-caller-identity") if [ -n "$STUB_ARN" ]; then echo "$STUB_ARN"; else exit 255; fi ;;
  "configure export-credentials") echo "AWS_REGION=us-east-1" ;;
esac
"""

OPENSHELL_STUB = """#!/bin/sh
cat >/dev/null
echo OPENSHELL-CALLED "$@"
"""


@pytest.fixture
def run_pc_exec(tmp_path):
    d = tmp_path / "bin"
    d.mkdir()
    for name, body in (("aws", AWS_STUB), ("openshell", OPENSHELL_STUB)):
        p = d / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def _run(arn, **env):
        e = {"PATH": f"{d}:/usr/bin:/bin", "STUB_ARN": arn}
        e.update(env)
        return subprocess.run(["bash", str(PC_EXEC), "claude", "-p", "x"], env=e,
                              capture_output=True, text=True, timeout=30)

    return _run


def test_readonly_role_reaches_the_sandbox(run_pc_exec):
    r = run_pc_exec(READONLY)
    assert r.returncode == 0, r.stderr
    assert "OPENSHELL-CALLED sandbox exec -n pc-actionlist" in r.stdout


@pytest.mark.parametrize("arn", [USER, ""])
def test_other_identities_are_refused_without_printing_them(run_pc_exec, arn):
    r = run_pc_exec(arn)
    assert r.returncode != 0
    assert "OPENSHELL-CALLED" not in r.stdout
    assert "PartnerCentralMcpReadOnly" in r.stderr and "PC_ALLOW_NON_READONLY" in r.stderr
    assert ACCT not in r.stdout + r.stderr


def test_opt_out_allows_a_write_capable_identity(run_pc_exec):
    r = run_pc_exec(USER, PC_ALLOW_NON_READONLY="1")
    assert r.returncode == 0, r.stderr
    assert "OPENSHELL-CALLED" in r.stdout


def test_role_and_sandbox_names_can_be_changed(run_pc_exec):
    r = run_pc_exec(f"arn:aws:sts::{ACCT}:assumed-role/MyReadRole/s", PC_READONLY_ROLE="MyReadRole", PC_SANDBOX="other-box")
    assert r.returncode == 0, r.stderr
    assert "OPENSHELL-CALLED sandbox exec -n other-box" in r.stdout
