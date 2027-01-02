"""ActionBoard CLI: commands."""
import argparse
import datetime
import getpass
import hashlib
import json
import os
import re
import sys
import time

def prompt_choice(prompt_text, items, label_fn, allow_zero_label=None):
    from .common import fail
    from .common import info
    if allow_zero_label is not None:
        info("  [0] %s" % allow_zero_label)
    for idx, item in enumerate(items, 1):
        info("  [%d] %s" % (idx, label_fn(item)))
    while True:
        try:
            raw = input(prompt_text).strip()
        except EOFError:
            fail("interactive selection cancelled (EOF)")
        if allow_zero_label is not None and raw == "0":
            return None
        if raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(items):
                return items[choice - 1]
        info("Please enter a valid number.")


MISSIONS_FOLDER_HIERARCHY_ENV = "ACTIONBOARD_MISSIONS_FOLDER_HIERARCHY"
PROFILE_REQUIRED_MESSAGE = (
    "an ActionAssist Profile is required before you can submit mission reports, and this ActionBoard "
    "account has none. Create your ActionAssist Profile in the ActionBoard app, then submit again. "
    "Nothing was uploaded and nothing on the board was changed."
)


def missions_folder_hierarchy_enabled():
    """Place missions under Missions/ (or existing Mission/) by default; opt out with 0/false/no/off."""
    raw = os.environ.get(MISSIONS_FOLDER_HIERARCHY_ENV, "").strip().lower()
    if not raw:
        return True
    return raw not in ("0", "false", "no", "off")


def require_my_profile_id(settings, interactive=False, opener=None):
    """The signed-in user's ActionAssist profileId; fails (exit 2) when the account has no profile."""
    from .api import fetch_my_profile
    from .auth import ensure_main_token
    from .common import fail
    main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
    profile = fetch_my_profile(settings, main_token, opener=opener) or {}
    if not profile.get("profileId"):
        fail(PROFILE_REQUIRED_MESSAGE)
    return profile["profileId"]


def my_profile_id_for_reads(settings, pod_id_token, interactive=False, opener=None):
    """The profileId your missions are assigned to, for listing and fetching them.

    The ActionAssist profileId when the account has one; otherwise the custom:profileId the Pod sign-in token
    carries, which ActionBoard assigns missions to even when getMyProfile is null (1.4.1 read it from there).
    The profile ID cached at sign-in is never used. Writes keep the hard block in require_my_profile_id.
    """
    from .api import fetch_my_profile
    from .auth import decode_jwt_payload
    from .auth import ensure_main_token
    from .common import fail
    main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
    profile = fetch_my_profile(settings, main_token, opener=opener) or {}
    profile_id = profile.get("profileId") or decode_jwt_payload(pod_id_token).get("custom:profileId")
    if not profile_id:
        fail("could not tell which ActionBoard profile is yours: this account has no ActionAssist Profile and "
             "the Pod sign-in carries no profile ID, so your assigned missions cannot be listed. Sign in again, "
             "or create your ActionAssist Profile in the ActionBoard app. Nothing on the board was changed.")
    return profile_id


def fetch_assigned_missions(settings, pod_id_token, board_id, profile_id, statuses=None, search=None,
                            sort=None, start_date_range=None, opener=None):
    """Board missions assigned to profile_id only, filtered on the server by assignedAgentProfileId."""
    from .api import fetch_missions_by_board
    mission_filter = {"assignedAgentProfileId": profile_id}
    if statuses:
        mission_filter["status"] = list(statuses)
    if start_date_range:
        mission_filter["startDateRange"] = start_date_range
    missions = fetch_missions_by_board(settings, pod_id_token, board_id, opener=opener,
                                       mission_filter=mission_filter, search=search, sort=sort)
    # Belt and braces: never hand back another user's or an unassigned mission, even if the server ignored the filter.
    return [m for m in missions if m.get("assignedAgentProfileId") == profile_id]


def _mission_query_args(args):
    """statuses/search/sort/start range from CLI or core args (all optional)."""
    start_range = {k: v for k, v in (("from", getattr(args, "start_from", None)),
                                     ("to", getattr(args, "start_to", None))) if v}
    sort = None
    if getattr(args, "sort_field", None):
        sort = {"field": args.sort_field, "order": getattr(args, "sort_order", None) or "ASC"}
    return {"statuses": getattr(args, "mission_status", None) or None, "search": getattr(args, "search", None) or None,
            "sort": sort, "start_date_range": start_range or None}


def pending_action_items(settings, pod_id_token, cfg, mission_id, opener=None):
    """Items of the ActionList linked in config (for this mission, or for none in particular) that are not Done."""
    from .pod_services import list_actions
    actionlist_id = cfg.get("actionlist_id")
    if not actionlist_id or cfg.get("actionlist_mission_id") not in (None, "", mission_id):
        return []
    items, token = [], None
    for _ in range(20):
        page = list_actions(settings, pod_id_token, actionlist_id, limit=100, next_token=token, opener=opener)
        items.extend(page["items"])
        token = page["nextToken"]
        if not token:
            break
    return [{"id": i.get("id"), "title": i.get("ActionItem") or "", "status": i.get("ActionStatus") or ""}
            for i in items if i and i.get("ActionStatus") != "Done"]


def select_pod_and_board(settings, main_token=None, pod_arg=None, board_arg=None, interactive=True, opener=None):
    from .auth import ensure_main_token
    from .auth import ensure_pod_id_token
    from .common import fail
    from .api import fetch_my_boards
    from .auth import fetch_my_pods
    from .auth import get_cached_pod_id_token
    from .common import info
    from .common import save_config_json
    cfg = settings["cfg"]
    if settings.get("edge_proxy") and not main_token:
        # Every edge request needs the main-pool token, so log in (or refresh) up front.
        main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
    target_pod_id = pod_arg or cfg.get("pod_id")
    cached_pod_token = get_cached_pod_id_token(settings, target_pod_id)

    if cached_pod_token and target_pod_id:
        selected_pod = {
            "podId": target_pod_id,
            "podName": cfg.get("pod_name") if cfg.get("pod_id") == target_pod_id else "",
            "hostname": cfg.get("pod_hostname") if cfg.get("pod_id") == target_pod_id else "",
            "bucketName": cfg.get("pod_bucket") if cfg.get("pod_id") == target_pod_id else "",
            "region": cfg.get("pod_region") if cfg.get("pod_id") == target_pod_id else "",
        }
        pod_id = target_pod_id
        pod_hostname = selected_pod.get("hostname")
        pod_id_token = cached_pod_token
    else:
        if not main_token:
            main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
        pods = fetch_my_pods(settings, main_token, opener=opener)
        if not pods:
            fail("your ActionBoard account has no pods.")

        selected_pod = None
        if target_pod_id:
            for p in pods:
                if p.get("podId") == target_pod_id or p.get("slug") == target_pod_id or p.get("podName") == target_pod_id:
                    selected_pod = p
                    break
            if not selected_pod and pod_arg:
                fail("pod %r not found in your pods list" % pod_arg)

        if not selected_pod:
            if len(pods) == 1 and not interactive:
                selected_pod = pods[0]
            elif interactive and sys.stdin.isatty():
                info("\nSelect an ActionBoard Pod:")
                selected_pod = prompt_choice(
                    "Pod number: ",
                    pods,
                    lambda p: "%s (%s) — role: %s" % (
                        p.get("podName") or p.get("slug") or p.get("podId"),
                        p.get("podId"),
                        p.get("memberRole") or "member",
                    ),
                )
            else:
                fail("no pod selected. Pass --pod <podId> or run `actionboard-cli select` interactively.")

        pod_id = selected_pod["podId"]
        pod_hostname = selected_pod.get("hostname")
        pod_id_token = ensure_pod_id_token(settings, main_token, pod_id, pod_hostname=pod_hostname, opener=opener)

    boards = fetch_my_boards(settings, pod_id_token, pod_id=pod_id, opener=opener)
    if not boards:
        fail("no boards found in pod %s (%s)." % (selected_pod.get("podName") or pod_id, pod_id))

    selected_board = None
    target_board_id = board_arg or (cfg.get("board_id") if cfg.get("pod_id") == pod_id else None)
    if target_board_id:
        for b in boards:
            if b.get("boardId") == target_board_id or b.get("name") == target_board_id:
                selected_board = b
                break
        if not selected_board and board_arg:
            fail("board %r not found in pod %s" % (board_arg, pod_id))

    if not selected_board:
        if len(boards) == 1 and not interactive:
            selected_board = boards[0]
        elif interactive and sys.stdin.isatty():
            info("\nSelect a Board in pod '%s':" % (selected_pod.get("podName") or pod_id))
            selected_board = prompt_choice(
                "Board number: ",
                boards,
                lambda b: "%s (%s) — %s" % (
                    b.get("name") or b.get("boardId"),
                    b.get("boardId"),
                    b.get("boardType") or "BOARD",
                ),
            )
        else:
            fail("no board selected. Pass --board <boardId> or run `actionboard-cli select` interactively.")

    cfg["pod_id"] = pod_id
    if selected_pod.get("podName"):
        cfg["pod_name"] = selected_pod.get("podName")
    if pod_hostname:
        cfg["pod_hostname"] = pod_hostname
    if selected_pod.get("bucketName"):
        cfg["pod_bucket"] = selected_pod["bucketName"]
    if selected_pod.get("region"):
        cfg["pod_region"] = selected_pod["region"]
    cfg["board_id"] = selected_board["boardId"]
    cfg["board_name"] = selected_board.get("name") or ""
    save_config_json(settings["config_file"], cfg)

    return selected_pod, selected_board, pod_id_token


def ensure_board_folder_hierarchy(settings, pod_id_token, board_id, mission_id, mission_title, subfolder_paths=None, opener=None):
    """Ensure Missions/<short-mission-name>/<subfolders...> exists in Board File Manager.

    Returns a dict with missions_folder_id, mission_folder_id, mission_folder_name, and
    folder_map mapping each subfolder tuple (e.g. (), ('case-files',), ('phase-1', 'case-files'))
    to its FileManager folder ID.
    """
    from .operations import MUTATION_CREATE_FOLDER
    from .documents import short_mission_folder_name
    from .common import fail
    from .api import fetch_board_folders
    from .api import graphql_request

    # Every page: a lookup that stops at the first 100 folders misses an existing `Missions`
    # folder on a busy board and creates a duplicate.
    try:
        folders = fetch_board_folders(settings, pod_id_token, board_id, opener=opener)
    except RuntimeError as exc:
        fail("could not list the board's folders: %s" % exc)

    folder_index = {}
    folder_names = {}
    for f in folders:
        fid = f.get("id")
        fname = (f.get("folderName") or "").strip()
        if not fid or not fname:
            continue
        parent_id = f.get("parentFolderId") or None
        key = (parent_id, fname.lower())
        if key not in folder_index:
            folder_index[key] = fid
            folder_names[fid] = fname

    def get_or_create_folder(parent_id, folder_name, tags, meta):
        key = (parent_id or None, folder_name.strip().lower())
        existing_id = folder_index.get(key)
        if existing_id:
            return existing_id
        folder_input = {
            "boardId": board_id,
            "folderName": folder_name,
            "tags": tags,
            "meta": json.dumps(meta),
            "createdBy": "system",
        }
        if parent_id:
            folder_input["parentFolderId"] = parent_id
        res = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_CREATE_FOLDER,
            {"input": folder_input},
            bearer_token=pod_id_token,
            opener=opener,
        )
        created = ((res.get("filemanager_createFolder") or {}).get("data") or {})
        new_id = created.get("id")
        if not new_id:
            fail("could not create folder %r on board %s" % (folder_name, board_id))
        folder_index[key] = new_id
        folder_names[new_id] = folder_name
        return new_id

    # Reuse an existing root-level Missions/ or Mission/ folder (case-insensitive);
    # otherwise create Missions/ so mission folders never clutter the File Manager root.
    existing_root_id = folder_index.get((None, "missions")) or folder_index.get((None, "mission"))
    if existing_root_id:
        missions_root_id = existing_root_id
        missions_root_name = folder_names.get(existing_root_id) or "Missions"
    else:
        missions_root_name = "Missions"
        missions_root_id = get_or_create_folder(
            None,
            missions_root_name,
            ["missions"],
            {"type": "missions_root"},
        )

    mission_folder_name = short_mission_folder_name(mission_title, fallback_id=mission_id)
    mission_folder_id = get_or_create_folder(
        missions_root_id,
        mission_folder_name,
        ["mission", mission_id],
        {"missionId": mission_id, "type": "mission_root"},
    )

    folder_map = {(): mission_folder_id}
    for raw_path in (subfolder_paths or []):
        parts = tuple(p for p in raw_path if p)
        if not parts or parts in folder_map:
            continue
        current_parent = mission_folder_id
        built = []
        for seg in parts:
            built.append(seg)
            built_key = tuple(built)
            if built_key in folder_map:
                current_parent = folder_map[built_key]
                continue
            current_parent = get_or_create_folder(
                current_parent,
                seg,
                ["mission", mission_id, seg.lower()],
                {"missionId": mission_id, "type": "mission_subfolder", "path": "/".join(built)},
            )
            folder_map[built_key] = current_parent

    return {
        "missions_folder_id": missions_root_id,
        "missions_folder_name": missions_root_name,
        "mission_folder_id": mission_folder_id,
        "mission_folder_name": mission_folder_name,
        "folder_map": folder_map,
    }


