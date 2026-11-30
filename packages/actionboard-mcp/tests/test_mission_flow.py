"""Profile hard block, assigned-only missions, the opt-in Missions/ folder tree, and the ActionList -> REVIEWING flow."""
import json
from pathlib import Path

import pytest

from actionboard_mcp import cli
from conftest import call, data

PLAN_ITEMS = ["Recon", "Implement", "Test", "Review", "Report"]


def select():
    return data(call("ab_select_board", pod_id="pod-alpha-1", board_id="board-eng-42"))


def mutations(transport):
    """Board-changing GraphQL calls (token refresh is not one)."""
    return [c["query"] for c in transport.graphql_calls
            if c["query"].lstrip().startswith("mutation") and "auth_refreshToken" not in c["query"]]


def queries_named(transport, name):
    return [c for c in transport.graphql_calls if name in c["query"]]


# --------------------------------------------------------------------------- 3a: hard block

@pytest.mark.parametrize("profile", [None, {"id": "ap-1", "profileId": None}, {"id": "ap-1"}])
def test_submit_hard_blocks_without_actionassist_profile(logged_in, mission_dir, profile):
    select()
    logged_in.my_profile = profile
    before = len(logged_in.graphql_calls)
    result = call("ab_submit_mission", mission_dir=mission_dir)
    assert result.is_error
    assert "ActionAssist Profile is required" in result.content[0].text
    calls = logged_in.graphql_calls[before:]
    assert [c for c in calls if "assistprofile_getMyProfile" in c["query"]], "the profile is checked first"
    assert logged_in.s3_signs == [] and logged_in.s3_puts == []
    assert [c for c in calls if c["query"].lstrip().startswith("mutation")] == []


def test_ab_submit_cli_hard_blocks_too(logged_in, mission_dir, capsys):
    select()
    logged_in.my_profile = None
    assert cli.main(["submit", "--mission-dir", mission_dir]) == 1
    assert "ActionAssist Profile is required" in capsys.readouterr().err
    assert logged_in.s3_puts == [] and logged_in.s3_signs == []


def test_profile_query_uses_the_main_access_token(logged_in, mission_dir):
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    call_ = queries_named(logged_in, "assistprofile_getMyProfile")[0]
    assert call_["headers"]["authorization"] == "Bearer %s" % logged_in.main_access_token


# --------------------------------------------------------------------------- 3b: assigned only

def test_list_assigned_filters_by_my_profile_on_the_server_and_locally(logged_in):
    select()
    result = data(call("ab_list_assigned", statuses=["INITIATED", "IN_PROGRESS"], search="Webhook",
                       sort_field="STATUS", sort_order="ASC", start_from="2026-11-01T00:00:00Z"))
    assert result["profile_id"] == "prof-agent-007"
    assert [m["missionId"] for m in result["missions"]] == ["mission-assigned-555"]
    sent = queries_named(logged_in, "assistprofile_listMissionsByBoard")[-1]["variables"]
    assert sent["filter"] == {"assignedAgentProfileId": "prof-agent-007", "status": ["INITIATED", "IN_PROGRESS"],
                              "startDateRange": {"from": "2026-11-01T00:00:00Z"}}
    assert sent["search"] == "Webhook" and sent["sort"] == {"field": "STATUS", "order": "ASC"}


def test_list_assigned_drops_missions_the_server_failed_to_filter(logged_in, monkeypatch):
    select()
    original_call = type(logged_in).__call__

    def ignore_filter(self, req, timeout=30):
        if req.data and b"assistprofile_listMissionsByBoard" in req.data:
            payload = json.loads(req.data)
            payload["variables"].pop("filter", None)
            req.data = json.dumps(payload).encode()
        return original_call(self, req, timeout)

    monkeypatch.setattr(type(logged_in), "__call__", ignore_filter)
    result = data(call("ab_list_assigned"))
    assert [m["missionId"] for m in result["missions"]] == ["mission-assigned-555"]


