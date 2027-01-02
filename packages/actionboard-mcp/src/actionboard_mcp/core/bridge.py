"""Runs the vendored ActionBoard CLI handlers safely inside a server or a library call.

The CLI's `fail()` calls `sys.exit()` and `info()` writes to stdout. Both would break an MCP stdio
server, so `install()` swaps them on `actionboard_cli.common`. Every CLI module imports them from
there at call time, so the swap reaches all callers without editing the vendored code.
"""
import json
import os
import re
import sys
import threading
import time

from ..actionboard_cli import common

CONFIG_PATH = ".actionboard/config.json"
NOTIFICATIONS_ENV = "ACTIONBOARD_NOTIFICATIONS"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")

_SECRET_KEY = re.compile(r"(^|_)(access|id|refresh|pod|session)_?tokens?$|^tokens?$|secret|password|api_?key|"
                         r"authorization|cookie|verifier", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*){1,4}")
_SECRET_FIELDS = ("access_token", "id_token", "refresh_token", "appsync_api_key", "aws_secret_access_key",
                  "aws_session_token", "aws_access_key_id")
REDACTED = "[REDACTED]"

# The CLI keeps per-call state in module globals (_EDGE_CONTEXT), and MCP runs sync tools on worker
# threads, so calls are serialized.
_lock = threading.RLock()
_captured = []
_warnings = []


class ActionBoardError(Exception):
    """A CLI failure, raised instead of sys.exit(). The message is already redacted."""


class AuthRequiredError(ActionBoardError):
    pass


class _Abort(BaseException):
    """What fail() raises: a BaseException like SystemExit, so the CLI's `except Exception` blocks
    still let it through exactly as they let sys.exit() through."""


def _fail(message, code=2):
    raise _Abort(" ".join(str(message).split()))


def _info(message):
    text = str(message)
    _captured.append(text)
    if not text.lstrip().startswith(("{", "[")):  # progress lines (e.g. the sign-in URL) stay visible on stderr
        sys.stderr.write("actionboard: %s\n" % redact(text))


def _warn(message):
    text = redact(str(message))
    _warnings.append(text)
    sys.stderr.write("actionboard: WARNING: %s\n" % text)


def install():
    common.fail, common.info, common.warn = _fail, _info, _warn


def _known_secrets():
    creds = (common._EDGE_CONTEXT.get("settings") or {}).get("creds") or {}
    values = [creds.get(k) for k in _SECRET_FIELDS]
    for pod in (creds.get("pod_tokens") or {}).values():
        values += [(pod or {}).get("id_token"), (pod or {}).get("access_token")]
    for sess in (creds.get("region_sessions") or {}).values():
        if isinstance(sess, dict):
            values += [sess.get(k) for k in ("access_token", "id_token", "refresh_token")]
            for pod in (sess.get("pod_tokens") or {}).values():
                values += [(pod or {}).get("id_token"), (pod or {}).get("access_token")]
    return [v for v in values if isinstance(v, str) and len(v) >= 8]


def redact(value, secrets=None):
    """Drop secret-named keys, JWT-shaped strings, and any stored credential value from a result."""
    secrets = _known_secrets() if secrets is None else secrets
    if isinstance(value, dict):
        return {k: (REDACTED if _SECRET_KEY.search(str(k)) else redact(v, secrets)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, REDACTED)
        return _JWT.sub(REDACTED, value)
    return value


def notifications_enabled(cfg=None):
    """True unless disabled by ACTIONBOARD_NOTIFICATIONS=0|false|no|off or config.json notifications=false."""
    raw = os.environ.get(NOTIFICATIONS_ENV, "").strip().lower()
    if raw:
        return raw not in ("0", "false", "no", "off")
    if cfg is None:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            cfg = {}
    if isinstance(cfg, dict) and "notifications" in cfg:
        return bool(cfg["notifications"])
    return True


def sanitize_progress_message(message, max_len=120, secrets=None):
    """Redact secrets, strip ANSI/control characters, collapse whitespace, and cap length."""
    text = redact(str(message or ""), secrets=secrets)
    text = _ANSI_RE.sub("", text)
    text = _CTRL_RE.sub(" ", text)
    text = " ".join(text.split())
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text


def make_progress_emitter(sink, enabled=True, min_interval=0.0, clock=time.monotonic):
    """Wrap a progress callback(current, total, message) with toggle, redaction, throttling, and fault isolation."""
    if not enabled or sink is None:
        return lambda current, total=None, message="": None

    last_sent = [None]

    def emit(current, total=None, message=""):
        is_terminal = (current == 0) or (total is not None and current >= total)
        now = clock()
        if min_interval > 0 and not is_terminal and last_sent[0] is not None and (now - last_sent[0]) < min_interval:
            return
        last_sent[0] = now
        clean = sanitize_progress_message(message)
        try:
            sink(float(current), float(total) if total is not None else None, clean)
        except Exception:
            pass  # Ephemeral progress notifications must never fail a mission operation.

    return emit


def run(fn, *args, **kwargs):
    """Call a CLI handler; return (last JSON value it printed or None, its return value, warnings)."""
    with _lock:
        install()
        del _captured[:], _warnings[:]
        try:
            result = fn(*args, **kwargs)
        except _Abort as exc:
            text = str(exc)
            if "not logged in" in text:
                raise AuthRequiredError("Not logged in to ActionBoard. Call ab_login (or run `ab login`) first.") from None
            raise ActionBoardError(redact(text)) from None
        except RuntimeError as exc:  # AppSync GraphQL errors, as the CLI's main() reports them
            raise ActionBoardError(redact(str(exc))) from None
        except SystemExit as exc:  # nothing should exit the host process
            raise ActionBoardError("ActionBoard CLI exited unexpectedly (code %s)" % exc.code) from None
        printed = None
        for line in reversed(_captured):
            try:
                printed = json.loads(line)
                break
            except ValueError:
                continue
        return printed, result, list(_warnings)