def register_mission_files_in_filemanager(
    settings, pod_id_token, board_id, mission_id, mission_title, uploaded_reports, folder_info=None, opener=None
):
    """Register mission files under Missions/<short-mission-name>/<subfolders...> via FileManager."""
    from .operations import MUTATION_CREATE_FILE
    from .api import graphql_request

    if folder_info is None:
        subfolder_paths = [tuple(rep.get("subfolders") or ()) for rep in uploaded_reports]
        folder_info = ensure_board_folder_hierarchy(
            settings,
            pod_id_token,
            board_id,
            mission_id,
            mission_title,
            subfolder_paths=subfolder_paths,
            opener=opener,
        )

    folder_map = folder_info["folder_map"]
    created = []
    for rep in uploaded_reports:
        sub_key = tuple(rep.get("subfolders") or ())
        target_folder_id = folder_map.get(sub_key) or folder_info["mission_folder_id"]
        f_res = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_CREATE_FILE,
            {
                "input": {
                    "boardId": board_id,
                    "folderId": target_folder_id,
                    "fileName": rep["fileName"],
                    "fileType": rep["fileType"],
                    "fileSize": rep["fileSize"],
                    "url": rep["url"],
                    "s3Object": rep["s3Object"],
                    "tags": rep.get("tags"),
                    "note": rep.get("note"),
                    "fileMetaData": json.dumps({
                        "missionId": mission_id,
                        "relPath": rep.get("relPath") or rep["fileName"],
                    }),
                }
            },
            bearer_token=pod_id_token,
            opener=opener,
        )
        f_env = f_res.get("filemanager_createFile") or {}
        if f_env.get("success") and f_env.get("data"):
            created.append(f_env["data"])
    return created, folder_info


