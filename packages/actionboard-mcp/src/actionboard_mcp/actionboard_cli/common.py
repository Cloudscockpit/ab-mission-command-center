"""ActionBoard CLI: common."""
import json
import os
import re
import stat
import sys
import tempfile


DEFAULT_S3_REGION = "ap-southeast-1"


DEFAULT_S3_BUCKET = "actionboard-kb-agent"


DEFAULT_S3_PREFIX = "PremiumBoardKB/Boards/Investor+Boards"


DEFAULT_COGNITO_DOMAIN = "https://absaas-dev.auth.ap-southeast-1.amazoncognito.com/"


DEFAULT_EDGE_PROXY_URL = "https://actionboard-edge-proxy.ab-mobile.workers.dev"


# Browser login reuses the hosted login and OAuth callback Lambda the web and mobile apps use.
# The client id is public (it ships in the apps); the Lambda URL is Cognito's registered redirect_uri.
DEFAULT_COGNITO_CLIENT_ID = "2d5k0n1r0mu15hcjr64boair70"


DEFAULT_OAUTH_CALLBACK_URL = "https://zpcrz6q2a3o6uv6oac4b76lzvi0yumdl.lambda-url.ap-southeast-1.on.aws/"


# The branded CLI sign-in page (the actionboard-cli-login app on Vercel). Empty means the CLI opens
# the Cognito hosted login directly. Override with ACTIONBOARD_LOGIN_URL or `configure --login-url`.
DEFAULT_CLI_LOGIN_URL = "https://mission-command-center-login.vercel.app"


# Regional deployments matching ab-mobile (`AppRegion.asia` = bd, `AppRegion.usa` = us).
DEFAULT_REGION = "bd"


REGIONS = {
    "bd": {
        "key": "bd",
        "label": "Bangladesh & Asia-Pacific",
        "aws_region": DEFAULT_S3_REGION,
        "edge_proxy_url": DEFAULT_EDGE_PROXY_URL,
        "cognito_domain": DEFAULT_COGNITO_DOMAIN,
        "cognito_client_id": DEFAULT_COGNITO_CLIENT_ID,
        "oauth_callback_url": DEFAULT_OAUTH_CALLBACK_URL,
        "site": "https://actionboard.com.bd",
        "cli_login_url": DEFAULT_CLI_LOGIN_URL,
    },
    "us": {
        "key": "us",
        "label": "United States & Europe",
        "aws_region": "us-east-1",
        "edge_proxy_url": "https://actionboard-edge-proxy-us.ab-mobile.workers.dev",
        "cognito_domain": "https://absaas-prod.auth.us-east-1.amazoncognito.com/",
        "cognito_client_id": "6vruekd0u6ei8b97ifcdc12v1d",
        "oauth_callback_url": "https://lu47jeupprihxuv2dznvbehewa0ynqib.lambda-url.us-east-1.on.aws/",
        "site": "https://actionboard.ai",
        "cli_login_url": "",
    },
}


REGION_ALIASES = {
    "bd": "bd", "asia": "bd", "bangladesh": "bd", "ap-southeast-1": "bd",
    "us": "us", "usa": "us", "united-states": "us", "us-east-1": "us",
}


def normalize_region(raw, default=None):
    """Normalize a region name/alias (bd/asia/ap-southeast-1 or us/usa/us-east-1) to 'bd' or 'us'."""
    if raw is None or not str(raw).strip():
        return default
    key = str(raw).strip().lower().replace("_", "-").replace(" ", "-")
    if key in REGION_ALIASES:
        return REGION_ALIASES[key]
    raise ValueError("unknown region %r; choose one of: bd (asia), us (usa)" % (raw,))


def suggest_region_from_timezone(offset_hours=None):
    """Match ab-mobile AppRegion.suggestFromDevice: UTC+3..+14 -> bd, Americas/Europe -> us."""
    if offset_hours is None:
        import datetime
        offset = datetime.datetime.now().astimezone().utcoffset()
        offset_hours = (offset.total_seconds() / 3600.0) if offset is not None else 0.0
    return "bd" if offset_hours >= 3 else "us"


# Regional ActionBoard sites that host account sign-up. `plugin_login` is True once accounts created on that
# site can sign in to the plugin (they share its Cognito pool); the sign-up URL is always site + signup_path.
SIGNUP_REGIONS = {
    "bd": {"label": "Bangladesh", "site": "https://actionboard.com.bd", "signup_path": "/auth/signup", "plugin_login": True},
    "us": {"label": "United States", "site": "https://actionboard.ai", "signup_path": "/auth/signup", "plugin_login": True},
}


