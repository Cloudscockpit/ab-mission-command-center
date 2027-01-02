"""`ab`: the ActionBoard CLI over the same core as the MCP server. Prints one JSON object on stdout."""
import argparse
import json
import sys

from . import core


def build_parser():
    p = argparse.ArgumentParser(prog="ab", description="ActionBoard missions from the terminal (JSON output).")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="login state and selected Pod/Board")
    s.add_argument("--assigned", action="store_true", help="also list assigned missions and invitations")
    s = sub.add_parser("login", help="sign in through the browser")
    s.add_argument("--provider", choices=core.PROVIDERS)
    s.add_argument("--region", choices=("bd", "us", "asia", "usa"),
                   help="ActionBoard region: bd (asia/ap-southeast-1) or us (usa/us-east-1)")
    s.add_argument("--timeout", type=int, default=300)
    sub.add_parser("logout", help="remove stored tokens")
    sub.add_parser("pods", help="list your Pods")
    s = sub.add_parser("boards", help="list Boards in a Pod")
    s.add_argument("--pod")
    s = sub.add_parser("select", help="save the active Pod and Board")
    s.add_argument("--pod", required=True)
    s.add_argument("--board", required=True)
    s.add_argument("--sync", choices=("ask", "auto", "off"))
    s.add_argument("--region", choices=("bd", "us", "asia", "usa"))
    s = sub.add_parser("assigned", help="missions and invitations assigned to you")
    s.add_argument("--pod")
    s.add_argument("--board")
    s.add_argument("--invitation-status", choices=core.INVITATION_STATUSES)
    _filters(s)
    s = sub.add_parser("fetch", help="download one of your assigned missions to docs/missions/")
    for flag in ("--mission-id", "--invitation-id", "--pod", "--board", "--plan-id", "--out-dir"):
        s.add_argument(flag)
    s.add_argument("--accept", action="store_true")
    s.add_argument("--start", action="store_true")
    _filters(s)
    s = sub.add_parser("submit", help="upload a local mission folder")
    for flag in ("--mission-dir", "--pod", "--board", "--mission-id", "--invitation-id"):
        s.add_argument(flag)
    s.add_argument("--status", choices=core.STATUSES)
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--keep-old", action="store_true")
    s.add_argument("--skip-s3", action="store_true")
    s.add_argument("--phase", "--milestone", dest="phase")
    s.add_argument("--allow-pending-actions", action="store_true",
                   help="mark REVIEWING even if the linked ActionList has items that are not Done")
    s = sub.add_parser("progress", help="post a status change or comment")
    s.add_argument("--mission-dir")
    s.add_argument("--mission-id")
    s.add_argument("--status", choices=core.STATUSES, default="IN_PROGRESS")
    s.add_argument("--comment", default="")
    s = sub.add_parser("mission-actionlist", help="create 1 ActionList with an ActionItem per --item, assigned to you")
    s.add_argument("--board")
    s.add_argument("--title", required=True)
    s.add_argument("--item", action="append", required=True, dest="items", help="repeat once per item (5 by default)")
    s.add_argument("--mission-id")
    s.add_argument("--type", dest="item_type", choices=core.ACTION_TYPES, default="SWE")
    s.add_argument("--tag", action="append", dest="tags")
    s = sub.add_parser("action-update", help="update one or more ActionItems (e.g. --status Done)")
    s.add_argument("--id", action="append", required=True, dest="action_item_ids",
                   help="ActionItem id (repeat for batch update)")
    s.add_argument("--list", dest="actionlist_id")
    s.add_argument("--title")
    s.add_argument("--status", choices=core.ACTION_STATUSES)
    s.add_argument("--type", dest="item_type", choices=core.ACTION_TYPES)
    s.add_argument("--board")
    s.add_argument("--tag", action="append", dest="tags")
    s = sub.add_parser("action-items", help="list an ActionList's items and whether all are Done")
    s.add_argument("--list", dest="actionlist_id")
    return p


def _filters(s):
    s.add_argument("--mission-status", action="append", dest="statuses", choices=core.MISSION_FILTER_STATUSES)
    s.add_argument("--search")
    s.add_argument("--start-from")
    s.add_argument("--start-to")
    s.add_argument("--sort-field", choices=core.SORT_FIELDS)
    s.add_argument("--sort-order", choices=("ASC", "DESC"))


def _filter_kw(a):
    return {k: getattr(a, k) for k in ("statuses", "search", "start_from", "start_to", "sort_field", "sort_order")}


def dispatch(a):
    return {
        "status": lambda: core.auth_status(include_assigned=a.assigned),
        "login": lambda: core.login(provider=a.provider, timeout=a.timeout, region=a.region),
        "logout": lambda: core.logout(),
        "pods": lambda: core.list_pods(),
        "boards": lambda: core.list_boards(a.pod),
        "select": lambda: core.select_board(a.pod, a.board, sync=a.sync, region=a.region),
        "assigned": lambda: core.list_assigned(a.pod, a.board, a.invitation_status, **_filter_kw(a)),
        "fetch": lambda: core.fetch_mission(a.mission_id, a.invitation_id, a.pod, a.board, a.plan_id, a.out_dir,
                                            a.accept, a.start, **_filter_kw(a)),
        "submit": lambda: core.submit_mission(a.mission_dir, a.pod, a.board, a.mission_id, a.invitation_id, a.status,
                                              a.dry_run, a.keep_old, a.skip_s3, a.phase, a.allow_pending_actions),
        "progress": lambda: core.post_progress(a.mission_dir, a.mission_id, a.status, a.comment),
        "mission-actionlist": lambda: core.create_mission_actionlist(a.board, a.title, a.items, a.mission_id,
                                                                     a.item_type, a.tags),
        "action-update": lambda: (
            core.update_action_item(
                updates=[{"action_item_id": i} for i in a.action_item_ids],
                actionlist_id=a.actionlist_id, title=a.title, status=a.status,
                item_type=a.item_type, board_id=a.board, tags=a.tags,
            ) if len(a.action_item_ids) > 1 else core.update_action_item(
                a.action_item_ids[0], a.actionlist_id, a.title, a.status,
                a.item_type, a.board, a.tags,
            )
        ),
        "action-items": lambda: core.get_action_items(a.actionlist_id),
    }[a.cmd]()


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        result = dispatch(args)
    except core.ActionBoardError as exc:
        sys.stderr.write("ab: %s\n" % exc)
        return 3 if isinstance(exc, core.AuthRequiredError) else 1
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