def test_fetch_without_ids_picks_only_an_assigned_mission(logged_in):
    select()
    logged_in.board_missions.reverse()  # decoys first: they must still never be picked
    summary = data(call("ab_fetch_mission"))
    assert summary["mission_id"] == "mission-assigned-555"
    sent = queries_named(logged_in, "assistprofile_listMissionsByBoard")[-1]["variables"]
    assert sent["filter"]["assignedAgentProfileId"] == "prof-agent-007"


@pytest.mark.parametrize("mission_id", ["mission-other-1", "mission-unassigned-1"])
def test_fetch_refuses_a_mission_assigned_to_someone_else(logged_in, mission_id):
    select()
    result = call("ab_fetch_mission", mission_id=mission_id, board_id="board-eng-42")
    assert result.is_error and "not assigned to you" in result.content[0].text
    assert not Path("docs/missions").exists()


# --------------------------------------------------------------------------- 3c: Missions/ tree opt-in

def test_missions_folder_hierarchy_is_off_by_default(logged_in, mission_dir):
    select()
    result = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert len(result["uploaded_files"]) == 5
    assert logged_in.folders == []
    assert queries_named(logged_in, "filemanager_createFolder") == []
    reports = queries_named(logged_in, "assistprofile_submitReports")[0]["variables"]["input"]["reports"]
    assert {r["fileName"] for r in reports} == {"mission-report.md", "mission-report.html", "mission-report.jsonld",
                                                "mission-brief.md", "mission-plan.md"}
    assert all("subfolders" not in r and "relPath" not in r for r in reports)


def test_missions_folder_hierarchy_when_enabled(logged_in, mission_dir, monkeypatch):
    monkeypatch.setenv("ACTIONBOARD_MISSIONS_FOLDER_HIERARCHY", "1")
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    names = [(f["folderName"], f.get("parentFolderId")) for f in logged_in.folders]
    assert names[0] == ("Missions", None)
    assert queries_named(logged_in, "assistprofile_submitReports") == []


def test_dry_run_reports_no_missions_folder_by_default(transport, mission_dir):
    assert data(call("ab_submit_mission", mission_dir=mission_dir, dry_run=True))["dry_run"] is True
    assert transport.graphql_calls == []


# --------------------------------------------------------------------------- 3d: ActionList -> REVIEWING

def status_updates(transport):
    return [c["variables"]["input"]["status"] for c in queries_named(transport, "assistprofile_updateMissionStatus")]


def test_actionlist_five_items_done_then_reviewing(logged_in, mission_dir):
    select()
    created = data(call("ab_create_mission_actionlist", board_id=None, title="CLI Mission Upload plan",
                        items=PLAN_ITEMS, tags=["api"]))
    assert len(logged_in.actionlists) == 1 and len(created["items"]) == 5
    assert created["assigned_profile_id"] == "prof-agent-007"
    assigns = queries_named(logged_in, "actionlists_assignActionlistItem")
    assert [c["variables"]["input"] for c in assigns] == [
        {"actionListOrItemId": i["id"], "assignedProfileIds": ["prof-agent-007"], "type": "ACTION_ITEM"}
        for i in created["items"]]
    for item in logged_in.actions.values():
        assert item["ActionStatus"] == "Todo" and item["Type"] == "SWE" and item["boardId"] == "board-eng-42"
        assert item["tags"] == ["api"] and item["startDate"].endswith("Z")

    cfg = json.loads(Path(".actionboard/config.json").read_text())
    assert cfg["actionlist_id"] == created["actionlist_id"]
    assert cfg["action_item_ids"] == [i["id"] for i in created["items"]]

    # Not all Done: files go up, but the mission is not handed over for review.
    first = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert first["status"] is None
    assert [p["title"] for p in first["pending_action_items"]] == PLAN_ITEMS
    assert any("not marked REVIEWING" in w for w in first["warnings"])
    assert "REVIEWING" not in status_updates(logged_in)

    for item in created["items"]:
        updated = data(call("ab_update_action_item", action_item_id=item["id"], actionlist_id=created["actionlist_id"],
                            title=item["title"], status="Done", item_type="SWE", tags=["api"]))
        assert updated["status"] == "Done"

    from actionboard_mcp import core
    listing = core.get_action_items()
    assert listing == {"actionlist_id": created["actionlist_id"], "total": 5, "done_count": 5, "all_done": True,
                       "items": listing["items"]}

    second = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert second["status"] == "REVIEWING" and second["pending_action_items"] == []
    assert status_updates(logged_in)[-1] == "REVIEWING"


