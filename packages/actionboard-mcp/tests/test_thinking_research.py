"""Tests for Thinking & Research Mode: delta-aware ab_fetch_mission and native MCP prompts."""
from pathlib import Path

import anyio

from actionboard_mcp import server
from test_tools import call, data


def _select():
    data(call("ab_select_board", pod_id="pod-alpha-1", board_id="board-eng-42"))


def test_fetch_mission_reports_initial_unchanged_and_modified_deltas(logged_in):
    _select()
    first = data(call("ab_fetch_mission"))
    changes1 = first["changes"]
    assert changes1["is_refetch"] is False
    assert len(changes1["added"]) == len(first["files_written"])
    assert changes1["modified"] == [] and changes1["unchanged"] == []

    # Second fetch with identical board content -> everything unchanged
    second = data(call("ab_fetch_mission"))
    changes2 = second["changes"]
    assert changes2["is_refetch"] is True
    assert changes2["added"] == [] and changes2["modified"] == []
    assert sorted(changes2["unchanged"]) == sorted(changes1["added"])

    # Simulate a local/board difference on mission-brief.md -> reported as modified with line counts
    brief_path = Path(second["mission_dir"]) / "mission-brief.md"
    brief_path.write_text(brief_path.read_text(encoding="utf-8") + "\nExtra old line 1\nExtra old line 2\n",
                          encoding="utf-8")
    third = data(call("ab_fetch_mission"))
    changes3 = third["changes"]
    assert changes3["is_refetch"] is True
    mod = {m["file"]: m for m in changes3["modified"]}
    assert "mission-brief.md" in mod
    assert mod["mission-brief.md"]["lines_removed"] >= 2
    assert "mission-brief.md" not in changes3["unchanged"]


def test_native_mcp_prompts_registered_and_include_ask_before_research_gate():
    async def _check():
        prompts = await server.mcp.list_prompts()
        names = {p.name for p in prompts}
        research = await server.mcp.get_prompt("research-mission", {"topic": "OAuth login"})
        plan = await server.mcp.get_prompt("plan-mission", {"title": "Ship OAuth"})
        return names, research, plan

    names, research, plan = anyio.run(_check)
    assert {"research-mission", "plan-mission"}.issubset(names)
    research_text = " ".join(getattr(m.content, "text", str(m.content)) for m in research.messages)
    assert "ASK BEFORE RESEARCHING" in research_text
    assert "ab_list_assigned" in research_text
    assert "OAuth login" in research_text
    assert "changes.added" in research_text

    plan_text = " ".join(getattr(m.content, "text", str(m.content)) for m in plan.messages)
    assert "Ship OAuth" in plan_text
    assert "go/no-go" in plan_text
