"""Tests for ephemeral client-side MCP progress notifications (milestones, off-switch, redaction, error isolation)."""
import json
from pathlib import Path

import anyio
import pytest

from actionboard_mcp import core, server


class FakeContext:
    """Minimal async MCP Context stub capturing ctx.report_progress calls."""

    def __init__(self, fail_with=None):
        self.events = []
        self.fail_with = fail_with

    async def report_progress(self, progress, total=None, message=None):
        if self.fail_with is not None:
            raise self.fail_with
        self.events.append((progress, total, message))


def _select(notifications=None):
    return server.ab_select_board(pod_id="pod-alpha-1", board_id="board-eng-42", notifications=notifications)


def test_login_emits_start_and_signed_in_milestones(logged_in):
    ctx = FakeContext()
    res = anyio.run(lambda: server.ab_login(ctx=ctx))
    assert res["logged_in"] is True
    msgs = [m for _, _, m in ctx.events]
    assert any("Waiting for browser sign-in" in m for m in msgs)
    assert any("Signed in to ActionBoard" in m for m in msgs)


@pytest.mark.parametrize("start,expected_prefix", [(False, "Mission fetched:"), (True, "Mission started:")])
def test_fetch_mission_emits_milestones(logged_in, start, expected_prefix):
    _select()
    ctx = FakeContext()
    res = anyio.run(lambda: server.ab_fetch_mission(start=start, ctx=ctx))
    assert res["mission_id"] == "mission-assigned-555"
    msgs = [m for _, _, m in ctx.events]
    assert msgs[0] == "Fetching mission details..."
    assert any(m.startswith(expected_prefix) for m in msgs)


def test_actionlist_and_item_milestones(logged_in):
    _select()
    ctx_list = FakeContext()
    created = anyio.run(lambda: server.ab_create_mission_actionlist(
        board_id=None, title="Build Feature", items=["Step 1", "Step 2"], ctx=ctx_list
    ))
    list_msgs = [m for _, _, m in ctx_list.events]
    assert any("Creating ActionList: Build Feature" in m for m in list_msgs)
    assert any("Created ActionItem 1/2: Step 1" in m for m in list_msgs)
    assert any("Created ActionItem 2/2: Step 2" in m for m in list_msgs)
    assert any("ActionList started: 2/2 items ready" in m for m in list_msgs)

    item_id = created["items"][0]["id"]
    ctx_upd = FakeContext()
    anyio.run(lambda: server.ab_update_action_item(
        action_item_id=item_id, actionlist_id=created["actionlist_id"],
        title="Step 1", status="In_Progress", item_type="SWE", ctx=ctx_upd
    ))
    assert any("ActionItem updated: Step 1 (In_Progress)" in m for _, _, m in ctx_upd.events)

    ctx_done = FakeContext()
    anyio.run(lambda: server.ab_update_action_item(
        action_item_id=item_id, actionlist_id=created["actionlist_id"],
        title="Step 1", status="Done", item_type="SWE", ctx=ctx_done
    ))
    assert any("ActionItem completed: Step 1" in m for _, _, m in ctx_done.events)


def test_submit_mission_emits_plan_upload_and_reviewing_milestones(logged_in, mission_dir):
    _select()
    ctx = FakeContext()
    res = anyio.run(lambda: server.ab_submit_mission(mission_dir=mission_dir, ctx=ctx))
    assert res["status"] == "REVIEWING"
    msgs = [m for _, _, m in ctx.events]
    assert msgs[0] == "Preparing mission submission..."
    assert "Mission plan submitted" in msgs
    upload_msgs = [m for m in msgs if m.startswith("Uploading ")]
    assert len(upload_msgs) == 5
    assert msgs[-1] == "Mission submitted (REVIEWING)"


def test_submit_dry_run_emits_no_notifications(transport, mission_dir):
    ctx = FakeContext()
    res = anyio.run(lambda: server.ab_submit_mission(mission_dir=mission_dir, dry_run=True, ctx=ctx))
    assert res["dry_run"] is True
    assert ctx.events == []


@pytest.mark.parametrize("val", ["0", "false", "no", "off", "FALSE"])
def test_off_switch_via_env_disables_all_notifications(logged_in, mission_dir, monkeypatch, val):
    _select()
    monkeypatch.setenv("ACTIONBOARD_NOTIFICATIONS", val)
    ctx = FakeContext()
    anyio.run(lambda: server.ab_submit_mission(mission_dir=mission_dir, ctx=ctx))
    assert ctx.events == []


def test_off_switch_via_config_and_env_override(logged_in, mission_dir, monkeypatch):
    _select(notifications=False)
    cfg = json.loads(Path(".actionboard/config.json").read_text())
    assert cfg["notifications"] is False

    ctx_off = FakeContext()
    anyio.run(lambda: server.ab_fetch_mission(ctx=ctx_off))
    assert ctx_off.events == []

    # Explicit env=1 overrides config.json notifications=false
    monkeypatch.setenv("ACTIONBOARD_NOTIFICATIONS", "1")
    ctx_on = FakeContext()
    anyio.run(lambda: server.ab_fetch_mission(ctx=ctx_on))
    assert len(ctx_on.events) >= 2


def test_progress_messages_are_redacted_sanitized_and_capped():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.signaturepart"
    raw = f"\x1b[31mUploading\n{jwt}\tsecret-token-xyz\x07 " + ("A" * 200)
    clean = core.sanitize_progress_message(raw, secrets=["secret-token-xyz"])
    assert jwt not in clean
    assert "secret-token-xyz" not in clean
    assert "\x1b" not in clean and "\n" not in clean and "\x07" not in clean
    assert "[REDACTED]" in clean
    assert len(clean) <= 120 and clean.endswith("...")


def test_progress_throttling_coalesces_intermediate_updates():
    events = []
    now = [0.0]
    emit = core.make_progress_emitter(lambda c, t, m: events.append((c, t, m)),
                                      enabled=True, min_interval=0.5, clock=lambda: now[0])
    emit(0, 5, "start")         # terminal start -> always sent
    now[0] = 0.1
    emit(1, 5, "step 1")        # within 0.5s -> throttled
    now[0] = 0.6
    emit(2, 5, "step 2")        # past 0.5s -> sent
    now[0] = 0.7
    emit(5, 5, "done")          # terminal finish -> always sent
    assert [m for _, _, m in events] == ["start", "step 2", "done"]


def test_progress_sink_errors_never_fail_mission_operations(logged_in, mission_dir):
    _select()
    broken_ctx = FakeContext(fail_with=BrokenPipeError("client disconnected"))
    res = anyio.run(lambda: server.ab_submit_mission(mission_dir=mission_dir, ctx=broken_ctx))
    assert res["status"] == "REVIEWING"
    assert len(res["uploaded_files"]) == 5


def test_schema_does_not_expose_ctx_parameter():
    async def _names():
        tools = await server.mcp.list_tools()
        return {t.name: list((t.input_schema or {}).get("properties", {}).keys()) for t in tools}

    schemas = anyio.run(_names)
    assert len(schemas) == 10
    for name, props in schemas.items():
        assert "ctx" not in props, f"{name} leaked ctx into JSON schema"