SIGNUP_REGION_CHOICES = tuple(SIGNUP_REGIONS)


# The callback Lambda only redirects to allow-listed origins; these two localhost ports are on it.
BROWSER_LOGIN_PORTS = (3000, 3001)


MISSION_FILES = [
    ("mission-report.md", "text/markdown", ["mission", "report"], "Mission Report (Markdown)"),
    ("mission-report.html", "text/html", ["mission", "report", "dashboard"], "Mission Analytics Dashboard (HTML)"),
    ("mission-report.jsonld", "application/ld+json", ["mission", "report", "jsonld"], "Mission Report Knowledge Graph (JSON-LD)"),
    ("mission-brief.md", "text/markdown", ["mission", "brief"], "Mission Brief (Markdown)"),
    ("mission-brief.jsonld", "application/ld+json", ["mission", "brief", "jsonld"], "Mission Brief Knowledge Graph (JSON-LD)"),
    ("mission-plan.md", "text/markdown", ["mission", "plan"], "Mission Plan (Markdown)"),
    ("mission-plan.jsonld", "application/ld+json", ["mission", "plan", "jsonld"], "Mission Plan Knowledge Graph (JSON-LD)"),
    ("mission-metrics.json", "application/json", ["mission", "metrics"], "Mission Metrics (JSON)"),
]


_TERMINAL_UNSAFE = re.compile(
    "[\x00-\x1f\x7f\x80-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]"
)


def fail(message, code=2):
    # Server-supplied text may carry terminal escapes or bidi controls; blank them out.
    text = _TERMINAL_UNSAFE.sub(" ", str(message))
    sys.stderr.write("actionboard-cli: %s\n" % " ".join(text.split()))
    sys.exit(code)


def info(message):
    sys.stdout.write("%s\n" % message)


def warn(message):
    sys.stderr.write("actionboard-cli: WARNING: %s\n" % message)


def default_credentials_path():
    env_path = os.environ.get("ACTIONBOARD_CREDENTIALS_FILE")
    if env_path:
        return os.path.abspath(os.path.expanduser(env_path))
    home_cred = os.path.join(os.path.expanduser("~"), ".actionboard", "credentials.json")
    local_cred = os.path.abspath(os.path.join(".actionboard", "credentials.json"))
    try:
        if os.path.exists(home_cred) and os.access(home_cred, os.R_OK):
            return home_cred
    except OSError:
        pass
    if os.path.exists(local_cred):
        return local_cred
    return home_cred


def load_json_file(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        warn("could not read %s: %s" % (path, exc))
        return {}


def save_secure_json(path, data):
    target_path = os.path.abspath(path)
    home_default = os.path.abspath(os.path.join(os.path.expanduser("~"), ".actionboard", "credentials.json"))
    parent = os.path.dirname(target_path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        if target_path == home_default:
            target_path = os.path.abspath(os.path.join(".actionboard", "credentials.json"))
            parent = os.path.dirname(target_path)
            os.makedirs(parent, exist_ok=True)
        else:
            raise
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".cred-", suffix=".tmp")
        try:
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        try:
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        os.replace(tmp, target_path)
        return target_path
    except OSError as exc:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if target_path == home_default:
            fallback = os.path.abspath(os.path.join(".actionboard", "credentials.json"))
            return save_secure_json(fallback, data)
        fail("cannot write %s: %s" % (target_path, exc))


def load_credentials(path):
    """Read a credentials file and fill in secrets from the OS keychain item it points to.

    A file that still holds plaintext tokens is moved to the keychain on first read when one is usable.
    """
    from . import keychain
    data = load_json_file(path)
    if data.get("keychain_account"):
        return keychain.merge_from_keychain(data)
    has_plain_secrets = any(data.get(k) for k in keychain.SECRET_KEYS)
    if has_plain_secrets and keychain.backend_name() and os.access(path, os.W_OK):
        stored = save_credentials(path, data)
        return keychain.merge_from_keychain(load_json_file(stored))
    return data


def save_credentials(path, data):
    """Write credentials, keeping tokens and keys in the OS keychain when one is usable."""
    from . import keychain
    return save_secure_json(path, keychain.split_for_storage(path, data))


def save_config_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".cfg-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except OSError as exc:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
        fail("cannot write %s: %s" % (path, exc))


_EDGE_CONTEXT = {}


