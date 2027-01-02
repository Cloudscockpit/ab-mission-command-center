"""Profile hard block, assigned-only missions, the opt-in Missions/ folder tree, and the ActionList -> REVIEWING flow."""
import json
import time
from pathlib import Path

import pytest

from actionboard_mcp import cli
from conftest import call, data, ref

PLAN_ITEMS = ["Recon", "Implement", "Test", "Review", "Report"]


def select():
    return data(call("ab_select_board", pod_id="pod-alpha-1", board_id="board-eng-42"))


def mutations(transport):
    """Board-changing GraphQL calls (token refresh is not one)."""
    return [c["query"] for c in transport.graphql_calls
            if c["query"].lstrip().startswith("mutation") and "auth_refreshToken" not in c["query"]]


def board_writes(transport):
    """Mutations that change the Board: sign-in token refresh and the Pod token exchange (create + consume) are not."""
    return [q for q in mutations(transport) if "ExchangeCode(" not in q]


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


def test_list_missions_sends_only_the_optional_arguments_it_sets(logged_in):
    # The live API rejects a null search or sort, and receives a declared variable left unset as null.
    select()
    data(call("ab_list_assigned"))
    sent = queries_named(logged_in, "assistprofile_listMissionsByBoard")[-1]
    assert "filter: $filter" in sent["query"]
    assert "$search" not in sent["query"] and "$sort" not in sent["query"]
    assert set(sent["variables"]) == {"boardId", "pagination", "filter"}
    data(call("ab_list_assigned", search="Webhook", sort_field="STATUS"))
    sent = queries_named(logged_in, "assistprofile_listMissionsByBoard")[-1]
    assert "search: $search" in sent["query"] and "sort: $sort" in sent["query"]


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


# Accounts with no ActionAssist Profile still have missions assigned to the profile ID their Pod sign-in
# carries (custom:profileId). Reading them works, as it did in 1.4.1; submitting stays hard-blocked.

def test_list_assigned_uses_the_pod_profile_without_an_actionassist_profile(logged_in):
    select()
    logged_in.my_profile = None
    result = data(call("ab_list_assigned"))
    assert result["profile_id"] == "prof-agent-007"
    assert [m["missionId"] for m in result["missions"]] == ["mission-assigned-555"]
    sent = queries_named(logged_in, "assistprofile_listMissionsByBoard")[-1]["variables"]
    assert sent["filter"]["assignedAgentProfileId"] == "prof-agent-007"
    assert board_writes(logged_in) == []


def test_fetch_uses_the_pod_profile_without_an_actionassist_profile(logged_in):
    select()
    logged_in.my_profile = None
    logged_in.board_missions.reverse()
    assert data(call("ab_fetch_mission"))["mission_id"] == "mission-assigned-555"
    refused = call("ab_fetch_mission", mission_id="mission-other-1", board_id="board-eng-42")
    assert refused.is_error and "not assigned to you" in refused.content[0].text
    assert board_writes(logged_in) == []


def test_read_tools_refuse_plainly_when_no_profile_is_known(logged_in):
    # A Pod token without custom:profileId; the profile ID cached at sign-in must not stand in for it.
    logged_in.pod_id_token = ref.make_jwt({"sub": "user-pod-1", "custom:podId": "pod-alpha-1",
                                           "exp": int(time.time()) + 3600})
    select()
    logged_in.my_profile = None
    for tool in ("ab_list_assigned", "ab_fetch_mission"):
        result = call(tool)
        assert result.is_error, tool
        text = result.content[0].text
        assert "profile" in text and "submit" not in text and "uploaded" not in text, text
    assert board_writes(logged_in) == []


def test_submit_still_hard_blocks_when_only_the_pod_profile_is_known(logged_in, mission_dir):
    select()
    logged_in.my_profile = None
    result = call("ab_submit_mission", mission_dir=mission_dir)
    assert result.is_error and "ActionAssist Profile is required" in result.content[0].text
    assert logged_in.s3_puts == [] and board_writes(logged_in) == []


# --------------------------------------------------------------------------- 3c: Missions/ tree default & opt-out

def test_missions_folder_hierarchy_is_on_by_default(logged_in, mission_dir):
    select()
    result = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert len(result["uploaded_files"]) == 5
    names = [(f["folderName"], f.get("parentFolderId")) for f in logged_in.folders]
    assert names[0] == ("Missions", None)
    assert names[1] == ("CLI Mission Upload", logged_in.folders[0]["id"])
    assert queries_named(logged_in, "assistprofile_submitReports") == []


@pytest.mark.parametrize("root_name", ["Missions", "missions", "Mission", "mission"])
def test_missions_folder_hierarchy_reuses_existing_missions_or_mission_folder(logged_in, mission_dir, root_name):
    logged_in.folders.append({
        "id": "existing-root-1",
        "boardId": "board-eng-42",
        "folderName": root_name,
        "parentFolderId": None,
    })
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    created = [c["variables"]["input"] for c in queries_named(logged_in, "filemanager_createFolder")]
    assert len(created) == 1
    assert created[0]["folderName"] == "CLI Mission Upload"
    assert created[0]["parentFolderId"] == "existing-root-1"


def test_multiple_missions_share_single_missions_root_folder(logged_in, mission_dir):
    select()
    data(call("ab_submit_mission", mission_dir=mission_dir))
    second_dir = Path("docs/missions/2026-11-14-second-mission")
    second_dir.mkdir(parents=True)
    (second_dir / "mission-brief.md").write_text("# Mission Brief — Second Mission\n\nDetails.\n", encoding="utf-8")
    (second_dir / "mission-report.md").write_text("# Mission Report — Second Mission\n\nDone.\n", encoding="utf-8")
    data(call("ab_submit_mission", mission_dir=str(second_dir)))
    root_folders = [f for f in logged_in.folders if not f.get("parentFolderId")]
    assert len(root_folders) == 1
    assert root_folders[0]["folderName"] == "Missions"
    child_folders = [f for f in logged_in.folders if f.get("parentFolderId") == root_folders[0]["id"]]
    assert {f["folderName"] for f in child_folders} == {"CLI Mission Upload", "Second Mission"}


def test_missions_folder_hierarchy_can_be_disabled(logged_in, mission_dir, monkeypatch):
    monkeypatch.setenv("ACTIONBOARD_MISSIONS_FOLDER_HIERARCHY", "0")
    select()
    result = data(call("ab_submit_mission", mission_dir=mission_dir))
    assert len(result["uploaded_files"]) == 5
    assert logged_in.folders == []
    assert queries_named(logged_in, "filemanager_createFolder") == []
    reports = queries_named(logged_in, "assistprofile_submitReports")[0]["variables"]["input"]["reports"]
    assert {r["fileName"] for r in reports} == {"mission-report.md", "mission-report.html", "mission-report.jsonld",
                                                "mission-brief.md", "mission-plan.md"}
    assert all("subfolders" not in r and "relPath" not in r for r in reports)


def test_dry_run_makes_no_graphql_calls(transport, mission_dir):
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
