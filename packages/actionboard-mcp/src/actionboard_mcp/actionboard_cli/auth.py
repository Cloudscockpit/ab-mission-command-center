"""ActionBoard CLI: auth."""
import base64
import configparser
import json
import os
import re
import sys
import time

def decode_jwt_payload(token):
    if not token or not isinstance(token, str):
        return {}
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload = parts[1]
    pad = "=" * ((4 - len(payload) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode((payload + pad).encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def token_is_valid(token, skew_seconds=60):
    if not token:
        return False
    claims = decode_jwt_payload(token)
    exp = claims.get("exp")
    if isinstance(exp, (int, float)):
        return time.time() + skew_seconds < exp
    return True


def _origin_of(url):
    """(scheme, host, port, path) of a URL with defaults filled in, or None when it cannot be read."""
    import urllib.parse
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host = (parts.hostname or "").lower()
        if not host:
            return None
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        return (parts.scheme.lower(), host, port, parts.path.rstrip("/"))
    except ValueError:
        return None


def _resolve_edge_backend(cfg, creds):
    """Pick the AWS edge backend and auth mode; returns ("", "") when neither is set (the unchanged edge).

    ACTIONBOARD_EDGE_BACKEND (or ACTIONBOARD_EDGE_REGION, a site code from EDGE_BACKENDS) wins, then
    `edge_backend` in config.json, then the credentials file. The config.json key is a project file, so it is
    honoured only for a host the user already trusts in the credentials file; `edge_auth` in config.json follows
    the same rule. The mode defaults to `cognito`.
    """
    from .common import EDGE_AUTH_MODES
    from .common import edge_backend_for_region
    from .common import fail
    from .common import normalize_https_base
    from .common import warn
    env_backend = (os.environ.get("ACTIONBOARD_EDGE_BACKEND") or "").strip()
    env_region = (os.environ.get("ACTIONBOARD_EDGE_REGION") or "").strip()
    if env_region:
        if env_backend:
            fail("ACTIONBOARD_EDGE_BACKEND and ACTIONBOARD_EDGE_REGION are both set. Unset one of them.")
        try:
            env_backend = edge_backend_for_region(env_region)
        except ValueError as exc:
            fail("ACTIONBOARD_EDGE_REGION: %s" % exc)
    env_auth = (os.environ.get("ACTIONBOARD_EDGE_AUTH") or "").strip().lower()
    cred_backend = (creds.get("edge_backend") or "").strip()
    cfg_backend = (cfg.get("edge_backend") or "").strip() if isinstance(cfg.get("edge_backend"), str) else ""
    cfg_auth = (cfg.get("edge_auth") or "").strip().lower() if isinstance(cfg.get("edge_auth"), str) else ""

    trusted_origin = _origin_of(cred_backend)
    cfg_trusted = bool(cfg_backend and trusted_origin and _origin_of(cfg_backend) == trusted_origin)
    if cfg_backend and not cfg_trusted:
        warn("ignoring edge_backend in the project config: it is not the scheme, host, port and path saved in "
             "your credentials file.")

    raw = env_backend or (cfg_backend if cfg_trusted else "") or cred_backend
    if not raw:
        if env_auth:
            fail("ACTIONBOARD_EDGE_AUTH is set but ACTIONBOARD_EDGE_BACKEND is not. Set the backend URL "
                 "(or ACTIONBOARD_EDGE_REGION) too.")
        return "", ""
    if os.environ.get("ACTIONBOARD_EDGE_PROXY_URL", "").strip():
        fail("ACTIONBOARD_EDGE_BACKEND (or edge_backend) and ACTIONBOARD_EDGE_PROXY_URL are both set. "
             "Unset one of them.")
    backend = normalize_https_base(raw)
    if not backend:
        fail("the edge backend must be an https:// URL with a host (no user info, query or fragment).")

    backend_trusted = bool(env_backend) or cfg_trusted or bool(cred_backend)
    mode = env_auth or (cfg_auth if cfg_trusted else "") or (creds.get("edge_auth") or "").strip().lower() or "cognito"
    if cfg_auth and not (cfg_trusted or env_auth) and backend_trusted:
        warn("ignoring edge_auth in the project config: its edge_backend is not trusted in your credentials file.")
    if mode not in EDGE_AUTH_MODES:
        fail("unknown edge auth mode %r; choose one of: %s." % (mode, ", ".join(EDGE_AUTH_MODES)))
    return backend, mode


def resolve_settings(cred_path=None, config_path=".actionboard/config.json", args=None):
    from .common import DEFAULT_COGNITO_CLIENT_ID
    from .common import DEFAULT_COGNITO_DOMAIN
    from .common import DEFAULT_EDGE_PROXY_URL
    from .common import DEFAULT_CLI_LOGIN_URL
    from .common import DEFAULT_OAUTH_CALLBACK_URL
    from .common import DEFAULT_S3_BUCKET
    from .common import DEFAULT_S3_PREFIX
    from .common import DEFAULT_S3_REGION
    from .common import _EDGE_CONTEXT
    from .common import default_credentials_path
    from .common import load_credentials
    from .common import load_json_file
    cred_file = cred_path or default_credentials_path()
    creds = {}
    if not cred_path:
        home_cred = os.path.join(os.path.expanduser("~"), ".actionboard", "credentials.json")
        local_cred = os.path.abspath(os.path.join(".actionboard", "credentials.json"))
        for candidate in (home_cred, local_cred):
            for k, v in load_credentials(candidate).items():
                if v not in (None, "", {}):
                    creds[k] = v
    else:
        creds = load_credentials(cred_file)
    cfg = load_json_file(config_path)

    endpoint = (
        getattr(args, "endpoint", None)
        or os.environ.get("APPSYNC_GRAPHQL_ENDPOINT")
        or os.environ.get("APPSYNC_URL")
        or cfg.get("appsync_endpoint")
        or creds.get("appsync_endpoint")
    )
    api_key = (
        getattr(args, "api_key", None)
        or os.environ.get("APPSYNC_API_KEY")
        or creds.get("appsync_api_key")
    )
    explicit_edge = os.environ.get("ACTIONBOARD_EDGE_PROXY_URL") or creds.get("edge_proxy_url")
    edge_proxy = ""
    edge_backend, edge_auth = _resolve_edge_backend(cfg, creds)
    if edge_backend:
        # The AWS edge backend replaces the proxy and never uses an AppSync API key.
        edge_proxy = edge_backend
        endpoint = edge_proxy + "/graphql"
        api_key = None
    elif getattr(args, "api_key", None) is None and (explicit_edge or not api_key):
        # No API key needed: route through the edge proxy. A configured API key keeps the old direct mode.
        edge_proxy = (explicit_edge or DEFAULT_EDGE_PROXY_URL).strip().rstrip("/")
        endpoint = edge_proxy + "/graphql"
        api_key = None

    s3_region = (
        getattr(args, "s3_region", None)
        or os.environ.get("S3_REGION")
        or cfg.get("pod_region")
        or cfg.get("s3_region")
        or creds.get("s3_region")
        or DEFAULT_S3_REGION
    )
    s3_bucket = (
        getattr(args, "s3_bucket", None)
        or os.environ.get("S3_BUCKET_NAME")
        or cfg.get("pod_bucket")
        or cfg.get("s3_bucket")
        or creds.get("s3_bucket")
        or DEFAULT_S3_BUCKET
    )
    s3_prefix = (
        getattr(args, "s3_prefix", None)
        or os.environ.get("S3_PREFIX")
        or cfg.get("s3_prefix")
        or creds.get("s3_prefix")
        or DEFAULT_S3_PREFIX
    ).strip("/")

    settings = {
        "cred_file": cred_file,
        "creds": creds,
        "config_file": config_path,
        "cfg": cfg,
        "endpoint": endpoint,
        "api_key": api_key,
        "edge_proxy": edge_proxy,
        "edge_backend": edge_backend,
        "edge_auth": edge_auth,
        "s3_region": s3_region,
        "s3_bucket": s3_bucket,
        "s3_prefix": s3_prefix,
        "cognito_domain": (
            os.environ.get("COGNITO_DOMAIN")
            or creds.get("cognito_domain")
            or DEFAULT_COGNITO_DOMAIN
        ),
        "cognito_client_id": (
            os.environ.get("COGNITO_CLIENT_ID")
            or creds.get("cognito_client_id")
            or DEFAULT_COGNITO_CLIENT_ID
        ),
        "oauth_callback_url": (
            os.environ.get("COGNITO_REDIRECT_URI")
            or creds.get("cognito_redirect_uri")
            or DEFAULT_OAUTH_CALLBACK_URL
        ),
        "cli_login_url": (
            os.environ.get("ACTIONBOARD_LOGIN_URL")
            or creds.get("cli_login_url")
            or DEFAULT_CLI_LOGIN_URL
        ).strip().rstrip("/"),
    }
    _EDGE_CONTEXT["settings"] = settings
    return settings


def resolve_aws_credentials(creds):
    access_key = os.environ.get("AWS_ACCESS_KEY_ID") or creds.get("aws_access_key_id")
    secret_key = os.environ.get("AWS_SECRET_ACCESS_KEY") or creds.get("aws_secret_access_key")
    session_token = os.environ.get("AWS_SESSION_TOKEN") or creds.get("aws_session_token")
    if access_key and secret_key:
        return {
            "access_key": access_key.strip(),
            "secret_key": secret_key.strip(),
            "session_token": session_token.strip() if session_token else None,
        }

    # Read the shared credentials file only when the user points at it: an unrelated
    # ~/.aws [default] profile must not move uploads off the edge proxy or the Pod route.
    shared_file = os.environ.get("AWS_SHARED_CREDENTIALS_FILE")
    profile = os.environ.get("AWS_PROFILE") or os.environ.get("AWS_DEFAULT_PROFILE")
    if not (shared_file or profile):
        return None
    aws_cred_path = os.path.expanduser(shared_file or "~/.aws/credentials")
    profile = profile or "default"
    if os.path.exists(aws_cred_path):
        cp = configparser.ConfigParser()
        try:
            cp.read(aws_cred_path, encoding="utf-8")
            if cp.has_section(profile):
                ak = cp.get(profile, "aws_access_key_id", fallback="").strip()
                sk = cp.get(profile, "aws_secret_access_key", fallback="").strip()
                st = cp.get(profile, "aws_session_token", fallback="").strip() or None
                if ak and sk:
                    return {"access_key": ak, "secret_key": sk, "session_token": st}
        except Exception:
            pass
    return None


def login_with_credentials(settings, email, password, opener=None):
    from .operations import MUTATION_LOGIN
    from .common import fail
    from .api import graphql_request
    data = graphql_request(
        settings["endpoint"],
        settings["api_key"],
        MUTATION_LOGIN,
        {"input": {"email": email, "password": password}},
        opener=opener,
    )
    res = data.get("auth_login") or {}
    if not res.get("success"):
        fail("login failed: %s" % (res.get("message") or "unknown error"))
    return store_auth_result(settings, res, email_hint=email, opener=opener)


def _login_listeners(ports):
    """Bind the callback listener on 127.0.0.1 and ::1 for the first free port.

    The browser may resolve localhost to either address, so both are bound on the same port; a port is
    only used when nothing else holds it on either address.
    """
    import errno
    import http.server
    import socket

    class V4(http.server.HTTPServer):
        allow_reuse_address = False  # never share a port another server already listens on

    class V6(V4):
        address_family = socket.AF_INET6

    for port in ports:
        servers = []
        try:
            servers.append(V4(("127.0.0.1", port), None))
            port = servers[0].server_address[1]
            try:
                servers.append(V6(("::1", port), None))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    raise
            return port, servers
        except OSError:
            for server in servers:
                server.server_close()
    return None, []


def login_with_browser(settings, provider=None, open_browser=True, timeout=300, ports=None, opener=None):
    """Sign in through the ActionBoard hosted login page and return the stored credentials.

    With a branded sign-in page configured (`cli_login_url`), that page is opened: it returns a sealed
    `cli-code` bound to this login's PKCE challenge, redeemed at the page's /api/cli/exchange with the
    verifier. Its social buttons, `--provider`, and the no-page fallback use the hosted login and OAuth
    callback Lambda the web and mobile apps use, which return an `authorization-code` that
    auth_exchangeSocialSessionKey turns into tokens. Either way the password never passes through the CLI.
    """
    import hashlib
    import base64
    import html
    import http.server
    import secrets
    import threading
    import urllib.parse
    import webbrowser
    from .common import BROWSER_LOGIN_PORTS
    from .common import fail
    from .common import info
    from .api import graphql_request
    from .operations import MUTATION_EXCHANGE_SOCIAL_SESSION_KEY

    edge_login = (settings.get("edge_auth") == "cognito" and bool(settings.get("edge_backend")))
    port, servers = _login_listeners(ports or BROWSER_LOGIN_PORTS)
    if not servers:
        fail("browser login needs a free localhost port (%s). Close the app using it, or run "
             "`actionboard-cli login --email <email>` to sign in with a password."
             % ", ".join(str(p) for p in (ports or BROWSER_LOGIN_PORTS)))

    nonce = secrets.token_urlsafe(24)
    done = threading.Event()
    result = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            if url.path != "/actionboard-cli/callback":
                self._reply(404, "Not found.")
                return
            got_nonce = query.get("nonce", [""])[0] or (query.get("state", [""])[0] if edge_login else "")
            if not secrets.compare_digest(got_nonce, nonce):
                # Not this login attempt (stale tab or a forged link); keep waiting for the real one.
                self._reply(400, "This sign-in link does not belong to the running ActionBoard CLI login. Start the login again.")
                return
            if not done.is_set():
                result["key"] = query.get("authorization-code", [""])[0]
                result["cli_code"] = query.get("cli-code", [""])[0] or (query.get("code", [""])[0] if edge_login else "")
                result["error"] = query.get("error", [""])[0]
                done.set()
            if result.get("key") or result.get("cli_code"):
                self._reply(200, "Signed in to ActionBoard. You can close this tab and return to the terminal.")
            else:
                self._reply(400, "ActionBoard sign-in failed (%s). Return to the terminal." % (result.get("error") or "no code"))

        def _reply(self, status, text):
            body = ("<!doctype html><meta charset=utf-8><title>ActionBoard CLI</title><p>%s</p>" % html.escape(text)).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return_url = "http://localhost:%d/actionboard-cli/callback?%s" % (port, urllib.parse.urlencode({"nonce": nonce}))
    # The Lambda reads `state` as base64url (no padding), like the mobile app sends it.
    state = base64.urlsafe_b64encode(return_url.encode("utf-8")).decode("ascii").rstrip("=")
    params = {
        "response_type": "code",
        "client_id": settings["cognito_client_id"],
        "redirect_uri": settings["oauth_callback_url"],
        "scope": "openid email profile aws.cognito.signin.user.admin",
        "state": state,
    }
    if provider:
        params["identity_provider"] = provider
    auth_url = settings["cognito_domain"].rstrip("/") + "/oauth2/authorize?" + urllib.parse.urlencode(params)

    # PKCE: the branded page binds its one-time code to this challenge; only this process knows the verifier.
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    login_url = settings.get("cli_login_url") or ""
    if edge_login:
        # The edge backend's own login: the page takes the PKCE challenge, the nonce as `state` and the
        # localhost port, and redirects back with a one-time code redeemed at <backend>/auth/exchange.
        login_url = settings["edge_backend"]
        auth_url = login_url + "/auth/login?" + urllib.parse.urlencode(
            {"code_challenge": challenge, "state": nonce, "port": port, "intent": "signin"})
    elif login_url and not provider:
        auth_url = login_url + "/cli?" + urllib.parse.urlencode({"port": port, "nonce": nonce, "challenge": challenge})

    threads = []
    for server in servers:
        server.RequestHandlerClass = Handler
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        thread.start()
        threads.append(thread)
    try:
        info("Sign in to ActionBoard in your browser. If it does not open, visit:\n  %s" % auth_url)
        if open_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass
        info("Waiting for sign-in (up to %d seconds)..." % timeout)
        if not done.wait(timeout):
            fail("browser login timed out after %d seconds. Run `actionboard-cli login` again." % timeout)
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()

    if result.get("cli_code"):
        if not login_url:
            fail("browser login failed: received a sign-in page code but no sign-in page is configured")
        if edge_login:
            res = _redeem_cli_code(login_url, result["cli_code"], verifier, opener=opener, path="/auth/exchange")
        else:
            res = _redeem_cli_code(login_url, result["cli_code"], verifier, opener=opener)
        if not res.get("success"):
            fail("browser login failed: %s" % (res.get("message") or "the sign-in code was rejected or expired"))
        return store_auth_result(settings, res, opener=opener)
    if not result.get("key"):
        fail("browser login failed: %s" % (result.get("error") or "no authorization code returned"))
    data = graphql_request(
        settings["endpoint"],
        settings["api_key"],
        MUTATION_EXCHANGE_SOCIAL_SESSION_KEY,
        {"key": result["key"]},
        opener=opener,
    )
    res = data.get("auth_exchangeSocialSessionKey") or {}
    if not res.get("success"):
        fail("browser login failed: %s" % (res.get("message") or "the sign-in key was rejected or expired"))
    return store_auth_result(settings, res, opener=opener)


def _redeem_cli_code(login_url, code, verifier, opener=None, path="/api/cli/exchange"):
    """POST the one-time code and PKCE verifier to the sign-in page; returns an auth_login-shaped dict."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        login_url + path,
        data=json.dumps({"code": code, "verifier": verifier}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "ActionBoard-CLI/1.2"},
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
    except (urllib.error.URLError, OSError) as exc:
        return {"success": False, "message": "sign-in page unreachable: %s" % getattr(exc, "reason", exc)}
    try:
        res = json.loads(raw)
    except ValueError:
        return {"success": False, "message": "sign-in page returned an unexpected response"}
    if not isinstance(res, dict):
        return {"success": False, "message": "unexpected response"}
    if path == "/auth/exchange" and isinstance(res.get("tokens"), dict) and "data" not in res:
        # The edge backend returns {tokens, user}; store_auth_result reads an auth_login-shaped envelope.
        return {"success": True, "data": {"tokens": res["tokens"], "user": res.get("user") or {}}}
    return res


def store_auth_result(settings, res, email_hint=None, opener=None):
    """Save the tokens from an auth_login or auth_exchangeSocialSessionKey response."""
    from .operations import QUERY_ME
    from .common import fail
    from .api import graphql_request
    from .common import save_credentials

    payload = res.get("data") or {}
    tokens = payload.get("tokens") or {}
    user = payload.get("user") or {}
    access_token = tokens.get("accessToken")
    id_token = tokens.get("idToken")
    if not access_token:
        fail("login response did not include an accessToken")

    profile_id = user.get("profileId")
    if not profile_id and id_token:
        claims = decode_jwt_payload(id_token)
        profile_id = claims.get("custom:profileId")

    if not profile_id:
        try:
            me_data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                QUERY_ME,
                bearer_token=access_token,
                opener=opener,
            )
            me_user = ((me_data.get("auth_me") or {}).get("data") or {}).get("user") or {}
            profile_id = me_user.get("profileId") or profile_id
        except Exception:
            pass

    creds = dict(settings["creds"])
    if not settings.get("edge_proxy"):
        creds["appsync_endpoint"] = settings["endpoint"]
        creds["appsync_api_key"] = settings["api_key"]
    creds["s3_region"] = settings["s3_region"]
    creds["s3_bucket"] = settings["s3_bucket"]
    creds["s3_prefix"] = settings["s3_prefix"]
    id_claims = decode_jwt_payload(id_token)
    creds["email"] = user.get("email") or id_claims.get("email") or email_hint or ""
    creds["user_id"] = user.get("userId") or id_claims.get("sub") or ""
    creds["profile_id"] = profile_id or ""
    creds["name"] = user.get("name") or ""
    creds["access_token"] = access_token
    creds["id_token"] = id_token or ""
    if tokens.get("refreshToken"):
        creds["refresh_token"] = tokens["refreshToken"]
    expires_in = tokens.get("expiresIn") or 3600
    creds["expires_at"] = int(time.time()) + int(expires_in)
    save_credentials(settings["cred_file"], creds)
    settings["creds"] = creds
    return creds


def get_cached_pod_id_token(settings, pod_id):
    env_pod_token = os.environ.get("ACTIONBOARD_POD_ID_TOKEN")
    if env_pod_token:
        return env_pod_token
    if not pod_id:
        return None
    pod_tokens = (settings.get("creds") or {}).get("pod_tokens") or {}
    cached = pod_tokens.get(pod_id) or {}
    tok = cached.get("id_token")
    if tok and token_is_valid(tok):
        return tok
    return None


_SECRET_LIKE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*){1,4}|(?i:bearer)\s+\S+")


def signed_in_with_social(creds):
    """True when the stored session came from Google or LinkedIn sign-in (the id token's `identities`)."""
    return bool(decode_jwt_payload((creds or {}).get("id_token")).get("identities"))


def renew_main_token(settings, opener=None):
    """Swap the stored refresh token for a new access token.

    Returns `(access_token, None)` on success, or `(None, reason)` with the server's own refusal
    message, so a failed renewal is reported instead of surfacing as a bare "not logged in".
    Network and HTTP failures still exit through `fail()` with their own message.
    """
    from .operations import MUTATION_REFRESH
    from .api import graphql_request
    from .common import save_credentials
    creds = settings["creds"]
    refresh_token = creds.get("refresh_token")
    if not refresh_token:
        return None, "no saved session"
    email = os.environ.get("ACTIONBOARD_EMAIL") or creds.get("email")
    jwt_username = decode_jwt_payload(creds.get("id_token")).get("cognito:username")
    username_candidates = []
    for candidate in (email, creds.get("user_id"), jwt_username):
        if candidate and candidate not in username_candidates:
            username_candidates.append(candidate)
    if not username_candidates:
        return None, "the saved session has no username to renew it with"

    reasons = []
    for username in username_candidates:
        try:
            data = graphql_request(
                settings["endpoint"],
                settings["api_key"],
                MUTATION_REFRESH,
                {"input": {"refreshToken": refresh_token, "username": username}},
                opener=opener,
            )
        except RuntimeError as exc:
            reasons.append(str(exc))
            continue
        res = data.get("auth_refreshToken") or {}
        tokens = (res.get("data") or {}).get("tokens") or {}
        if res.get("success") and tokens.get("accessToken"):
            creds["access_token"] = tokens["accessToken"]
            if tokens.get("idToken"):
                creds["id_token"] = tokens["idToken"]
            if tokens.get("refreshToken"):
                creds["refresh_token"] = tokens["refreshToken"]
            creds["expires_at"] = int(time.time()) + int(tokens.get("expiresIn") or 3600)
            save_credentials(settings["cred_file"], creds)
            return creds["access_token"], None
        reasons.append(res.get("message") or "the renewal response had no access token")

    from .common import _TERMINAL_UNSAFE
    distinct = []
    for reason in reasons:
        # Server text is printed by `status` as well as `fail()`, so strip escapes and secrets here.
        reason = _TERMINAL_UNSAFE.sub(" ", _SECRET_LIKE.sub("[redacted]", reason)).strip()
        if reason and reason not in distinct:
            distinct.append(reason)
    return None, "; ".join(distinct) or "renewal refused"


def session_expired_message(creds, reason):
    """The error shown when a stored session exists but cannot be renewed."""
    text = "your ActionBoard session has expired and could not be renewed (ActionBoard said: %s)." % reason
    if signed_in_with_social(creds):
        text += (
            " ActionBoard does not currently renew sessions that started with Google or LinkedIn"
            " sign-in, so they last about an hour."
        )
    return text + " Sign in again with `actionboard-cli login`."


def ensure_main_token(settings, interactive=True, opener=None):
    from .common import fail
    from .common import info
    from .common import edge_identity_mode
    from .common import EDGE_IDENTITY_PLACEHOLDER
    if edge_identity_mode(settings):
        # iam and agentcore-jwt callers are identified by the backend, not by an ActionBoard token.
        return EDGE_IDENTITY_PLACEHOLDER
    env_token = os.environ.get("ACTIONBOARD_ACCESS_TOKEN")
    if env_token:
        return env_token

    creds = settings["creds"]
    access_token = creds.get("access_token")
    if access_token and token_is_valid(access_token):
        return access_token

    renewal_error = None
    if creds.get("refresh_token"):
        token, renewal_error = renew_main_token(settings, opener=opener)
        if token:
            return token

    email = os.environ.get("ACTIONBOARD_EMAIL") or creds.get("email")
    env_password = os.environ.get("ACTIONBOARD_PASSWORD")
    if email and env_password:
        updated = login_with_credentials(settings, email, env_password, opener=opener)
        return updated["access_token"]

    if interactive and sys.stdin.isatty():
        info("ActionBoard login required.")
        updated = login_with_browser(settings, opener=opener)
        return updated["access_token"]

    if renewal_error:
        fail(session_expired_message(creds, renewal_error))
    fail(
        "not logged in to ActionBoard. Run `actionboard-cli login` (opens your browser) "
        "or set ACTIONBOARD_EMAIL and ACTIONBOARD_PASSWORD."
    )


def identity_profile_id(settings, opener=None):
    """The profile ID of the linked caller in `iam` and `agentcore-jwt` modes, from Auth_me through the backend.

    Cached in memory for the process only; it is never written to the credentials file.
    """
    from .common import _EDGE_CONTEXT
    from .common import fail
    from .operations import QUERY_ME
    from .api import graphql_request
    cache = _EDGE_CONTEXT.setdefault("identity_profile", {})
    key = settings.get("edge_backend") or ""
    if cache.get(key):
        return cache[key]
    data = graphql_request(settings["endpoint"], settings["api_key"], QUERY_ME, opener=opener)
    user = ((data.get("auth_me") or {}).get("data") or {}).get("user") or {}
    profile_id = user.get("profileId")
    if not profile_id:
        fail("the edge backend did not return a profile ID for this caller. Check that the caller is linked.")
    cache[key] = profile_id
    return profile_id


def fetch_my_pods(settings, main_token, opener=None):
    from .operations import QUERY_MY_PODS
    from .common import fail
    from .api import graphql_request
    data = graphql_request(
        settings["endpoint"],
        settings["api_key"],
        QUERY_MY_PODS,
        bearer_token=main_token,
        opener=opener,
    )
    res = data.get("pods_getMyPods") or {}
    if not res.get("success"):
        fail("failed to fetch pods: %s" % (res.get("message") or "unknown error"))
    return res.get("data") or []


def ensure_pod_id_token(settings, main_token, pod_id, pod_hostname=None, opener=None):
    from .operations import MUTATION_CONSUME_EXCHANGE_CODE
    from .operations import MUTATION_CREATE_EXCHANGE_CODE
    from .common import fail
    from .api import graphql_request
    from .common import save_credentials
    from .common import edge_identity_mode
    from .common import EDGE_IDENTITY_PLACEHOLDER
    if edge_identity_mode(settings):
        # The backend does the Pod token exchange; the plugin only names the Pod (X-Edge-Pod-Id).
        settings["edge_pod_id"] = pod_id
        return EDGE_IDENTITY_PLACEHOLDER
    cached_tok = get_cached_pod_id_token(settings, pod_id)
    if cached_tok:
        return cached_tok

    if not main_token:
        main_token = ensure_main_token(settings, interactive=False, opener=opener)

    creds = settings["creds"]
    pod_tokens = creds.get("pod_tokens") or {}

    if not pod_hostname:
        pods = fetch_my_pods(settings, main_token, opener=opener)
        for p in pods:
            if p.get("podId") == pod_id:
                pod_hostname = p.get("hostname")
                break

    return_url = ("https://%s" % pod_hostname) if pod_hostname else "http://localhost:3000"
    ex_data = graphql_request(
        settings["endpoint"],
        settings["api_key"],
        MUTATION_CREATE_EXCHANGE_CODE,
        {"podId": pod_id, "returnUrl": return_url},
        bearer_token=main_token,
        opener=opener,
    )
    ex_res = ex_data.get("pods_createExchangeCode") or {}
    if not ex_res.get("success"):
        fail("pod token exchange failed for pod %s: %s" % (pod_id, ex_res.get("message") or "unknown error"))

    code = (ex_res.get("data") or {}).get("code")
    if not code:
        fail("pod token exchange did not return a code")

    con_data = graphql_request(
        settings["endpoint"],
        settings["api_key"],
        MUTATION_CONSUME_EXCHANGE_CODE,
        {"code": code, "podId": pod_id},
        bearer_token=main_token,
        opener=opener,
    )
    con_res = con_data.get("pods_consumeExchangeCode") or {}
    if not con_res.get("success"):
        fail("pod token redemption failed for pod %s: %s" % (pod_id, con_res.get("message") or "unknown error"))

    payload = con_res.get("data") or {}
    pod_id_token = payload.get("idToken") or payload.get("token")
    if not pod_id_token:
        fail("pod token redemption did not return an idToken")

    claims = decode_jwt_payload(pod_id_token)
    if claims.get("custom:profileId") and not creds.get("profile_id"):
        creds["profile_id"] = claims["custom:profileId"]

    pod_tokens[pod_id] = {
        "id_token": pod_id_token,
        "access_token": payload.get("accessToken") or "",
        "user_id": payload.get("userId") or claims.get("sub") or "",
        "expires_at": int(time.time()) + int(payload.get("expiresIn") or 3600),
    }
    creds["pod_tokens"] = pod_tokens
    save_credentials(settings["cred_file"], creds)
    return pod_id_token


class SignupRegionPending(Exception):
    """Raised when a region's sign-up works but its accounts cannot sign in to the plugin yet."""

    def __init__(self, region, label, signup_url):
        super().__init__("%s sign-up is not available for the plugin yet" % label)
        self.region = region
        self.label = label
        self.signup_url = signup_url


def _signup_region(region):
    """Normalise a region code and return (code, config); ValueError lists the valid codes."""
    from .common import SIGNUP_REGIONS
    code = region.strip().lower() if isinstance(region, str) else ""
    if code not in SIGNUP_REGIONS:
        raise ValueError("unknown region %r; choose one of: %s" % (region, ", ".join(SIGNUP_REGIONS)))
    return code, SIGNUP_REGIONS[code]


def signup_url(region):
    """Return the sign-up page URL for a region code, built only from SIGNUP_REGIONS."""
    _, entry = _signup_region(region)
    return entry["site"] + entry["signup_path"]


def open_signup_page(region, browser_open=None):
    """Open a region's sign-up page; raise SignupRegionPending without opening if plugin login is unavailable."""
    import webbrowser
    code, entry = _signup_region(region)
    url = signup_url(code)
    if not entry["plugin_login"]:
        raise SignupRegionPending(code, entry["label"], url)
    opener = browser_open or webbrowser.open
    try:
        opened = bool(opener(url))
    except (webbrowser.Error, OSError):
        opened = False
    return {"region": code, "label": entry["label"], "signup_url": url, "opened": opened}