def test_allow_pending_actions_overrides_the_check(logged_in, mission_dir):
    select()
    data(call("ab_create_mission_actionlist", board_id="board-eng-42", title="Plan", items=PLAN_ITEMS))
    result = data(call("ab_submit_mission", mission_dir=mission_dir, allow_pending_actions=True))
    assert result["status"] == "REVIEWING" and len(result["pending_action_items"]) == 5


def test_actionlist_for_another_mission_does_not_gate_this_one(logged_in, mission_dir):
    select()
    data(call("ab_create_mission_actionlist", board_id="board-eng-42", title="Plan", items=PLAN_ITEMS,
              mission_id="some-other-mission"))
    assert data(call("ab_submit_mission", mission_dir=mission_dir))["status"] == "REVIEWING"


def test_actionlist_input_errors(logged_in):
    select()
    assert call("ab_create_mission_actionlist", board_id=None, title="Plan", items=[]).is_error
    assert call("ab_create_mission_actionlist", board_id=None, title="Plan", items=["x"], item_type="Chef").is_error
    assert call("ab_update_action_item", action_item_id="ai-1", actionlist_id="al-1", title="x", status="Finished",
                item_type="SWE").is_error
    from actionboard_mcp import core
    with pytest.raises(core.ActionBoardError):
        core.get_action_items()  # nothing linked yet


def test_update_refuses_an_item_from_another_actionlist(logged_in):
    select()
    created = data(call("ab_create_mission_actionlist", board_id=None, title="Plan", items=["One"]))
    result = call("ab_update_action_item", action_item_id=created["items"][0]["id"], actionlist_id="al-999",
                  title="One", status="Done", item_type="SWE")
    assert result.is_error and "not in ActionList" in result.content[0].text


def test_ab_cli_actionlist_commands(logged_in, capsys):
    select()
    assert cli.main(["mission-actionlist", "--title", "Plan"] + sum((["--item", i] for i in PLAN_ITEMS), [])) == 0
    created = json.loads(capsys.readouterr().out)
    for item in created["items"]:
        assert cli.main(["action-update", "--id", item["id"], "--list", created["actionlist_id"], "--title",
                         item["title"], "--status", "Done", "--type", "SWE"]) == 0
    capsys.readouterr()
    assert cli.main(["action-items"]) == 0
    assert json.loads(capsys.readouterr().out)["all_done"] is True


def test_list_missions_omits_unset_optional_args_from_query(logged_in, mission_dir):
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    list_reqs = [c for c in logged_in.graphql_calls if "assistprofile_listMissionsByBoard" in c["query"]]
    assert list_reqs
    for req in list_reqs:
        # When filter/search/sort are not passed in variables, they must not appear in the query signature either.
        for name in ("filter", "search", "sort"):
            if name not in req["variables"]:
                assert ("$%s" % name) not in req["query"]
                assert ("%s: $%s" % (name, name)) not in req["query"]