def cmd_configure(args):
    from .common import DEFAULT_S3_BUCKET
    from .common import DEFAULT_S3_PREFIX
    from .common import DEFAULT_S3_REGION
    from .common import default_credentials_path
    from .common import fail
    from .common import info
    from .common import load_credentials
    from .common import save_credentials
    cred_file = args.credentials_file or default_credentials_path()
    creds = load_credentials(cred_file)
    if args.from_env_file:
        if not os.path.exists(args.from_env_file):
            fail("--from-env-file %s does not exist" % args.from_env_file)
        with open(args.from_env_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                m = re.match(r"^([A-Z0-9_]+)\s*[:=]\s*(.+)$", line)
                if not m:
                    continue
                k, v = m.group(1).strip(), m.group(2).strip().strip("\"'")
                if k in ("APPSYNC_GRAPHQL_ENDPOINT", "APPSYNC_URL"):
                    creds["appsync_endpoint"] = v
                elif k == "APPSYNC_API_KEY":
                    creds["appsync_api_key"] = v
                elif k == "S3_REGION":
                    creds["s3_region"] = v
                elif k == "S3_BUCKET_NAME":
                    creds["s3_bucket"] = v
                elif k == "S3_PREFIX":
                    creds["s3_prefix"] = v.strip("/")
                elif k == "COGNITO_DOMAIN":
                    creds["cognito_domain"] = v
                elif k == "COGNITO_CLIENT_ID":
                    creds["cognito_client_id"] = v
                elif k == "COGNITO_REDIRECT_URI":
                    creds["cognito_redirect_uri"] = v
                elif k == "AWS_ACCESS_KEY_ID":
                    creds["aws_access_key_id"] = v
                elif k == "AWS_SECRET_ACCESS_KEY":
                    creds["aws_secret_access_key"] = v
                elif k == "AWS_SESSION_TOKEN":
                    creds["aws_session_token"] = v

    if getattr(args, "region", None):
        from .common import normalize_region
        try:
            creds["region"] = normalize_region(args.region)
        except ValueError as exc:
            fail(str(exc))
    if args.login_url is not None:
        if args.login_url.strip():
            creds["cli_login_url"] = args.login_url.strip().rstrip("/")
        else:
            creds.pop("cli_login_url", None)
    if args.edge_proxy_url is not None:
        if args.edge_proxy_url.strip():
            creds["edge_proxy_url"] = args.edge_proxy_url.strip()
        else:
            creds.pop("edge_proxy_url", None)
    if args.endpoint:
        creds["appsync_endpoint"] = args.endpoint.strip()
    if args.api_key:
        creds["appsync_api_key"] = args.api_key.strip()
    if args.s3_region:
        creds["s3_region"] = args.s3_region.strip()
    if args.s3_bucket:
        creds["s3_bucket"] = args.s3_bucket.strip()
    if args.s3_prefix:
        creds["s3_prefix"] = args.s3_prefix.strip().strip("/")
    if args.cognito_domain:
        creds["cognito_domain"] = args.cognito_domain.strip()
    if args.cognito_client_id:
        creds["cognito_client_id"] = args.cognito_client_id.strip()
    if args.aws_access_key_id:
        creds["aws_access_key_id"] = args.aws_access_key_id.strip()
    if args.aws_secret_access_key:
        creds["aws_secret_access_key"] = args.aws_secret_access_key.strip()
    if args.aws_session_token:
        creds["aws_session_token"] = args.aws_session_token.strip()

    creds.setdefault("s3_region", DEFAULT_S3_REGION)
    creds.setdefault("s3_bucket", DEFAULT_S3_BUCKET)
    creds.setdefault("s3_prefix", DEFAULT_S3_PREFIX)
    saved_path = save_credentials(cred_file, creds)
    info("Saved ActionBoard CLI configuration to %s (mode 0600)." % saved_path)
    return 0


def _browser_login(settings, provider, open_browser, timeout, opener=None):
    from .common import info
    from .auth import login_with_browser
    from . import keychain
    creds = login_with_browser(settings, provider=provider, open_browser=open_browser, timeout=timeout, opener=opener)
    info("Logged in as %s (profileId: %s). Tokens stored in the %s."
         % (creds.get("email") or "your account", creds.get("profile_id") or "resolved on pod exchange",
            keychain.describe(load_backend(settings["cred_file"]))))
    return creds


def cmd_login(args, opener=None):
    from .common import fail
    from .common import info
    from .auth import login_with_credentials
    from .auth import resolve_settings
    from . import keychain
    settings = resolve_settings(args.credentials_file, args.config, args)
    password = args.password or os.environ.get("ACTIONBOARD_PASSWORD")

    # Browser sign-in is the default: the password never passes through the CLI or an agent's chat.
    # A password is used only when one is supplied, or when --email is typed in a terminal.
    if not password and (args.browser or args.provider or not args.email or not sys.stdin.isatty()):
        _browser_login(settings, args.provider, not args.no_browser, args.timeout, opener=opener)
        return 0

    email = args.email or os.environ.get("ACTIONBOARD_EMAIL") or settings["creds"].get("email")

    if not email:
        if not sys.stdin.isatty():
            fail("--email or ACTIONBOARD_EMAIL is required in non-interactive mode")
        email = input("ActionBoard Email: ").strip()
    if not password:
        if not sys.stdin.isatty():
            fail("--password or ACTIONBOARD_PASSWORD is required in non-interactive mode")
        password = getpass.getpass("ActionBoard Password: ")

    if not email or not password:
        fail("both email and password are required")

    creds = login_with_credentials(settings, email, password, opener=opener)
    info(
        "Logged in as %s (profileId: %s). Tokens stored in the %s."
        % (creds.get("email"), creds.get("profile_id") or "resolved on pod exchange",
           keychain.describe(load_backend(settings["cred_file"])))
    )
    return 0


def cmd_signup(args, opener=None, browser_open=None):
    """Open the regional sign-up page; in a terminal, wait for the email to be verified, then sign in."""
    from .common import SIGNUP_REGION_CHOICES
    from .common import SIGNUP_REGIONS
    from .auth import SignupRegionPending
    from .auth import ensure_main_token
    from .common import fail
    from .auth import fetch_my_pods
    from .common import info
    from .auth import open_signup_page
    from .auth import resolve_settings
    from .auth import token_is_valid
    as_json = getattr(args, "json", False)
    interactive = not getattr(args, "no_input", False) and sys.stdin.isatty()
    region = (args.region or "").strip().lower()
    if not region:
        if not interactive:
            fail("--region is required with --no-input or without a terminal; choose one of: %s"
                 % ", ".join(SIGNUP_REGION_CHOICES))
        info("Select your ActionBoard region:")
        try:
            region = prompt_choice(
                "Region number: ",
                list(SIGNUP_REGION_CHOICES),
                lambda code: "%s: %s (%s)%s" % (
                    code,
                    SIGNUP_REGIONS[code]["label"],
                    SIGNUP_REGIONS[code]["site"].split("://", 1)[-1],
                    "" if SIGNUP_REGIONS[code]["plugin_login"] else ", plugin sign-in not available yet",
                ),
            )
        except KeyboardInterrupt:
            info("\nStopped. Run `actionboard-cli signup` again when you are ready.")
            return 1
    if region not in SIGNUP_REGION_CHOICES:
        fail("unknown region %r; choose one of: %s" % (args.region, ", ".join(SIGNUP_REGION_CHOICES)))

    try:
        opened = open_signup_page(region, browser_open=browser_open)
    except SignupRegionPending as pending:
        if as_json:
            info(json.dumps({
                "success": False,
                "status": "region_pending",
                "region": pending.region,
                "label": pending.label,
                "signup_url": pending.signup_url,
            }, indent=2))
            sys.exit(2)
        fail("sign-up for %s is at %s. Plugin sign-in for those accounts is not available yet; choose bd to use the plugin now."
             % (pending.label, pending.signup_url))

    if as_json:
        info(json.dumps({
            "success": True,
            "region": opened["region"],
            "label": opened["label"],
            "signup_url": opened["signup_url"],
            "opened": opened["opened"],
            "next_step": "login",
        }, indent=2))
        return 0

    info("Create your ActionBoard account (%s) in the browser tab that just opened." % opened["label"])
    if not opened["opened"]:
        info("No tab opened. Open this link: %s" % opened["signup_url"])
    info("Enter your password and the email verification code only in the browser, never in a chat.")
    if not interactive:
        info("Once your email is verified, run `actionboard-cli login`.")
        return 0

    try:
        input("Press Enter once your email is verified to sign in; Ctrl+C to stop. ")
    except (EOFError, KeyboardInterrupt):
        info("\nStopped. Run `actionboard-cli login` once your email is verified.")
        return 1
    settings = resolve_settings(args.credentials_file, args.config, args)
    creds = settings["creds"]
    if (creds.get("access_token") and token_is_valid(creds.get("access_token"))) or creds.get("refresh_token"):
        try:
            answer = input("Signed in as %s. Signing in with the new account replaces that session. Continue? [y/N] "
                           % (creds.get("email") or "an existing account")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            info("\nStopped. Your existing session was not changed.")
            return 1
        if answer not in ("y", "yes"):
            info("Stopped. Your existing session was not changed.")
            return 0
    _browser_login(settings, None, True, 300, opener=opener)
    main_token = ensure_main_token(settings, interactive=False, opener=opener)
    if not fetch_my_pods(settings, main_token, opener=opener):
        info("This account has no Pod yet, so missions cannot be submitted until it joins or creates one.")
    return 0


def load_backend(cred_file):
    """Which store holds the tokens for this credentials file: a keychain backend name, or None for the file."""
    from .common import load_json_file
    return load_json_file(cred_file).get("keychain_backend")


def cmd_logout(args):
    """Remove the stored tokens (from the keychain and the credentials file); keep the other settings."""
    from .common import info
    from .common import load_json_file
    from .common import save_credentials
    from .auth import resolve_settings
    from . import keychain
    settings = resolve_settings(args.credentials_file, args.config, args)
    cleared = []
    for path in {settings["cred_file"], os.path.abspath(os.path.join(".actionboard", "credentials.json"))}:
        data = load_json_file(path)
        if not data:
            continue
        for key in keychain.SECRET_KEYS + ("expires_at",):
            data.pop(key, None)
        save_credentials(path, data)  # no secrets left: also deletes the keychain item it pointed to
        cleared.append(path)
    info("Logged out. Removed stored ActionBoard tokens%s." % ((" for " + ", ".join(sorted(cleared))) if cleared else ""))
    return 0


def _seconds_left(token):
    from .auth import decode_jwt_payload
    exp = decode_jwt_payload(token).get("exp")
    return max(0, int(exp - time.time())) if isinstance(exp, (int, float)) else None


def cmd_status(args, opener=None):
    from .operations import SYNC_MODES
    from .auth import get_cached_pod_id_token
    from .auth import renew_main_token
    from .auth import signed_in_with_social
    from .common import info
    from .auth import resolve_aws_credentials
    from .auth import resolve_settings
    from .auth import token_is_valid
    from . import keychain
    settings = resolve_settings(args.credentials_file, args.config, args)
    creds = settings["creds"]
    cfg = settings["cfg"]
    aws_creds = resolve_aws_credentials(creds)
    env_token = bool(os.environ.get("ACTIONBOARD_ACCESS_TOKEN"))
    has_main_token = env_token or bool(creds.get("access_token") and token_is_valid(creds.get("access_token")))
    pod_token = get_cached_pod_id_token(settings, cfg.get("pod_id"))
    has_refresh = bool(creds.get("refresh_token"))
    stored = bool(creds.get("access_token") or has_refresh)

    # A stored refresh token is not proof of a session: the server can refuse it. Try it once.
    renewal_error = None
    if not has_main_token and has_refresh:
        try:
            token, renewal_error = renew_main_token(settings, opener=opener)
        except SystemExit:
            token, renewal_error = None, "could not reach ActionBoard"
        has_main_token = bool(token)

    if has_main_token:
        session = "active"
    elif pod_token and not settings["edge_proxy"]:
        # Direct mode only: there Board commands run on the Pod token alone. Through the edge proxy
        # every call also carries the main token (X-Edge-Auth), so a Pod token by itself is not a session.
        session = "pod-only"
    elif stored:
        session = "expired"
    else:
        session = "none"
    has_token = session in ("active", "pod-only")

    status_obj = {
        "credentials_file": settings["cred_file"],
        "config_file": settings["config_file"],
        "region": settings["region"],
        "appsync_configured": bool(settings["endpoint"] and (settings["api_key"] or settings["edge_proxy"])),
        "connection": "edge" if settings["edge_proxy"] else "direct",
        "edge_proxy_url": settings["edge_proxy"],
        "appsync_endpoint": settings["endpoint"] or "",
        "logged_in": has_token,
        "session": session,
        "access_token_expires_in": None if env_token else _seconds_left(creds.get("access_token")),
        "pod_token_expires_in": _seconds_left(pod_token) if pod_token else None,
        "renewal_error": renewal_error or "",
        "signed_in_with": ("google_or_linkedin" if signed_in_with_social(creds) else "email") if stored else "",
        "token_storage": keychain.describe(load_backend(settings["cred_file"])) if stored else "none",
        "has_refresh_token": has_refresh,
        "email": creds.get("email") or "",
        "profile_id": creds.get("profile_id") or "",
        "s3_bucket": settings["s3_bucket"],
        "s3_region": settings["s3_region"],
        "s3_prefix": settings["s3_prefix"],
        "aws_s3_credentials_ready": bool(aws_creds),
        "default_pod_id": cfg.get("pod_id") or "",
        "default_pod_name": cfg.get("pod_name") or "",
        "default_board_id": cfg.get("board_id") or "",
        "default_board_name": cfg.get("board_name") or "",
        "mission_sync": cfg.get("mission_sync") if cfg.get("mission_sync") in SYNC_MODES else "ask",
    }
    if getattr(args, "json", False):
        info(json.dumps(status_obj, indent=2))
        return 0

    info("ActionBoard CLI Status:")
    info("  Credentials file : %s" % status_obj["credentials_file"])
    if settings["edge_proxy"]:
        info("  Connection       : edge proxy %s (no API key needed)" % settings["edge_proxy"])
    else:
        info("  AppSync endpoint : %s (direct, API key)" % (status_obj["appsync_endpoint"] or "NOT SET"))
    info("  Authenticated    : %s%s" % (
        "yes" if has_token else "no",
        (" (%s, profileId=%s)" % (status_obj["email"], status_obj["profile_id"] or "n/a")) if status_obj["email"] else "",
    ))
    left = status_obj["access_token_expires_in"]
    info("  Session          : %s%s" % (
        session,
        (" (about %d min left)" % (left // 60)) if session == "active" and left else "",
    ))
    if renewal_error:
        info("  Renewal          : failed (%s). Run `actionboard-cli login`." % renewal_error)
    info("  Token storage    : %s" % status_obj["token_storage"])
    info("  S3 target        : s3://%s/%s (%s) — AWS creds: %s" % (
        status_obj["s3_bucket"],
        status_obj["s3_prefix"],
        status_obj["s3_region"],
        "ready" if status_obj["aws_s3_credentials_ready"] else "not set (optional: files upload through the %s)" % (
            "edge proxy" if settings["edge_proxy"] else "pod"),
    ))
    info("  Selected Pod     : %s" % (
        ("%s (%s)" % (status_obj["default_pod_name"], status_obj["default_pod_id"]))
        if status_obj["default_pod_id"] else "none"
    ))
    info("  Mission sync     : %s" % status_obj["mission_sync"])
    info("  Selected Board   : %s" % (
        ("%s (%s)" % (status_obj["default_board_name"], status_obj["default_board_id"]))
        if status_obj["default_board_id"] else "none"
    ))
    return 0


def cmd_pods(args, opener=None):
    from .auth import ensure_main_token
    from .auth import fetch_my_pods
    from .common import info
    from .auth import resolve_settings
    settings = resolve_settings(args.credentials_file, args.config, args)
    main_token = ensure_main_token(settings, interactive=not getattr(args, "no_input", False), opener=opener)
    pods = fetch_my_pods(settings, main_token, opener=opener)
    if getattr(args, "json", False):
        info(json.dumps(pods, indent=2))
        return 0
    if not pods:
        info("No pods found for this account.")
        return 0
    info("%-38s  %-24s  %-10s  %-16s  %s" % ("POD ID", "NAME", "ROLE", "REGION", "HOSTNAME"))
    for p in pods:
        info("%-38s  %-24s  %-10s  %-16s  %s" % (
            p.get("podId") or "",
            (p.get("podName") or p.get("slug") or "")[:24],
            p.get("memberRole") or "",
            p.get("region") or "",
            p.get("hostname") or "",
        ))
    return 0


def cmd_boards(args, opener=None):
    from .auth import ensure_main_token
    from .auth import ensure_pod_id_token
    from .common import fail
    from .api import fetch_my_boards
    from .auth import fetch_my_pods
    from .auth import get_cached_pod_id_token
    from .common import info
    from .auth import resolve_settings
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False)
    pod_id = args.pod or settings["cfg"].get("pod_id")
    pod_id_token = get_cached_pod_id_token(settings, pod_id)
    if not pod_id_token:
        main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
        if not pod_id:
            pods = fetch_my_pods(settings, main_token, opener=opener)
            if len(pods) == 1:
                pod_id = pods[0]["podId"]
            else:
                fail("pass --pod <podId> or run `actionboard-cli select` first")
        pod_id_token = ensure_pod_id_token(settings, main_token, pod_id, opener=opener)
    boards = fetch_my_boards(settings, pod_id_token, pod_id=pod_id, search_term=args.search, opener=opener)
    if getattr(args, "json", False):
        info(json.dumps(boards, indent=2))
        return 0
    if not boards:
        info("No boards found in pod %s." % pod_id)
        return 0
    info("%-38s  %-28s  %-10s  %s" % ("BOARD ID", "NAME", "TYPE", "STATUS"))
    for b in boards:
        info("%-38s  %-28s  %-10s  %s" % (
            b.get("boardId") or "",
            (b.get("name") or "")[:28],
            b.get("boardType") or "",
            b.get("boardStatus") or "",
        ))
    return 0


def cmd_missions(args, opener=None):
    from .operations import MUTATION_DELETE_MISSION
    from .auth import ensure_main_token
    from .auth import ensure_pod_id_token
    from .common import fail
    from .api import fetch_missions_by_board
    from .auth import get_cached_pod_id_token
    from .api import graphql_request
    from .common import info
    from .auth import resolve_settings
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False)
    pod_id = args.pod or settings["cfg"].get("pod_id")
    board_id = args.board or settings["cfg"].get("board_id")
    if not pod_id or not board_id:
        fail("pass --pod <podId> and --board <boardId>, or run `actionboard-cli select` first")
    pod_id_token = get_cached_pod_id_token(settings, pod_id)
    if not pod_id_token:
        main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
        pod_id_token = ensure_pod_id_token(settings, main_token, pod_id, opener=opener)

    if getattr(args, "delete", None):
        graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_DELETE_MISSION,
            {"boardId": board_id, "missionId": args.delete},
            bearer_token=pod_id_token,
            opener=opener,
        )
        info("Deleted mission %s from board %s." % (args.delete, board_id))
        return 0

    missions = fetch_missions_by_board(settings, pod_id_token, board_id, opener=opener)
    if getattr(args, "json", False):
        info(json.dumps(missions, indent=2))
        return 0
    if not missions:
        info("No missions found on board %s." % board_id)
        return 0
    info("%-38s  %-12s  %-6s  %s" % ("MISSION ID", "STATUS", "FILES", "TITLE"))
    for m in missions:
        info("%-38s  %-12s  %-6s  %s" % (
            m.get("missionId") or "",
            m.get("status") or "",
            str(m.get("totalFiles") if m.get("totalFiles") is not None else 0),
            m.get("title") or "",
        ))
    return 0


def _resolve_pod_token_and_profile(settings, main_token=None, pod_arg=None, interactive=True, opener=None):
    from .auth import decode_jwt_payload
    from .auth import ensure_main_token
    from .auth import ensure_pod_id_token
    from .common import fail
    from .auth import fetch_my_pods
    from .auth import get_cached_pod_id_token
    from .common import info
    cfg = settings["cfg"]
    if settings.get("edge_proxy") and not main_token:
        # Every edge request needs the main-pool token, so log in (or refresh) up front.
        main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
    target_pod_id = pod_arg or cfg.get("pod_id")
    cached_pod_token = get_cached_pod_id_token(settings, target_pod_id)

    if cached_pod_token and target_pod_id:
        selected_pod = {
            "podId": target_pod_id,
            "podName": cfg.get("pod_name") if cfg.get("pod_id") == target_pod_id else "",
            "hostname": cfg.get("pod_hostname") if cfg.get("pod_id") == target_pod_id else "",
            "bucketName": cfg.get("pod_bucket") if cfg.get("pod_id") == target_pod_id else "",
            "region": cfg.get("pod_region") if cfg.get("pod_id") == target_pod_id else "",
        }
        pod_id_token = cached_pod_token
    else:
        if not main_token:
            main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
        pods = fetch_my_pods(settings, main_token, opener=opener)
        if not pods:
            fail("your ActionBoard account has no pods.")

        selected_pod = None
        if target_pod_id:
            for p in pods:
                if p.get("podId") == target_pod_id or p.get("slug") == target_pod_id or p.get("podName") == target_pod_id:
                    selected_pod = p
                    break
            if not selected_pod and pod_arg:
                fail("pod %r not found in your pods list" % pod_arg)

        if not selected_pod:
            if len(pods) == 1 or not interactive or not sys.stdin.isatty():
                selected_pod = pods[0]
            else:
                info("\nSelect an ActionBoard Pod:")
                selected_pod = prompt_choice(
                    "Pod number: ",
                    pods,
                    lambda p: "%s (%s) — role: %s" % (
                        p.get("podName") or p.get("slug") or p.get("podId"),
                        p.get("podId"),
                        p.get("memberRole") or "member",
                    ),
                )

        pod_id = selected_pod["podId"]
        pod_id_token = ensure_pod_id_token(
            settings, main_token, pod_id, pod_hostname=selected_pod.get("hostname"), opener=opener
        )

    profile_id = (
        settings["creds"].get("profile_id")
        or decode_jwt_payload(pod_id_token).get("custom:profileId")
        or ""
    )
    return selected_pod, pod_id_token, profile_id


def cmd_assigned(args, opener=None):
    from .api import fetch_my_invitations
    from .common import info
    from .common import warn
    from .auth import resolve_settings
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False) and sys.stdin.isatty()
    pod, pod_id_token, _ = _resolve_pod_token_and_profile(
        settings, None, pod_arg=args.pod, interactive=interactive, opener=opener
    )
    profile_id = my_profile_id_for_reads(settings, pod_id_token, interactive=interactive, opener=opener)
    board_filter = args.board or settings["cfg"].get("board_id")

    assigned_missions = []
    if board_filter:
        assigned_missions = fetch_assigned_missions(
            settings, pod_id_token, board_filter, profile_id, opener=opener, **_mission_query_args(args))
    else:
        warn("no board selected, so assigned missions are not listed. Pass --board <boardId> or run `actionboard-cli select`.")

    invitations = []
    try:
        invitations = fetch_my_invitations(
            settings, pod_id_token, status=getattr(args, "invitation_status", None), opener=opener
        )
        if args.board:
            invitations = [inv for inv in invitations if inv.get("boardId") == args.board]
    except Exception:
        invitations = []

    if getattr(args, "json", False):
        info(json.dumps({
            "pod_id": pod["podId"],
            "profile_id": profile_id,
            "assigned_missions": assigned_missions,
            "invitations": invitations,
        }, indent=2))
        return 0

    if not assigned_missions and not invitations:
        info("No missions or invitations currently assigned to profile %s in pod %s." % (profile_id or "current user", pod["podId"]))
        return 0

    if assigned_missions:
        info("Assigned Missions (%d):" % len(assigned_missions))
        info("%-38s  %-38s  %-12s  %s" % ("MISSION ID", "BOARD ID", "STATUS", "TITLE"))
        for m in assigned_missions:
            info("%-38s  %-38s  %-12s  %s" % (
                m.get("missionId") or "",
                m.get("boardId") or "",
                m.get("status") or "",
                m.get("title") or "",
            ))
    if invitations:
        if assigned_missions:
            info("")
        info("Mission Invitations (%d):" % len(invitations))
        info("%-38s  %-38s  %-12s  %s" % ("INVITATION ID", "MISSION ID", "STATUS", "BOARD ID"))
        for inv in invitations:
            info("%-38s  %-38s  %-12s  %s" % (
                inv.get("invitationId") or "",
                inv.get("missionId") or "",
                inv.get("status") or "",
                inv.get("boardId") or "",
            ))
    return 0


