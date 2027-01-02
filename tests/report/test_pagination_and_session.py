"""Tests for 1.4.1: paged mission and folder listings, honest session renewal, and an accurate `status`."""

import base64
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

# Tests must never read or write the developer's real OS keychain.
os.environ["ACTIONBOARD_KEYCHAIN"] = "off"

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "packages", "actionboard-mcp", "src"))

from actionboard_mcp.actionboard_cli import api, auth, commands, pod_services  # noqa: E402
from actionboard_mcp.actionboard_cli.common import save_credentials  # noqa: E402

SETTINGS = {"endpoint": "https://edge.example/graphql", "api_key": None, "edge_proxy": "https://edge.example"}


def jwt(claims):
    """An unsigned JWT carrying `claims`; the CLI only decodes the payload."""
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return "%s.%s.sig" % (part({"alg": "none"}), part(claims))


class FakeGraphQL:
    """Stands in for api.graphql_request: records each call and answers from a handler."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, endpoint, api_key, query, variables=None, bearer_token=None, opener=None):
        self.calls.append({"query": query, "variables": variables or {}})
        return self.handler(query, variables or {})


class MissionPagingTests(unittest.TestCase):
    def pages(self, query, variables):
        token = variables["pagination"].get("nextToken")
        page = {None: (["m1", "m2"], "t2"), "t2": (["m3", "m4"], "t3"), "t3": (["m5"], None)}[token]
        return {"assistprofile_listMissionsByBoard": {
            "items": [{"missionId": m} for m in page[0]], "nextToken": page[1], "total": 5}}

    def test_follows_next_token_and_never_sends_a_null_token(self):
        fake = FakeGraphQL(self.pages)
        with patch.object(api, "graphql_request", fake):
            missions = api.fetch_missions_by_board(SETTINGS, "tok", "board-1", page_size=2)
        self.assertEqual([m["missionId"] for m in missions], ["m1", "m2", "m3", "m4", "m5"])
        self.assertEqual(len(fake.calls), 3)
        first = fake.calls[0]["variables"]
        self.assertEqual(first, {"boardId": "board-1", "pagination": {"limit": 2}})
        self.assertNotIn("nextToken", first["pagination"])
        self.assertEqual(fake.calls[1]["variables"]["pagination"], {"limit": 2, "nextToken": "t2"})
        self.assertIn("pagination: $pagination", fake.calls[0]["query"])
        self.assertNotIn("limit: $limit", fake.calls[0]["query"])

    def test_limit_stops_early_and_trims(self):
        fake = FakeGraphQL(self.pages)
        with patch.object(api, "graphql_request", fake):
            missions = api.fetch_missions_by_board(SETTINGS, "tok", "board-1", limit=3, page_size=2)
        self.assertEqual([m["missionId"] for m in missions], ["m1", "m2", "m3"])
        self.assertEqual(fake.calls[1]["variables"]["pagination"]["limit"], 1)

    def test_a_server_that_never_ends_is_capped(self):
        fake = FakeGraphQL(lambda q, v: {"assistprofile_listMissionsByBoard": {
            "items": [{"missionId": "x"}], "nextToken": "again"}})
        with patch.object(api, "graphql_request", fake):
            api.fetch_missions_by_board(SETTINGS, "tok", "board-1")
        self.assertEqual(len(fake.calls), api._PAGE_CAP)


def folder_pages(total, page_size=100):
    folders = [{"id": "f%d" % i, "boardId": "board-1", "folderName": "Folder %d" % i, "parentFolderId": None}
               for i in range(total)]

    def handler(query, variables):
        start = int(variables.get("after") or 0)
        chunk = folders[start:start + variables["first"]]
        nxt = str(start + len(chunk)) if start + len(chunk) < len(folders) else None
        return {"filemanager_foldersByBoardIdIndex": {"success": True, "message": "ok",
                                                      "data": {"items": chunk, "nextToken": nxt}}}
    return folders, handler


class FolderPagingTests(unittest.TestCase):
    def test_reads_every_page_and_sends_after_only_after_the_first(self):
        folders, handler = folder_pages(169)
        fake = FakeGraphQL(handler)
        with patch.object(api, "graphql_request", fake):
            got = api.fetch_board_folders(SETTINGS, "tok", "board-1")
        self.assertEqual(len(got), 169)
        self.assertEqual(len(fake.calls), 2)
        self.assertNotIn("after", fake.calls[0]["variables"])
        self.assertNotIn("$after", fake.calls[0]["query"])
        self.assertEqual(fake.calls[1]["variables"]["after"], "100")
        self.assertIn("after: $after", fake.calls[1]["query"])

    def test_list_folders_returns_all_pages(self):
        _, handler = folder_pages(169)
        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            self.assertEqual(len(pod_services.list_folders(SETTINGS, "tok", "board-1")), 169)

    def test_server_refusal_raises(self):
        fake = FakeGraphQL(lambda q, v: {"filemanager_foldersByBoardIdIndex": {"success": False, "message": "denied"}})
        with patch.object(api, "graphql_request", fake):
            with self.assertRaisesRegex(RuntimeError, "denied"):
                pod_services.list_folders(SETTINGS, "tok", "board-1")

    def test_submit_reuses_a_missions_folder_beyond_the_first_100(self):
        folders, page_handler = folder_pages(150)
        folders[140] = {"id": "missions-root", "boardId": "board-1", "folderName": "Missions", "parentFolderId": None}
        created = []

        def handler(query, variables):
            if "filemanager_createFolder" in query:
                created.append(variables["input"]["folderName"])
                return {"filemanager_createFolder": {"success": True, "data": {"id": "new-%d" % len(created)}}}
            return page_handler(query, variables)

        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            info = commands.ensure_board_folder_hierarchy(SETTINGS, "tok", "board-1", "mission-1", "Quarterly Review")
        self.assertEqual(info["missions_folder_id"], "missions-root")
        self.assertEqual(info["missions_folder_name"], "Missions")
        self.assertNotIn("Missions", created)  # the existing root on page 2 was found, not duplicated
        self.assertEqual(created, ["Quarterly Review"])

    def test_submit_reuses_a_singular_mission_folder_case_insensitively(self):
        folders, page_handler = folder_pages(150)
        folders[140] = {"id": "mission-root", "boardId": "board-1", "folderName": "mission", "parentFolderId": None}
        created = []

        def handler(query, variables):
            if "filemanager_createFolder" in query:
                created.append((variables["input"]["folderName"], variables["input"].get("parentFolderId")))
                return {"filemanager_createFolder": {"success": True, "data": {"id": "new-%d" % len(created)}}}
            return page_handler(query, variables)

        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            info = commands.ensure_board_folder_hierarchy(SETTINGS, "tok", "board-1", "mission-1", "Quarterly Review")
        self.assertEqual(info["missions_folder_id"], "mission-root")
        self.assertEqual(info["missions_folder_name"], "mission")
        self.assertEqual(created, [("Quarterly Review", "mission-root")])


class SessionRenewalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ab-session-test-")
        self.cred_file = os.path.join(self.tmp, "credentials.json")
        self.saved_env = {k: os.environ.pop(k, None) for k in
                          ("ACTIONBOARD_ACCESS_TOKEN", "ACTIONBOARD_EMAIL", "ACTIONBOARD_PASSWORD",
                           "ACTIONBOARD_POD_ID_TOKEN")}

    def tearDown(self):
        for key, value in self.saved_env.items():
            if value is not None:
                os.environ[key] = value

    def settings(self, social=False, expired=True):
        id_claims = {"cognito:username": "google_123" if social else "dev@example.com", "email": "dev@example.com"}
        if social:
            id_claims["identities"] = [{"providerName": "Google"}]
        creds = {
            "email": "dev@example.com",
            "user_id": "sub-1",
            "access_token": jwt({"exp": int(time.time()) + (-600 if expired else 1800)}),
            "id_token": jwt(id_claims),
            "refresh_token": "refresh-secret-value",
        }
        save_credentials(self.cred_file, creds)
        return dict(SETTINGS, creds=creds, cred_file=self.cred_file)

    def refused(self, query, variables):
        return {"auth_refreshToken": {"success": False, "message": "Invalid email or password.", "data": None}}

    def test_refusal_reason_is_returned_and_redacted(self):
        def handler(query, variables):
            raise RuntimeError("Bearer abc.def.ghi rejected")
        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            token, reason = auth.renew_main_token(self.settings())
        self.assertIsNone(token)
        self.assertIn("[redacted]", reason)
        self.assertNotIn("abc.def.ghi", reason)

    def test_terminal_escapes_in_the_refusal_are_stripped(self):
        def handler(query, variables):
            return {"auth_refreshToken": {"success": False, "message": "Denied\x1b[31m‮ now"}}
        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            _, reason = auth.renew_main_token(self.settings())
        self.assertNotIn("\x1b", reason)
        self.assertNotIn("‮", reason)
        self.assertTrue(reason.startswith("Denied"))

    def test_every_username_is_tried_and_the_message_kept_once(self):
        fake = FakeGraphQL(self.refused)
        with patch.object(api, "graphql_request", fake):
            token, reason = auth.renew_main_token(self.settings())
        self.assertIsNone(token)
        self.assertEqual(reason, "Invalid email or password.")
        self.assertEqual(len(fake.calls), 2)  # email and user id (the email doubles as the Cognito username)

    def test_non_interactive_failure_explains_why_and_mentions_social_sign_in(self):
        stderr = io.StringIO()
        with patch.object(api, "graphql_request", FakeGraphQL(self.refused)), patch("sys.stderr", stderr):
            with self.assertRaises(SystemExit):
                auth.ensure_main_token(self.settings(social=True), interactive=False)
        message = stderr.getvalue()
        self.assertIn("could not be renewed (ActionBoard said: Invalid email or password.)", message)
        self.assertIn("Google or LinkedIn", message)
        self.assertIn("actionboard-cli login", message)
        self.assertNotIn("refresh-secret-value", message)

    def test_email_sign_in_gets_no_social_note(self):
        stderr = io.StringIO()
        with patch.object(api, "graphql_request", FakeGraphQL(self.refused)), patch("sys.stderr", stderr):
            with self.assertRaises(SystemExit):
                auth.ensure_main_token(self.settings(social=False), interactive=False)
        self.assertNotIn("Google or LinkedIn", stderr.getvalue())

    def test_successful_renewal_is_saved(self):
        fresh = jwt({"exp": int(time.time()) + 3600})

        def handler(query, variables):
            return {"auth_refreshToken": {"success": True, "data": {"tokens": {"accessToken": fresh, "expiresIn": 3600}}}}
        settings = self.settings()
        with patch.object(api, "graphql_request", FakeGraphQL(handler)):
            self.assertEqual(auth.ensure_main_token(settings, interactive=False), fresh)
        self.assertEqual(settings["creds"]["access_token"], fresh)


class StatusTests(SessionRenewalTests):
    def status(self, handler, expired=True, social=True):
        self.settings(social=social, expired=expired)
        cfg = os.path.join(self.tmp, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"pod_id": "pod-1", "board_id": "board-1"}, fh)
        fake = FakeGraphQL(handler)
        out = io.StringIO()
        with patch.object(api, "graphql_request", fake), redirect_stdout(out):
            commands.main(["--credentials-file", self.cred_file, "--config", cfg, "status", "--json"])
        return json.loads(out.getvalue()), fake

    def test_a_refused_renewal_is_reported_as_logged_out(self):
        result, _ = self.status(self.refused)
        self.assertFalse(result["logged_in"])
        self.assertEqual(result["session"], "expired")
        self.assertEqual(result["renewal_error"], "Invalid email or password.")
        self.assertEqual(result["signed_in_with"], "google_or_linkedin")
        self.assertEqual(result["access_token_expires_in"], 0)
        self.assertTrue(result["has_refresh_token"])

    def test_a_valid_session_makes_no_network_call(self):
        result, fake = self.status(self.refused, expired=False, social=False)
        self.assertTrue(result["logged_in"])
        self.assertEqual(result["session"], "active")
        self.assertGreater(result["access_token_expires_in"], 1700)
        self.assertEqual(fake.calls, [])

    def test_a_pod_token_alone_is_not_a_session_through_the_edge_proxy(self):
        settings = self.settings(social=True, expired=True)
        settings["creds"]["pod_tokens"] = {"pod-1": {"id_token": jwt({"exp": int(time.time()) + 72000})}}
        save_credentials(self.cred_file, settings["creds"])
        cfg = os.path.join(self.tmp, "config.json")
        with open(cfg, "w") as fh:
            json.dump({"pod_id": "pod-1", "board_id": "board-1"}, fh)
        out = io.StringIO()
        with patch.object(api, "graphql_request", FakeGraphQL(self.refused)), redirect_stdout(out):
            commands.main(["--credentials-file", self.cred_file, "--config", cfg, "status", "--json"])
        result = json.loads(out.getvalue())
        self.assertEqual(result["connection"], "edge")
        self.assertFalse(result["logged_in"])
        self.assertEqual(result["session"], "expired")
        self.assertGreater(result["pod_token_expires_in"], 70000)

    def test_a_successful_renewal_is_reported_as_active(self):
        fresh = jwt({"exp": int(time.time()) + 3600})
        result, _ = self.status(lambda q, v: {"auth_refreshToken": {
            "success": True, "data": {"tokens": {"accessToken": fresh}}}})
        self.assertTrue(result["logged_in"])
        self.assertEqual(result["session"], "active")
        self.assertEqual(result["renewal_error"], "")


if __name__ == "__main__":
    unittest.main()