def test_submit_reports_includes_mission_file_type(logged_in, mission_dir):
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    submits = [c for c in logged_in.graphql_calls if "assistprofile_submitReports" in c["query"]]
    assert submits
    reports = submits[-1]["variables"]["input"]["reports"]
    by_name = {r["fileName"]: r.get("missionFileType") for r in reports}
    assert by_name["mission-brief.md"] == "BRIEF"
    assert by_name["mission-plan.md"] == "PLAN"
    assert by_name["mission-report.md"] == "REPORT"
    assert all(v in {"PLAN", "BRIEF", "AUDIT", "PROPOSAL", "REPORT", "OTHER"} for v in by_name.values())


def test_create_actionlist_initial_status_done_and_readonly_annotations(logged_in):
    import anyio
    from mcp.client import Client
    from actionboard_mcp import server

    select()
    created = data(call("ab_create_mission_actionlist", board_id="board-eng-42", title="Retro",
                        items=PLAN_ITEMS, initial_status="Done"))
    assert all(i["status"] == "Done" for i in created["items"])

    async def get_tools():
        async with Client(server.mcp) as client:
            return {t.name: t.annotations for t in (await client.list_tools()).tools}

    anns = anyio.run(get_tools)
    for name in ("ab_auth_status", "ab_list_pods", "ab_list_boards", "ab_list_assigned"):
        assert anns[name] is not None and anns[name].read_only_hint is True
    assert anns["ab_submit_mission"].read_only_hint is False
    assert anns["ab_submit_mission"].destructive_hint is False


def test_submit_falls_back_to_completed_when_reviewing_rejected(logged_in, mission_dir, monkeypatch):
    import urllib.request
    select()
    real_urlopen = logged_in

    def reject_reviewing(req, timeout=30):
        body = (req.data or b"").decode("utf-8", errors="ignore")
        if "assistprofile_updateMissionStatus" in body and '"REVIEWING"' in body:
            return ref.FakeHTTPResponse(
                json.dumps({"errors": [{"message": 'Invalid enum value: expected "COMPLETED", received "REVIEWING"'}]}).encode()
            )
        return real_urlopen(req, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", reject_reviewing)
    result = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert result["status"] == "COMPLETED"
    assert status_updates(logged_in)[-1] == "COMPLETED"


def test_actionlist_title_format_and_notes_fields(logged_in):
    select()
    long_desc = "A" * 300
    created = data(call(
        "ab_create_mission_actionlist",
        board_id="board-eng-42",
        title="Meet vendor on East Coast",
        items=["Confirm venue", "Review pricing"],
        mission_id="mission-uuid-999",
        item_type="Sales",
        notes="Q4 field outreach",
        item_notes=[long_desc, "Finalize tiered pricing deck before call."],
    ))
    assert created["title"] == "Sales/Meet vendor on East Coast"
    assert "mission-uuid-999" in created["notes"]

    al_calls = [c for c in logged_in.graphql_calls if "actionlists_createActionList" in c["query"]]
    assert al_calls[-1]["variables"]["input"]["action"] == "Sales/Meet vendor on East Coast"
    assert isinstance(al_calls[-1]["variables"]["input"]["notes"], str)
    assert "mission-uuid-999" in al_calls[-1]["variables"]["input"]["notes"]

    ai_calls = [c for c in logged_in.graphql_calls if "actionlists_createAction" in c["query"]
                and "actionlists_createActionList" not in c["query"]]
    first_notes = ai_calls[-2]["variables"]["input"]["Notes"]
    assert isinstance(first_notes, list) and len(first_notes) == 1 and len(first_notes[0]) <= 250

    data(call(
        "ab_update_action_item",
        action_item_id=created["items"][0]["id"],
        actionlist_id=created["actionlist_id"],
        title="Confirm venue",
        status="Done",
        item_type="Sales",
        notes=["Venue booked and contract signed with East Coast hotel."],
    ))
    upd_calls = [c for c in logged_in.graphql_calls if "actionlists_updateAction" in c["query"]]
    assert upd_calls[-1]["variables"]["input"]["Notes"] == ["Venue booked and contract signed with East Coast hotel."]