def cmd_fetch(args, opener=None, on_progress=None):
    """Fetch an assigned (or selected) mission's Brief and Plan from ActionBoard to local disk."""
    progress = on_progress or (lambda cur, tot=None, msg="": None)
    progress(0, 3, "Fetching mission details...")
    from .common import MISSION_FILES
    from .operations import MUTATION_ACCEPT_MISSION_INVITATION
    from .operations import MUTATION_UPDATE_MISSION_STATUS
    from .operations import QUERY_GET_MISSION_INVITATION
    from .operations import QUERY_GET_MISSION_PLAN
    from .storage import download_bytes_from_s3
    from .api import download_bytes_via_edge
    from .common import fail
    from .api import fetch_files_by_board_and_folder
    from .api import fetch_mission
    from .api import fetch_mission_plans
    from .api import fetch_my_invitations
    from .api import graphql_request
    from .common import info
    from .documents import materialize_fetched_mission_docs
    from .auth import resolve_aws_credentials
    from .auth import resolve_settings
    from .common import save_config_json
    from .documents import slugify_title
    from .common import warn
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False) and sys.stdin.isatty()
    pod, pod_id_token, _ = _resolve_pod_token_and_profile(
        settings, None, pod_arg=args.pod, interactive=interactive, opener=opener
    )
    profile_id = my_profile_id_for_reads(settings, pod_id_token, interactive=interactive, opener=opener)
    pod_id = pod["podId"]
    cfg = settings["cfg"]
    board_id = args.board or cfg.get("board_id")
    mission_id = args.mission_id
    invitation_id = args.invitation_id
    selected_mission = None

    if invitation_id and not mission_id:
        if not board_id:
            invs = fetch_my_invitations(settings, pod_id_token, opener=opener)
            for inv in invs:
                if inv.get("invitationId") == invitation_id:
                    board_id = inv.get("boardId")
                    mission_id = inv.get("missionId")
                    break
        if board_id and not mission_id:
            inv_data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                QUERY_GET_MISSION_INVITATION,
                {"invitationId": invitation_id, "boardId": board_id},
                bearer_token=pod_id_token,
                opener=opener,
            )
            inv_obj = inv_data.get("assistprofile_getMissionInvitation") or {}
            mission_id = inv_obj.get("missionId")

    if not mission_id:
        candidates = []
        if board_id:
            for m in fetch_assigned_missions(settings, pod_id_token, board_id, profile_id, opener=opener,
                                             **_mission_query_args(args)):
                candidates.append({"kind": "assigned", "mission": m, "invitation": None})
        try:
            for inv in fetch_my_invitations(settings, pod_id_token, opener=opener):
                if inv.get("status") in ("PENDING", "ACCEPTED") and (not args.board or inv.get("boardId") == args.board):
                    if not any(c["mission"].get("missionId") == inv.get("missionId") for c in candidates if c.get("mission")):
                        m_obj = fetch_mission(settings, pod_id_token, inv["boardId"], inv["missionId"], opener=opener)
                        if m_obj:
                            candidates.append({"kind": "invitation", "mission": m_obj, "invitation": inv})
        except Exception:
            pass

        if not candidates:
            fail("no assigned missions or invitations found. Pass --board <boardId> --mission-id <missionId>.")

        if len(candidates) == 1 or not interactive:
            picked = candidates[0]
        else:
            info("\nSelect a Mission to fetch:")
            picked = prompt_choice(
                "Mission number: ",
                candidates,
                lambda c: "[%s] %s (missionId: %s, boardId: %s, status: %s)" % (
                    "INVITED:" + c["invitation"].get("status", "") if c["kind"] == "invitation" else c["kind"].upper(),
                    c["mission"].get("title") or "Untitled",
                    c["mission"].get("missionId"),
                    c["mission"].get("boardId"),
                    c["mission"].get("status") or "INITIATED",
                ),
            )
        selected_mission = picked["mission"]
        mission_id = selected_mission["missionId"]
        board_id = selected_mission["boardId"]
        if picked.get("invitation") and not invitation_id:
            invitation_id = picked["invitation"].get("invitationId")

    if not selected_mission:
        if not selected_mission and board_id:
            selected_mission = fetch_mission(settings, pod_id_token, board_id, mission_id, opener=opener)
        if not selected_mission:
            fail("could not find mission %s (pass --board <boardId>)" % mission_id)
        # A mission named without an invitation must be assigned to you; never pull someone else's.
        if not invitation_id and selected_mission.get("assignedAgentProfileId") != profile_id:
            fail("mission %s is not assigned to you. Use `assigned` to list your missions." % mission_id)

    if invitation_id and getattr(args, "accept", False):
        acc_data = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_ACCEPT_MISSION_INVITATION,
            {"invitationId": invitation_id, "boardId": board_id},
            bearer_token=pod_id_token,
            opener=opener,
        )
        acc = acc_data.get("assistprofile_acceptMissionInvitation") or {}
        info("Accepted mission invitation %s (status: %s)." % (invitation_id, acc.get("status") or "ACCEPTED"))

    # Fetch MissionPlan(s) for this mission
    selected_plan = None
    if getattr(args, "plan_id", None):
        p_data = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            QUERY_GET_MISSION_PLAN,
            {"missionId": mission_id, "planId": args.plan_id},
            bearer_token=pod_id_token,
            opener=opener,
        )
        selected_plan = p_data.get("assistprofile_getMissionPlan")
    else:
        plans = fetch_mission_plans(settings, pod_id_token, mission_id, opener=opener)
        if plans:
            sel_plan_id = selected_mission.get("selectedPlanId")
            for p in plans:
                if sel_plan_id and p.get("planId") == sel_plan_id:
                    selected_plan = p
                    break
            if not selected_plan and profile_id:
                for p in plans:
                    if p.get("assignedAgentProfileId") == profile_id or p.get("createdByProfileId") == profile_id:
                        selected_plan = p
                        break
            if not selected_plan:
                selected_plan = plans[0]

    # Check if the mission folder on the board has attached files (e.g. mission-brief.md, mission-plan.md)
    downloaded_files = {}
    aws_creds = resolve_aws_credentials(settings["creds"])
    for folder_key in ("missionFolderId", "reportsSubfolderId"):
        folder_id = selected_mission.get(folder_key)
        if not folder_id:
            continue
        folder_files = fetch_files_by_board_and_folder(settings, pod_id_token, board_id, folder_id, opener=opener)
        for fitem in folder_files:
            fname = fitem.get("fileName") or ""
            # Strip optional `<timestamp>-` prefix if present
            clean_name = re.sub(r"^\d{10,}-", "", fname)
            if clean_name in dict((m[0], True) for m in MISSION_FILES) and clean_name not in downloaded_files:
                s3_obj = fitem.get("s3Object") or {}
                if (aws_creds or settings.get("edge_proxy")) and s3_obj.get("bucket") and s3_obj.get("key"):
                    try:
                        dl_region = s3_obj.get("region") or pod.get("region") or settings["s3_region"]
                        if aws_creds:
                            progress(1, 3, "Downloading %s..." % clean_name)
                            raw_bytes = download_bytes_from_s3(
                                s3_obj["bucket"],
                                dl_region,
                                s3_obj["key"],
                                aws_creds,
                                opener=opener,
                            )
                        else:
                            progress(1, 3, "Downloading %s..." % clean_name)
                            raw_bytes = download_bytes_via_edge(
                                settings, s3_obj["bucket"], s3_obj["key"], opener=opener, region=dl_region
                            )
                        downloaded_files[clean_name] = raw_bytes
                    except Exception as exc:
                        warn("could not download %s from S3: %s" % (clean_name, exc))

    slug = slugify_title(selected_mission.get("title"), mission_id)
    date_prefix = (selected_mission.get("startDate") or selected_mission.get("createdAt") or "")[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_prefix):
        date_prefix = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")

    out_dir = args.out_dir or os.path.join("docs", "missions", "%s-%s" % (date_prefix, slug))

    # Snapshot existing local files before overwriting so re-fetches report an exact delta.
    before_files = {}
    if os.path.isdir(out_dir):
        for entry_name in os.listdir(out_dir):
            full_path = os.path.join(out_dir, entry_name)
            if os.path.isfile(full_path):
                try:
                    raw = open(full_path, "rb").read()
                    before_files[entry_name] = (
                        hashlib.sha256(raw).hexdigest(),
                        raw.decode("utf-8", errors="replace").splitlines(),
                    )
                except OSError:
                    pass

    written_files = materialize_fetched_mission_docs(
        out_dir, slug, selected_mission, plan_obj=selected_plan, downloaded_files=downloaded_files
    )

    added_files, modified_files, unchanged_files = [], [], []
    for rel_name in written_files:
        fname = os.path.basename(rel_name)
        full_path = rel_name if os.path.isabs(rel_name) else os.path.join(out_dir, fname)
        if fname not in before_files:
            added_files.append(fname)
            continue
        try:
            raw_after = open(full_path, "rb").read()
            after_hash = hashlib.sha256(raw_after).hexdigest()
            prev_hash, prev_lines = before_files[fname]
            if after_hash == prev_hash:
                unchanged_files.append(fname)
            else:
                import difflib
                after_lines = raw_after.decode("utf-8", errors="replace").splitlines()
                sm = difflib.SequenceMatcher(None, prev_lines, after_lines)
                lines_added = sum(j2 - j1 for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag in ("insert", "replace"))
                lines_removed = sum(i2 - i1 for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag in ("delete", "replace"))
                modified_files.append({"file": fname, "lines_added": lines_added, "lines_removed": lines_removed})
        except OSError:
            modified_files.append({"file": fname})
    fetch_changes = {
        "is_refetch": bool(before_files),
        "added": added_files,
        "modified": modified_files,
        "unchanged": unchanged_files,
    }

    if getattr(args, "start", False):
        try:
            graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_UPDATE_MISSION_STATUS,
                {"input": {"boardId": board_id, "missionId": mission_id, "status": "IN_PROGRESS"}},
                bearer_token=pod_id_token,
                opener=opener,
            )
            selected_mission["status"] = "IN_PROGRESS"
            info("Marked mission %s as IN_PROGRESS." % mission_id)
        except Exception as exc:
            warn("could not update mission status to IN_PROGRESS: %s" % exc)

    # Save Pod, Board, and Mission linkage to .actionboard/config.json
    cfg["pod_id"] = pod_id
    cfg["pod_name"] = pod.get("podName") or ""
    if pod.get("bucketName"):
        cfg["pod_bucket"] = pod["bucketName"]
    if pod.get("region"):
        cfg["pod_region"] = pod["region"]
    cfg["board_id"] = board_id
    missions_map = cfg.get("missions") if isinstance(cfg.get("missions"), dict) else {}
    missions_map[slug] = {
        "mission_id": mission_id,
        "plan_id": (selected_plan or {}).get("planId") or "",
        "invitation_id": invitation_id or "",
        "board_id": board_id,
        "pod_id": pod_id,
        "title": selected_mission.get("title") or slug,
        "mission_dir": out_dir,
        "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    cfg["missions"] = missions_map
    save_config_json(settings["config_file"], cfg)

    mission_label = selected_mission.get("title") or slug
    if getattr(args, "start", False):
        progress(3, 3, "Mission started: %s" % mission_label)
    else:
        progress(3, 3, "Mission fetched: %s" % mission_label)

    fetch_summary = {
        "success": True,
        "pod_id": pod_id,
        "board_id": board_id,
        "mission_id": mission_id,
        "plan_id": (selected_plan or {}).get("planId") or "",
        "invitation_id": invitation_id or "",
        "slug": slug,
        "title": selected_mission.get("title") or "",
        "status": selected_mission.get("status") or "",
        "mission_dir": os.path.abspath(out_dir),
        "files_written": written_files,
        "changes": fetch_changes,
    }
    if getattr(args, "json", False):
        info(json.dumps(fetch_summary, indent=2))
    else:
        info("\n=== Fetched Assigned Mission ===")
        info("  Title        : %s" % fetch_summary["title"])
        info("  Mission ID   : %s (status: %s)" % (mission_id, fetch_summary["status"]))
        info("  Board ID     : %s (Pod: %s)" % (board_id, pod_id))
        info("  Plan ID      : %s" % (fetch_summary["plan_id"] or "synthesized from mission metadata"))
        info("  Local Folder : %s" % fetch_summary["mission_dir"])
        info("  Files Ready  : %s" % ", ".join(written_files))
        info("\nNext step: review %s/mission-brief.md and %s/mission-plan.md, start your work, and run `actionboard-cli submit --mission-dir %s` when complete." % (out_dir, out_dir, out_dir))
    return 0


def cmd_select(args, opener=None):
    from .auth import ensure_main_token
    from .common import info
    from .auth import resolve_settings
    from .common import save_config_json
    settings = resolve_settings(args.credentials_file, args.config, args)
    cfg = settings["cfg"]
    if args.sync and not args.pod and not args.board and cfg.get("board_id"):
        cfg["mission_sync"] = args.sync
        save_config_json(settings["config_file"], cfg)
        info("Mission sync set to %s." % args.sync)
        return 0
    main_token = ensure_main_token(settings, interactive=True, opener=opener)
    pod, board, _ = select_pod_and_board(
        settings,
        main_token,
        pod_arg=args.pod,
        board_arg=args.board,
        interactive=True,
        opener=opener,
    )
    info(
        "Saved selection to %s: Pod '%s' (%s) -> Board '%s' (%s)."
        % (
            settings["config_file"],
            pod.get("podName") or pod["podId"],
            pod["podId"],
            board.get("name") or board["boardId"],
            board["boardId"],
        )
    )
    if args.sync:
        settings["cfg"]["mission_sync"] = args.sync
        save_config_json(settings["config_file"], settings["cfg"])
        info("Mission sync set to %s." % args.sync)
    return 0


def find_linked_mission(missions_map, mission_dir, slug):
    """Find the board link for a local mission folder: by its saved folder path first, then by slug."""
    target = os.path.abspath(mission_dir) if mission_dir else None
    for key, entry in missions_map.items():
        if isinstance(entry, dict) and target and entry.get("mission_dir") and os.path.abspath(entry["mission_dir"]) == target:
            return key, entry
    entry = missions_map.get(slug)
    return slug, (entry if isinstance(entry, dict) else {})


def list_mission_files(settings, pod_id_token, board_id, mission_id, opener=None):
    from .operations import QUERY_LIST_MISSION_FILES
    from .operations import QUERY_LIST_MISSION_FILES_PAGE
    from .api import graphql_request
    files, next_token = [], None
    for _ in range(20):  # shortcut: stops after 20 pages (1,000 files); missions hold a handful
        variables = {"missionId": mission_id, "boardId": board_id, "limit": 50}
        if next_token:
            variables["nextToken"] = next_token
        data = graphql_request(
            settings["endpoint"], settings["api_key"],
            QUERY_LIST_MISSION_FILES_PAGE if next_token else QUERY_LIST_MISSION_FILES, variables,
            bearer_token=pod_id_token, opener=opener,
        )
        res = data.get("assistprofile_listMissionFiles") or {}
        if not res.get("success"):
            raise RuntimeError(res.get("message") or "listMissionFiles returned success=false")
        files.extend(res.get("items") or [])
        next_token = res.get("nextToken")
        if not next_token:
            break
    return files


def is_cli_file(existing, local_file, mission_id, target_folder_id=None):
    """True only for a file this CLI registered for the same local file name (and folder, if known).

    Files people uploaded through the web or mobile app never carry the CLI tag or the CLI's exact
    note and tag list, so they are never replaced. The second check covers uploads made before the tag existed.
    """
    from .operations import CLI_FILE_TAG
    if existing.get("fileName") != local_file["fileName"]:
        return False
    if target_folder_id and existing.get("folderId") and existing.get("folderId") != target_folder_id:
        return False
    tags = existing.get("tags") or []
    if CLI_FILE_TAG in tags:
        return True
    return tags == local_file["tags"] + [mission_id] and existing.get("note") == local_file["note"]


def plan_file_sync(files_to_upload, existing_files, mission_id, hashes, replace=True, folder_map=None):
    """Split local files into (to_upload, unchanged, file ids to delete after the upload succeeds)."""
    to_upload, unchanged, to_delete = [], [], []
    for f in files_to_upload:
        target_folder_id = None
        if folder_map:
            target_folder_id = folder_map.get(tuple(f.get("subfolders") or ()))
        owned = [e for e in existing_files if is_cli_file(e, f, mission_id, target_folder_id=target_folder_id)]
        file_hash = hashes.get(f.get("relPath") or f["fileName"]) or hashes.get(f["fileName"])
        same = [e for e in owned if file_hash and "sha256:%s" % file_hash in (e.get("tags") or [])]
        if same:
            unchanged.append(f)
            stale = [e for e in owned if e is not same[0]]
        else:
            to_upload.append(f)
            stale = owned
        if replace:
            to_delete.extend(e["id"] for e in stale if e.get("id"))
    return to_upload, unchanged, to_delete


def cmd_submit(args, opener=None, on_progress=None):
    progress = on_progress or (lambda cur, tot=None, msg="": None)
    from .operations import CLI_FILE_TAG
    from .operations import MUTATION_CREATE_MISSION
    from .operations import MUTATION_CREATE_MISSION_PLAN
    from .operations import MUTATION_DELETE_MISSION_FILE
    from .operations import MUTATION_SUBMIT_MISSION_PLAN
    from .operations import MUTATION_UPDATE_MISSION
    from .operations import MUTATION_UPDATE_MISSION_PLAN
    from .operations import MUTATION_UPDATE_MISSION_STATUS
    from .operations import MUTATION_SUBMIT_REPORTS
    from .operations import QUERY_GET_MISSION_INVITATION
    from .documents import build_plan_markdown
    from .documents import collect_mission_files
    from .documents import short_mission_folder_name
    from .auth import ensure_main_token
    from .common import fail
    from .api import fetch_files_by_board_and_folder
    from .api import fetch_missions_by_board
    from .auth import fetch_my_pods
    from .documents import find_latest_mission_dir
    from .api import graphql_request
    from .common import info
    from .documents import parse_mission_metadata
    from .auth import resolve_aws_credentials
    from .auth import resolve_settings
    from .common import save_config_json
    from .storage import upload_bytes_to_s3
    from .api import upload_bytes_via_edge
    from .storage import upload_bytes_via_pod
    from .common import warn
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False) and sys.stdin.isatty()

    mission_dir = args.mission_dir
    if not mission_dir:
        mission_dir = find_latest_mission_dir(".")
        if not mission_dir:
            fail("could not auto-detect a mission directory. Pass --mission-dir <path>.")
    if not os.path.isdir(mission_dir):
        fail("--mission-dir %s does not exist or is not a directory" % mission_dir)

    meta = parse_mission_metadata(mission_dir)
    title = args.title or meta["title"]
    short_description = args.description or meta["short_description"]
    plan_markdown = build_plan_markdown(mission_dir)
    phase = getattr(args, "phase", None)
    files_to_upload = collect_mission_files(mission_dir, phase=phase)

    if not plan_markdown and not files_to_upload:
        fail("no mission documents (brief, plan, or report) found in %s" % mission_dir)

    if args.dry_run:
        summary = {
            "dry_run": True,
            "mission_dir": os.path.abspath(mission_dir),
            "slug": meta["slug"],
            "title": title,
            "mission_folder": ("Missions/%s" % short_mission_folder_name(title, fallback_id=meta["slug"])
                               if missions_folder_hierarchy_enabled() else None),
            "short_description": short_description,
            "has_plan_markdown": bool(plan_markdown),
            "plan_markdown_bytes": len(plan_markdown.encode("utf-8")),
            "files": [f.get("relPath") or f["fileName"] for f in files_to_upload],
            "s3_bucket": settings["s3_bucket"],
            "s3_region": settings["s3_region"],
            "s3_prefix": settings["s3_prefix"],
        }
        info(json.dumps(summary, indent=2))
        return 0

    # Hard block first: no ActionAssist Profile means no Pod exchange, no S3 upload and no mutation.
    progress(0, len(files_to_upload) + 3, "Preparing mission submission...")
    my_profile_id = require_my_profile_id(settings, interactive=interactive, opener=opener)

    pod, board, pod_id_token = select_pod_and_board(
        settings,
        None,
        pod_arg=args.pod,
        board_arg=args.board,
        interactive=interactive,
        opener=opener,
    )
    pod_id = pod["podId"]
    board_id = board["boardId"]
    pod_hostname = pod.get("hostname") or ""
    pod_bucket = pod.get("bucketName") or ""
    pod_region = pod.get("region") or ""
    profile_id = args.assigned_agent or my_profile_id

    cfg = settings["cfg"]
    missions_map = cfg.get("missions") if isinstance(cfg.get("missions"), dict) else {}
    link_key, saved_entry = find_linked_mission(missions_map, mission_dir, meta["slug"])

    mission_id = args.mission_id
    if not mission_id and saved_entry.get("board_id") == board_id:
        mission_id = saved_entry.get("mission_id")

    invitation = None
    if args.invitation_id:
        inv_data = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            QUERY_GET_MISSION_INVITATION,
            {"invitationId": args.invitation_id, "boardId": board_id},
            bearer_token=pod_id_token,
            opener=opener,
        )
        invitation = inv_data.get("assistprofile_getMissionInvitation")
        if not invitation:
            fail("invitation %s not found on board %s" % (args.invitation_id, board_id))
        if not mission_id:
            mission_id = invitation.get("missionId")

    existing_missions = []
    if not mission_id and not args.create_mission:
        existing_missions = fetch_missions_by_board(settings, pod_id_token, board_id, opener=opener)
        for m in existing_missions:
            if (m.get("title") or "").strip().lower() == title.strip().lower():
                mission_id = m.get("missionId")
                break

        if not mission_id and existing_missions and interactive:
            info("\nSelect a Mission on board '%s' (%s):" % (board.get("name") or board_id, board_id))
            chosen = prompt_choice(
                "Mission number (0 to create new): ",
                existing_missions,
                lambda m: "%s (%s) [%s]" % (
                    m.get("title") or "Untitled",
                    m.get("missionId"),
                    m.get("status") or "INITIATED",
                ),
                allow_zero_label="Create new mission: '%s'" % title,
            )
            if chosen:
                mission_id = chosen["missionId"]

    created_new_mission = False
    if not mission_id:
        create_input = {
            "boardId": board_id,
            "title": title,
            "shortDescription": short_description,
        }
        if profile_id:
            create_input["assignedAgentProfileId"] = profile_id
        if meta.get("start_date"):
            create_input["startDate"] = meta["start_date"]
        if meta.get("end_date"):
            create_input["endDate"] = meta["end_date"]

        c_data = graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_CREATE_MISSION,
            {"input": create_input},
            bearer_token=pod_id_token,
            opener=opener,
        )
        c_mission = c_data.get("assistprofile_createMission") or {}
        mission_id = c_mission.get("missionId")
        if not mission_id:
            fail("failed to create mission on board %s" % board_id)
        created_new_mission = True
        info("Created mission '%s' (missionId: %s) on board %s." % (title, mission_id, board_id))
    elif args.update_mission:
        update_input = {
            "missionId": mission_id,
            "boardId": board_id,
            "title": title,
            "shortDescription": short_description,
        }
        if profile_id:
            update_input["assignedAgentProfileId"] = profile_id
        graphql_request(
            settings["endpoint"],
            settings["api_key"],
            MUTATION_UPDATE_MISSION,
            {"input": update_input},
            bearer_token=pod_id_token,
            opener=opener,
        )
        info("Updated mission metadata for missionId %s." % mission_id)

    plan_id = args.plan_id or (saved_entry.get("plan_id") if saved_entry.get("mission_id") == mission_id else None)
    effective_invitation_id = args.invitation_id or (
        saved_entry.get("invitation_id") if saved_entry.get("mission_id") == mission_id and not plan_id else None
    )
    if plan_markdown and not args.skip_plan:
        if effective_invitation_id:
            p_data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_SUBMIT_MISSION_PLAN,
                {
                    "input": {
                        "missionId": mission_id,
                        "invitationId": effective_invitation_id,
                        "boardId": board_id,
                        "plan": plan_markdown,
                    }
                },
                bearer_token=pod_id_token,
                opener=opener,
            )
            plan_obj = p_data.get("assistprofile_submitMissionPlan") or {}
            plan_id = plan_obj.get("planId") or plan_id
            info("Submitted mission plan for invitation %s (planId: %s)." % (effective_invitation_id, plan_id))
        elif plan_id:
            upd_input = {
                "missionId": mission_id,
                "planId": plan_id,
                "boardId": board_id,
                "plan": plan_markdown,
            }
            if profile_id:
                upd_input["assignedAgentProfileId"] = profile_id
            p_data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_UPDATE_MISSION_PLAN,
                {"input": upd_input},
                bearer_token=pod_id_token,
                opener=opener,
            )
            plan_obj = p_data.get("assistprofile_updateMissionPlan") or {}
            plan_id = plan_obj.get("planId") or plan_id
            info("Updated mission plan (planId: %s)." % plan_id)
        else:
            create_plan_input = {
                "missionId": mission_id,
                "boardId": board_id,
                "plan": plan_markdown,
            }
            if profile_id:
                create_plan_input["assignedAgentProfileId"] = profile_id
            p_data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_CREATE_MISSION_PLAN,
                {"input": create_plan_input},
                bearer_token=pod_id_token,
                opener=opener,
            )
            plan_obj = p_data.get("assistprofile_createMissionPlan") or {}
            plan_id = plan_obj.get("planId")
            info("Created mission plan on board (planId: %s)." % plan_id)

    def save_link():
        entry = dict(saved_entry) if saved_entry.get("mission_id") == mission_id else {}
        entry.update({
            "mission_id": mission_id,
            "plan_id": plan_id or "",
            "board_id": board_id,
            "pod_id": pod_id,
            "title": title,
            "mission_dir": os.path.abspath(mission_dir),
            "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        missions_map[link_key] = entry
        cfg["missions"] = missions_map
        save_config_json(settings["config_file"], cfg)

    # Saved before the uploads so a retry after an upload failure reuses this mission and plan.
    save_link()
    total_steps = len(files_to_upload) + 3
    if plan_id:
        progress(1, total_steps, "Mission plan submitted")

    uploaded_files = []
    unchanged_files = []
    replaced_ids = []
    folder_info = None
    if files_to_upload and not args.skip_reports:
        aws_creds = resolve_aws_credentials(settings["creds"])
        timestamp_ms = int(time.time() * 1000)
        reports_input = []

        use_folder_hierarchy = missions_folder_hierarchy_enabled()
        if use_folder_hierarchy:
            subfolder_paths = [tuple(f.get("subfolders") or ()) for f in files_to_upload]
            folder_info = ensure_board_folder_hierarchy(
                settings,
                pod_id_token,
                board_id,
                mission_id,
                title,
                subfolder_paths=subfolder_paths,
                opener=opener,
            )

        hashes = {}
        for f in files_to_upload:
            rel_key = f.get("relPath") or f["fileName"]
            with open(f["path"], "rb") as fh:
                hashes[rel_key] = hashlib.sha256(fh.read()).hexdigest()

        existing_files = []
        if not created_new_mission:
            seen_existing_ids = set()
            for fid in dict.fromkeys((folder_info or {}).get("folder_map", {}).values()):
                for ef in fetch_files_by_board_and_folder(settings, pod_id_token, board_id, fid, opener=opener):
                    eid = ef.get("id")
                    if eid and eid not in seen_existing_ids:
                        seen_existing_ids.add(eid)
                        existing_files.append(ef)
            try:
                for ef in list_mission_files(settings, pod_id_token, board_id, mission_id, opener=opener):
                    eid = ef.get("id")
                    if eid and eid not in seen_existing_ids:
                        seen_existing_ids.add(eid)
                        existing_files.append(ef)
            except RuntimeError as exc:
                if not existing_files:
                    warn("could not list the mission's current files, uploading all: %s" % exc)

        to_upload, unchanged_files, to_delete = plan_file_sync(
            files_to_upload,
            existing_files,
            mission_id,
            hashes,
            replace=not args.keep_old,
            folder_map=(folder_info or {}).get("folder_map"),
        )
        for f in unchanged_files:
            info("Unchanged, skipped: %s" % (f.get("relPath") or f["fileName"]))

        explicit_bucket = getattr(args, "s3_bucket", None) or os.environ.get("S3_BUCKET_NAME")
        explicit_region = getattr(args, "s3_region", None) or os.environ.get("S3_REGION")
        pod_meta_refreshed = False

        def refresh_pod_meta():
            nonlocal pod_bucket, pod_region, pod_hostname, pod_meta_refreshed
            if pod_meta_refreshed:
                return
            pod_meta_refreshed = True
            main_token = ensure_main_token(settings, interactive=interactive, opener=opener)
            for p in fetch_my_pods(settings, main_token, opener=opener):
                if p.get("podId") == pod_id:
                    if p.get("bucketName"):
                        pod_bucket = p["bucketName"]
                        cfg["pod_bucket"] = pod_bucket
                    if p.get("region"):
                        pod_region = p["region"]
                        cfg["pod_region"] = pod_region
                    if p.get("hostname"):
                        pod_hostname = p["hostname"]
                        cfg["pod_hostname"] = pod_hostname
                    save_config_json(settings["config_file"], cfg)
                    break

        for item_idx, f in enumerate(to_upload):
            progress(item_idx + 2, total_steps, "Uploading %d/%d: %s" % (item_idx + 1, len(to_upload), f["fileName"]))
            sub_parts = f.get("subfolders") or []
            s3_sub = ("/".join(sub_parts) + "/") if sub_parts else ""
            s3_key = "%s/%s/missions/%s/%s%d-%s" % (
                settings["s3_prefix"],
                board_id,
                mission_id,
                s3_sub,
                timestamp_ms + item_idx,
                f["fileName"],
            )
            upload_bucket = explicit_bucket or pod_bucket or settings["s3_bucket"]
            upload_region = explicit_region or pod_region or settings["s3_region"]
            if args.skip_s3:
                host = "%s.s3.%s.amazonaws.com" % (upload_bucket, upload_region)
                s3_meta = {
                    "bucket": upload_bucket,
                    "key": s3_key,
                    "size": f["fileSize"],
                    "region": upload_region,
                    "s3_uri": "s3://%s/%s" % (upload_bucket, s3_key),
                    "url": "https://%s/%s" % (host, s3_key),
                }
            else:
                with open(f["path"], "rb") as fh:
                    body_bytes = fh.read()
                if not aws_creds and settings.get("edge_proxy"):
                    # Presigned upload through the edge proxy into the pod's own bucket and region.
                    if not pod_bucket or not pod_region:
                        refresh_pod_meta()
                    target_bucket = explicit_bucket or pod_bucket
                    target_region = explicit_region or pod_region or settings["s3_region"]
                    if not target_bucket:
                        fail("cannot upload %s: pod %s has no storage bucket" % (f["fileName"], pod_id))
                    try:
                        s3_meta = upload_bytes_via_edge(
                            settings, target_bucket, s3_key, body_bytes, f["fileType"],
                            opener=opener, region=target_region,
                        )
                    except RuntimeError as exc:
                        fail("failed to upload mission file: %s" % exc)
                    info("Uploaded %s -> %s" % (f.get("relPath") or f["fileName"], s3_meta["s3_uri"]))
                elif not aws_creds:
                    # Direct mode without AWS keys: upload through the pod web app instead.
                    if not pod_hostname:
                        refresh_pod_meta()
                    if not pod_hostname:
                        fail("cannot upload %s: pod %s has no hostname" % (f["fileName"], pod_id))
                    target_region = explicit_region or pod_region or settings["s3_region"]
                    try:
                        s3_meta = upload_bytes_via_pod(
                            pod_hostname, pod_id, board_id, f["fileName"], body_bytes, f["fileType"],
                            opener=opener, region=target_region,
                        )
                    except RuntimeError as exc:
                        fail("failed to upload mission file: %s" % exc)
                    info("Uploaded %s -> %s" % (f.get("relPath") or f["fileName"], s3_meta["s3_uri"]))
                else:
                    s3_meta = upload_bytes_to_s3(
                        upload_bucket,
                        upload_region,
                        s3_key,
                        body_bytes,
                        f["fileType"],
                        aws_creds,
                        metadata={"missionid": mission_id, "boardid": board_id},
                        opener=opener,
                    )
                    info("Uploaded %s -> %s" % (f.get("relPath") or f["fileName"], s3_meta["s3_uri"]))

            rel_key = f.get("relPath") or f["fileName"]
            reports_input.append({
                "fileName": f["fileName"],
                "subfolders": list(f.get("subfolders") or []),
                "relPath": rel_key,
                "fileType": f["fileType"],
                "fileSize": f["fileSize"],
                "url": s3_meta["url"],
                "s3Object": {
                    "bucket": s3_meta["bucket"],
                    "key": s3_meta["key"],
                    "size": s3_meta["size"],
                    "region": s3_meta["region"],
                    "s3_uri": s3_meta["s3_uri"],
                },
                "note": f["note"],
                "tags": f["tags"] + [mission_id, CLI_FILE_TAG, "sha256:%s" % hashes[rel_key]],
            })

        # Nothing changed means no upload and no registration, but stale copies are still cleaned up.
        registered_on_mission = not reports_input
        if reports_input and not use_folder_hierarchy:
            # Default: the mission's own board folder, as before the opt-in Missions/ tree.
            submit_input = {"missionId": mission_id, "boardId": board_id, "reports": [
                {k: v for k, v in r.items() if k not in ("subfolders", "relPath")} for r in reports_input]}
            if plan_id:
                submit_input["planId"] = plan_id
            try:
                rep_data = graphql_request(settings["endpoint"], settings["api_key"], MUTATION_SUBMIT_REPORTS,
                                           {"input": submit_input}, bearer_token=pod_id_token, opener=opener)
                rep_res = rep_data.get("assistprofile_submitReports") or {}
                if not rep_res.get("success"):
                    raise RuntimeError(rep_res.get("message") or "submitReports returned success=false")
            except RuntimeError as exc:
                hint = (" Set %s=1 to file it under Missions/<mission-name>/ instead." % MISSIONS_FOLDER_HIERARCHY_ENV
                        if "folder" in str(exc).lower() else "")
                fail("failed to register mission files on the mission: %s.%s" % (exc, hint))
            uploaded_files = rep_res.get("files") or []
            registered_on_mission = True
            info("Registered %d file(s) in the mission's board folder." % len(uploaded_files))
        elif reports_input:
            try:
                uploaded_files, folder_info = register_mission_files_in_filemanager(
                    settings,
                    pod_id_token,
                    board_id,
                    mission_id,
                    title,
                    reports_input,
                    folder_info=folder_info,
                    opener=opener,
                )
                registered_on_mission = True
                info(
                    "Registered %d file(s) in Board File Manager under %s/%s."
                    % (len(uploaded_files), folder_info.get("missions_folder_name") or "Missions", folder_info["mission_folder_name"])
                )
            except RuntimeError as exc:
                fail("failed to register mission files in Board File Manager: %s" % exc)

        # Old versions are removed only after the new ones are registered, so a failure never loses a file.
        if registered_on_mission:
            for file_id in to_delete:
                try:
                    data = graphql_request(
                        settings["endpoint"], settings["api_key"], MUTATION_DELETE_MISSION_FILE,
                        {"missionId": mission_id, "boardId": board_id, "fileId": file_id},
                        bearer_token=pod_id_token, opener=opener,
                    )
                    if data.get("assistprofile_deleteMissionFile"):
                        replaced_ids.append(file_id)
                    else:
                        warn("could not remove the previous version (file %s)" % file_id)
                except RuntimeError as exc:
                    warn("could not remove the previous version (file %s): %s" % (file_id, exc))
            if replaced_ids:
                info("Removed %d previous version(s) uploaded by this CLI." % len(replaced_ids))

    target_status = args.status
    if not target_status and os.path.exists(os.path.join(mission_dir, "mission-report.md")):
        target_status = "REVIEWING"
    pending_items = []
    if target_status == "REVIEWING":
        pending_items = pending_action_items(settings, pod_id_token, cfg, mission_id, opener=opener)
        if pending_items and not getattr(args, "allow_pending_actions", False):
            warn("mission not marked REVIEWING: %d action item(s) are not Done: %s" % (
                len(pending_items), "; ".join("%s [%s]" % (i["title"], i["status"]) for i in pending_items)))
            target_status = None
    status_set = None
    if target_status:
        try:
            graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_UPDATE_MISSION_STATUS,
                {"input": {"boardId": board_id, "missionId": mission_id, "status": target_status}},
                bearer_token=pod_id_token,
                opener=opener,
            )
            info("Updated mission status to %s." % target_status)
            status_set = target_status
        except Exception as exc:
            warn("could not update mission status to %s: %s" % (target_status, exc))

    save_link()

    result_summary = {
        "success": True,
        "pod_id": pod_id,
        "pod_name": pod.get("podName") or "",
        "board_id": board_id,
        "board_name": board.get("name") or "",
        "mission_id": mission_id,
        "created_new_mission": created_new_mission,
        "plan_id": plan_id or "",
        "missions_folder_id": (folder_info or {}).get("missions_folder_id") or "",
        "mission_folder_id": (folder_info or {}).get("mission_folder_id") or "",
        "mission_folder_name": (folder_info or {}).get("mission_folder_name") or "",
        "files_submitted": [f.get("fileName") for f in uploaded_files],
        "files_unchanged": [f.get("relPath") or f["fileName"] for f in unchanged_files],
        "previous_versions_removed": len(replaced_ids),
        "status": status_set,
        "pending_action_items": pending_items,
    }
    if getattr(args, "json", False):
        info(json.dumps(result_summary, indent=2))
    else:
        info("\n=== Mission Submission Summary ===")
        info("  Pod          : %s (%s)" % (result_summary["pod_name"] or pod_id, pod_id))
        info("  Board        : %s (%s)" % (result_summary["board_name"] or board_id, board_id))
        info("  Mission ID   : %s (%s)" % (mission_id, title))
        info("  Plan ID      : %s" % (plan_id or "none"))
        if result_summary["mission_folder_name"]:
            root_label = (folder_info or {}).get("missions_folder_name") or "Missions"
            info("  Folder       : %s/%s" % (root_label, result_summary["mission_folder_name"]))
        else:
            info("  Folder       : the mission's own board folder")
        info("  Files        : %s" % (", ".join(result_summary["files_submitted"]) or "none"))
        if unchanged_files:
            info("  Unchanged    : %s" % ", ".join(result_summary["files_unchanged"]))
    return 0


def cmd_progress(args, opener=None):
    """Post a live status change and/or a progress comment to a mission already linked to a board."""
    from .operations import MUTATION_CREATE_MISSION_COMMENT
    from .operations import MUTATION_UPDATE_MISSION_STATUS
    from .common import fail
    from .api import graphql_request
    from .common import info
    from .documents import parse_mission_metadata
    from .auth import resolve_settings
    if not args.status and not args.comment:
        fail("pass --status, --comment, or both")
    settings = resolve_settings(args.credentials_file, args.config, args)
    interactive = not getattr(args, "no_input", False) and sys.stdin.isatty()
    cfg = settings["cfg"]
    missions_map = cfg.get("missions") if isinstance(cfg.get("missions"), dict) else {}

    entry = {}
    if args.mission_dir:
        if not os.path.isdir(args.mission_dir):
            fail("--mission-dir %s does not exist or is not a directory" % args.mission_dir)
        _key, entry = find_linked_mission(missions_map, args.mission_dir, parse_mission_metadata(args.mission_dir)["slug"])
    mission_id = args.mission_id or entry.get("mission_id")
    board_id = args.board or entry.get("board_id") or cfg.get("board_id")
    if not mission_id:
        fail("this mission is not on a board yet. Run `submit --mission-dir <dir>` first, or pass --mission-id.")
    if not board_id:
        fail("no board selected. Pass --board <boardId> or run `select`.")

    _pod, pod_id_token, _profile = _resolve_pod_token_and_profile(
        settings, pod_arg=args.pod or entry.get("pod_id"), interactive=interactive, opener=opener
    )
    result = {"mission_id": mission_id, "board_id": board_id, "status": "", "comment_id": ""}
    if args.status:
        graphql_request(
            settings["endpoint"], settings["api_key"], MUTATION_UPDATE_MISSION_STATUS,
            {"input": {"boardId": board_id, "missionId": mission_id, "status": args.status}},
            bearer_token=pod_id_token, opener=opener,
        )
        result["status"] = args.status
    if args.comment:
        data = graphql_request(
            settings["endpoint"], settings["api_key"], MUTATION_CREATE_MISSION_COMMENT,
            {"input": {"missionId": mission_id, "boardId": board_id, "text": args.comment}},
            bearer_token=pod_id_token, opener=opener,
        )
        result["comment_id"] = (data.get("assistprofile_createMissionComment") or {}).get("commentId") or ""
    if getattr(args, "json", False):
        info(json.dumps(result, indent=2))
    else:
        if result["status"]:
            info("Mission %s status: %s" % (mission_id, result["status"]))
        if args.comment:
            info("Posted progress comment on mission %s." % mission_id)
    return 0


def _add_common_flags(parser, is_subparser=False):
    sup = argparse.SUPPRESS if is_subparser else None
    cfg_default = argparse.SUPPRESS if is_subparser else ".actionboard/config.json"
    parser.add_argument("--credentials-file", default=sup, help="path to credentials.json (default: ~/.actionboard/credentials.json)")
    parser.add_argument("--config", default=cfg_default, help="project config path (default: .actionboard/config.json)")
    parser.add_argument("--region", default=sup, help="ActionBoard region: bd (asia/ap-southeast-1) or us (usa/us-east-1)")
    parser.add_argument("--endpoint", default=sup, help="override AppSync GraphQL endpoint URL")
    parser.add_argument("--api-key", default=sup, help="override AppSync API key")
    parser.add_argument("--s3-region", default=sup, help="override S3 region (default: ap-southeast-1)")
    parser.add_argument("--s3-bucket", default=sup, help="override S3 bucket (default: actionboard-kb-agent)")
    parser.add_argument("--s3-prefix", default=sup, help="override S3 key prefix (default: PremiumBoardKB/Boards/Investor+Boards)")


def _add_mission_filter_flags(parser):
    from .operations import MISSION_FILTER_STATUSES
    parser.add_argument("--mission-status", action="append", choices=MISSION_FILTER_STATUSES,
                        help="only missions in this status (repeatable)")
    parser.add_argument("--search", help="search mission titles")
    parser.add_argument("--start-from", help="missions starting at or after this AWSDateTime")
    parser.add_argument("--start-to", help="missions starting at or before this AWSDateTime")
    parser.add_argument("--sort-field", choices=("CREATED_AT", "START_DATE", "END_DATE", "TITLE", "STATUS"))
    parser.add_argument("--sort-order", choices=("ASC", "DESC"))


def build_parser():
    from .common import SIGNUP_REGION_CHOICES
    from .operations import MISSION_STATUSES
    from .operations import SYNC_MODES
    p = argparse.ArgumentParser(
        prog="actionboard-cli",
        description="Submit ActionBoard mission brief, plan, and report from the CLI.",
    )
    _add_common_flags(p, is_subparser=False)

    common_sub = argparse.ArgumentParser(add_help=False)
    _add_common_flags(common_sub, is_subparser=True)

    sub = p.add_subparsers(dest="subcommand", required=True)

    sp_cfg = sub.add_parser("configure", parents=[common_sub], help="save AppSync and S3 settings to ~/.actionboard/credentials.json")
    sp_cfg.add_argument("--from-env-file", help="import settings from an env/markdown file")
    sp_cfg.add_argument("--edge-proxy-url", help="route all calls through this edge proxy (no API key needed); pass \"\" to go back to direct mode")
    sp_cfg.add_argument("--login-url", help="branded CLI sign-in page, e.g. https://cli.actionboard.com.bd; pass \"\" to use the Cognito page")
    sp_cfg.add_argument("--cognito-domain", help="Cognito domain URL")
    sp_cfg.add_argument("--cognito-client-id", help="Cognito client ID")
    sp_cfg.add_argument("--aws-access-key-id", help="AWS access key ID for S3 upload")
    sp_cfg.add_argument("--aws-secret-access-key", help="AWS secret access key for S3 upload")
    sp_cfg.add_argument("--aws-session-token", help="AWS session token (optional)")

    sp_login = sub.add_parser("login", parents=[common_sub], help="authenticate with ActionBoard and cache tokens")
    sp_login.add_argument("--email", help="ActionBoard account email")
    sp_login.add_argument("--password", help="sign in with a password instead of the browser (prefer ACTIONBOARD_PASSWORD; flags show in shell history)")
    sp_login.add_argument("--browser", action="store_true", help="sign in through the browser (the default unless a password is given)")
    sp_login.add_argument("--provider", choices=["Google", "LinkedIn"], help="go straight to this sign-in provider in the browser")
    sp_login.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    sp_login.add_argument("--timeout", type=int, default=300, help="seconds to wait for the browser sign-in (default: 300)")

    sp_signup = sub.add_parser("signup", parents=[common_sub], help="create an ActionBoard account in the browser, then sign in")
    sp_signup.add_argument("--region", help="region to sign up in: %s" % ", ".join(SIGNUP_REGION_CHOICES))
    sp_signup.add_argument("--no-input", action="store_true", help="do not prompt; open the sign-up page and stop")
    sp_signup.add_argument("--json", action="store_true", help="output JSON")

    sub.add_parser("logout", parents=[common_sub], help="remove stored tokens from the keychain and credentials file")

    sp_status = sub.add_parser("status", parents=[common_sub], help="show current auth, S3, and Pod/Board selection status")
    sp_status.add_argument("--json", action="store_true", help="output JSON")

    sp_pods = sub.add_parser("pods", parents=[common_sub], help="list pods the authenticated user belongs to")
    sp_pods.add_argument("--no-input", action="store_true", help="do not prompt interactively")
    sp_pods.add_argument("--json", action="store_true", help="output JSON")

    sp_boards = sub.add_parser("boards", parents=[common_sub], help="list boards in a pod")
    sp_boards.add_argument("--pod", help="pod ID, slug, or name")
    sp_boards.add_argument("--search", help="filter boards by search term")
    sp_boards.add_argument("--no-input", action="store_true", help="do not prompt interactively")
    sp_boards.add_argument("--json", action="store_true", help="output JSON")

    sp_missions = sub.add_parser("missions", parents=[common_sub], help="list or delete missions on a board")
    sp_missions.add_argument("--pod", help="pod ID")
    sp_missions.add_argument("--board", help="board ID")
    sp_missions.add_argument("--delete", metavar="MISSION_ID", help="delete a mission by ID")
    sp_missions.add_argument("--no-input", action="store_true", help="do not prompt interactively")
    sp_missions.add_argument("--json", action="store_true", help="output JSON")

    sp_assigned = sub.add_parser("assigned", parents=[common_sub], help="list missions and invitations assigned to you")
    sp_assigned.add_argument("--pod", help="pod ID, slug, or name")
    sp_assigned.add_argument("--board", help="filter by board ID")
    sp_assigned.add_argument("--invitation-status", choices=["PENDING", "ACCEPTED", "DECLINED", "EXPIRED"],
                             help="filter invitations by status")
    sp_assigned.add_argument("--no-input", action="store_true", help="do not prompt interactively")
    sp_assigned.add_argument("--json", action="store_true", help="output JSON")
    _add_mission_filter_flags(sp_assigned)

    sp_fetch = sub.add_parser("fetch", parents=[common_sub], help="fetch an assigned mission's brief and plan to start work")
    sp_fetch.add_argument("--pod", help="pod ID, slug, or name")
    sp_fetch.add_argument("--board", help="board ID")
    sp_fetch.add_argument("--mission-id", help="missionId to fetch (auto-selects assigned mission if omitted)")
    sp_fetch.add_argument("--invitation-id", help="invitationId to fetch")
    sp_fetch.add_argument("--plan-id", help="specific planId to fetch")
    sp_fetch.add_argument("--out-dir", help="local directory to write mission-brief.md and mission-plan.md")
    sp_fetch.add_argument("--accept", action="store_true", help="accept a PENDING mission invitation when fetching")
    sp_fetch.add_argument("--start", action="store_true", help="update mission status to IN_PROGRESS after fetching")
    sp_fetch.add_argument("--no-input", action="store_true", help="fail or auto-pick first assigned mission instead of prompting")
    sp_fetch.add_argument("--json", action="store_true", help="output JSON summary")
    _add_mission_filter_flags(sp_fetch)

    sp_select = sub.add_parser("select", parents=[common_sub], help="interactively select default Pod and Board for this project")
    sp_select.add_argument("--pod", help="pod ID, slug, or name")
    sp_select.add_argument("--board", help="board ID or name")
    sp_select.add_argument("--sync", choices=SYNC_MODES,
                           help="mission board sync: ask (default) asks once per mission, auto syncs without asking, off never syncs")

    sp_progress = sub.add_parser("progress", parents=[common_sub], help="post a status change or progress comment to a linked mission")
    sp_progress.add_argument("--mission-dir", help="local mission folder that was submitted or fetched before")
    sp_progress.add_argument("--mission-id", help="missionId (instead of --mission-dir)")
    sp_progress.add_argument("--pod", help="pod ID")
    sp_progress.add_argument("--board", help="board ID")
    sp_progress.add_argument("--status", choices=MISSION_STATUSES,
                             help="new mission status")
    sp_progress.add_argument("--comment", help="progress comment text to post on the mission")
    sp_progress.add_argument("--no-input", action="store_true", help="do not prompt interactively")
    sp_progress.add_argument("--json", action="store_true", help="output JSON")

    sp_submit = sub.add_parser("submit", parents=[common_sub], help="submit mission brief, plan, and report to a board")
    sp_submit.add_argument("--mission-dir", help="path to mission folder (auto-detected if omitted)")
    sp_submit.add_argument("--pod", help="target pod ID, slug, or name")
    sp_submit.add_argument("--board", help="target board ID or name")
    sp_submit.add_argument("--mission-id", help="existing missionId on the board (creates or matches by title if omitted)")
    sp_submit.add_argument("--plan-id", help="existing planId to update")
    sp_submit.add_argument("--invitation-id", help="submit against a mission invitationId")
    sp_submit.add_argument("--assigned-agent", help="assignedAgentProfileId (defaults to logged-in user's profileId)")
    sp_submit.add_argument("--title", help="override mission title")
    sp_submit.add_argument("--description", help="override mission shortDescription")
    sp_submit.add_argument("--phase", "--milestone", dest="phase",
                           help="optional phase or milestone subfolder name inside the mission folder")
    sp_submit.add_argument("--status", choices=MISSION_STATUSES,
                           help="explicit mission status to set (default with mission-report.md: REVIEWING)")
    sp_submit.add_argument("--allow-pending-actions", action="store_true",
                           help="mark REVIEWING even when the linked ActionList still has items that are not Done")
    sp_submit.add_argument("--create-mission", action="store_true", help="always create a new mission on the board")
    sp_submit.add_argument("--update-mission", action="store_true", help="update existing mission title/shortDescription")
    sp_submit.add_argument("--skip-plan", action="store_true", help="skip submitting mission plan markdown")
    sp_submit.add_argument("--skip-reports", action="store_true", help="skip uploading mission report files")
    sp_submit.add_argument("--skip-s3", action="store_true", help="register report metadata in AppSync without S3 PUT")
    sp_submit.add_argument("--keep-old", action="store_true",
                           help="keep previous versions of changed files instead of replacing them")
    sp_submit.add_argument("--dry-run", action="store_true", help="validate local files and print what would be submitted")
    sp_submit.add_argument("--no-input", action="store_true", help="fail instead of prompting interactively")
    sp_submit.add_argument("--json", action="store_true", help="output JSON summary")

    from .pod_commands import register as register_pod_commands
    register_pod_commands(sub, common_sub)

    return p


def main(argv=None, opener=None):
    from .common import fail
    parser = build_parser()
    args = parser.parse_args(argv)
    dispatch = {
        "configure": lambda: cmd_configure(args),
        "login": lambda: cmd_login(args, opener=opener),
        "signup": lambda: cmd_signup(args, opener=opener),
        "logout": lambda: cmd_logout(args),
        "status": lambda: cmd_status(args, opener=opener),
        "pods": lambda: cmd_pods(args, opener=opener),
        "boards": lambda: cmd_boards(args, opener=opener),
        "missions": lambda: cmd_missions(args, opener=opener),
        "assigned": lambda: cmd_assigned(args, opener=opener),
        "fetch": lambda: cmd_fetch(args, opener=opener),
        "select": lambda: cmd_select(args, opener=opener),
        "submit": lambda: cmd_submit(args, opener=opener),
        "progress": lambda: cmd_progress(args, opener=opener),
    }
    from .pod_commands import HANDLERS as pod_handlers
    from .pod_commands import run as run_pod_command
    for _name, _handler in pod_handlers.items():
        dispatch[_name] = lambda _h=_handler: run_pod_command(_h, args, opener=opener)
    try:
        return dispatch[args.subcommand]()
    except RuntimeError as exc:
        # AppSync GraphQL errors: report the server's message instead of a traceback.
        fail("%s failed: %s" % (args.subcommand, exc))


