"""Tests for US (us/usa, us-east-1) and BD (bd/asia, ap-southeast-1) region routing in actionboard-mcp."""
import json
from pathlib import Path

import pytest

from actionboard_mcp import cli
from actionboard_mcp.actionboard_cli import auth, common
from test_tools import call, data


@pytest.mark.parametrize("raw,expected", [
    ("bd", "bd"), ("asia", "bd"), ("Bangladesh", "bd"), ("ap-southeast-1", "bd"),
    ("us", "us"), ("usa", "us"), ("US-EAST-1", "us"), ("united states", "us"),
])
def test_normalize_region_aliases(raw, expected):
    assert common.normalize_region(raw) == expected


def test_normalize_region_rejects_unknown():
    with pytest.raises(ValueError, match="unknown region"):
        common.normalize_region("eu-west-1")


def test_suggest_region_from_timezone():
    assert common.suggest_region_from_timezone(6) == "bd"
    assert common.suggest_region_from_timezone(3) == "bd"
    assert common.suggest_region_from_timezone(0) == "us"
    assert common.suggest_region_from_timezone(-5) == "us"


def test_resolve_settings_defaults_to_bd_and_switches_to_us_via_env(monkeypatch, tmp_path):
    cfg_path = str(tmp_path / "config.json")
    cred_path = str(tmp_path / "creds.json")

    bd = auth.resolve_settings(cred_path=cred_path, config_path=cfg_path)
    assert bd["region"] == "bd"
    assert bd["edge_proxy"] == "https://actionboard-edge-proxy.ab-mobile.workers.dev"
    assert bd["endpoint"] == "https://actionboard-edge-proxy.ab-mobile.workers.dev/graphql"
    assert bd["s3_region"] == "ap-southeast-1"
    assert "ap-southeast-1.amazoncognito.com" in bd["cognito_domain"]
    assert bd["cognito_client_id"] == "2d5k0n1r0mu15hcjr64boair70"

    monkeypatch.setenv("ACTIONBOARD_REGION", "usa")
    us = auth.resolve_settings(cred_path=cred_path, config_path=cfg_path)
    assert us["region"] == "us"
    assert us["edge_proxy"] == "https://actionboard-edge-proxy-us.ab-mobile.workers.dev"
    assert us["endpoint"] == "https://actionboard-edge-proxy-us.ab-mobile.workers.dev/graphql"
    assert us["s3_region"] == "us-east-1"
    assert us["cognito_domain"] == "https://absaas-prod.auth.us-east-1.amazoncognito.com/"
    assert us["cognito_client_id"] == "6vruekd0u6ei8b97ifcdc12v1d"
    assert us["oauth_callback_url"] == "https://lu47jeupprihxuv2dznvbehewa0ynqib.lambda-url.us-east-1.on.aws/"
    assert us["cli_login_url"] == ""


def test_explicit_env_overrides_win_over_region_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("ACTIONBOARD_REGION", "us")
    monkeypatch.setenv("ACTIONBOARD_EDGE_PROXY_URL", "https://custom-edge.example.com")
    monkeypatch.setenv("ACTIONBOARD_LOGIN_URL", "https://custom-login.example.com")
    s = auth.resolve_settings(cred_path=str(tmp_path / "c.json"), config_path=str(tmp_path / "cfg.json"))
    assert s["region"] == "us"
    assert s["edge_proxy"] == "https://custom-edge.example.com"
    assert s["cli_login_url"] == "https://custom-login.example.com"


def test_ab_login_switching_region_persists_us_and_clears_stale_bd_board(logged_in):
    data(call("ab_select_board", pod_id="pod-alpha-1", board_id="board-eng-42"))
    assert data(call("ab_auth_status"))["region"] == "bd"

    # Switch to US region on login -> clears BD pod/board selection and persists region="us"
    res = data(call("ab_login", region="us"))
    assert res["logged_in"] is True
    assert res["region"] == "us"
    assert "active_board_id" not in res
    cfg = json.loads(Path(".actionboard/config.json").read_text())
    assert cfg["region"] == "us"
    assert "board_id" not in cfg


def test_ab_cli_login_region_flag(logged_in, capsys):
    assert cli.main(["login", "--region", "usa"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["logged_in"] is True and out["region"] == "us"


def test_switching_back_and_forth_between_bd_and_us_reuses_saved_sessions_and_boards(logged_in):
    from actionboard_mcp.actionboard_cli import keychain
    assert "region_sessions" in keychain.SECRET_KEYS

    # 1. Start in BD with a selected board
    data(call("ab_select_board", pod_id="pod-alpha-1", board_id="board-eng-42"))
    before_us = len(logged_in.login_providers)

    # 2. First time switching to US -> runs browser login once, saves BD session & BD board
    us_first = data(call("ab_login", region="us"))
    assert us_first["logged_in"] is True and us_first["region"] == "us"
    assert "active_board_id" not in us_first
    assert len(logged_in.login_providers) == before_us + 1

    # 3. Switch back to BD -> reuses saved BD session with ZERO browser login and restores BD board!
    bd_back = data(call("ab_login", region="bd"))
    assert bd_back["logged_in"] is True and bd_back["region"] == "bd"
    assert bd_back["active_board_id"] == "board-eng-42"
    assert len(logged_in.login_providers) == before_us + 1  # no new browser login!

    # 4. Switch back to US -> also reuses saved US session with ZERO browser login!
    us_back = data(call("ab_login", region="us"))
    assert us_back["logged_in"] is True and us_back["region"] == "us"
    assert len(logged_in.login_providers) == before_us + 1  # still no new browser login!

    # 5. Explicit provider forces a fresh browser sign-in
    data(call("ab_login", region="bd", provider="Google"))
    assert len(logged_in.login_providers) == before_us + 2
    assert logged_in.login_providers[-1] == "Google"
