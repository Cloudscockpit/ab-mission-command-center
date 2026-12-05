"""ActionBoard CLI: caller identity for the AWS edge backend (`iam` and `agentcore-jwt` modes).

Modes are chosen with ACTIONBOARD_EDGE_AUTH (see `auth._resolve_edge_backend`). In both modes the plugin
sends no ActionBoard tokens and skips its own Pod token exchange; the backend identifies the caller and
does the exchange. The Pod is named in `X-Edge-Pod-Id`.

`iam` mode: the base URL (ACTIONBOARD_EDGE_BACKEND) is the Web Function endpoint domain, which requires
SigV4 for service `lambda` with `X-Amz-Content-SHA256`. Each request also carries
  - `X-Edge-Caller-Proof`: a presigned `sts:GetCallerIdentity` URL for the caller's regional STS host,
    valid for 60 seconds, with `x-edge-audience` among the signed headers;
  - `X-Edge-Audience`: the endpoint host the request is sent to.
Credentials come from `resolve_aws_credentials` (environment, the credentials file, or a shared
credentials file the user points at). When the optional extra `actionboard-mcp[aws]` (botocore) is
installed, botocore's default chain is used as a fallback. The signer is the standard library only.

`agentcore-jwt` mode: the base URL is the CloudFront domain. The Cognito JWT that AgentCore Identity
issued is read from the environment variable named by `EDGE_JWT_ENV` (ACTIONBOARD_EDGE_JWT) and sent as
`Authorization: Bearer <jwt>`.

Nothing in this module prints or logs tokens, keys, signatures, proofs or Authorization values.
"""
import datetime
import hashlib
import hmac
import os
import re
import secrets
import urllib.parse


EDGE_JWT_ENV = "ACTIONBOARD_EDGE_JWT"

PROOF_EXPIRES_SECONDS = 60

_REGION_IN_HOST = re.compile(r"\.([a-z]{2}(?:-[a-z]+)+-\d)\.")
_UNRESERVED = "-_.~"


def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key, date_stamp, region, service):
    # Same derivation as storage._get_signature_key, which stays the single copy.
    from .storage import _get_signature_key
    return _get_signature_key(secret_key, date_stamp, region, service)


def _quote(value):
    return urllib.parse.quote(str(value), safe=_UNRESERVED)


def _canonical_path(path, service):
    segments = [_quote(seg) for seg in (path or "/").split("/")]
    encoded = "/".join(segments) or "/"
    if service != "s3":
        encoded = "/".join(_quote(seg) for seg in encoded.split("/"))
    return encoded if encoded.startswith("/") else "/" + encoded


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def resolve_region(host=None):
    """The region for signing: the one in the endpoint host when it has one, else the caller's region."""
    match = _REGION_IN_HOST.search(host or "")
    if match:
        return match.group(1)
    return caller_region()


def caller_region():
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    if region:
        return region.strip()
    try:
        import botocore.session  # optional extra: actionboard-mcp[aws]
        region = botocore.session.get_session().get_config_variable("region")
    except Exception:
        region = None
    return (region or "").strip() or None


def load_aws_credentials(settings):
    """Credentials as {access_key, secret_key, session_token}; botocore is used only when installed."""
    from .auth import resolve_aws_credentials
    from .common import fail
    creds = resolve_aws_credentials((settings or {}).get("creds") or {})
    if creds:
        return creds
    try:
        import botocore.session  # optional extra: actionboard-mcp[aws]
        found = botocore.session.get_session().get_credentials()
        frozen = found.get_frozen_credentials() if found else None
    except ImportError:
        frozen = None
    except Exception:
        frozen = None
    if frozen and frozen.access_key and frozen.secret_key:
        return {"access_key": frozen.access_key, "secret_key": frozen.secret_key,
                "session_token": frozen.token or None}
    fail("iam mode needs AWS credentials. Set AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY (and "
         "AWS_SESSION_TOKEN), point AWS_PROFILE at a shared credentials file entry, or install "
         "`actionboard-mcp[aws]` to use the standard AWS credential chain.")


def build_caller_proof(creds, audience, region, now=None, nonce=None):
    """A presigned sts:GetCallerIdentity URL for the regional STS host, valid for 60 seconds.

    `x-edge-audience` is a signed header and equals `audience` (the backend endpoint host);
    `x-edge-nonce` is signed too, so two proofs made in the same second still differ.
    """
    nonce = nonce or secrets.token_hex(16)
    now = now or _now()
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    host = "sts.%s.amazonaws.com" % region
    scope = "%s/%s/sts/aws4_request" % (date_stamp, region)
    query = {
        "Action": "GetCallerIdentity",
        "Version": "2011-06-15",
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": "%s/%s" % (creds["access_key"], scope),
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(PROOF_EXPIRES_SECONDS),
        "X-Amz-SignedHeaders": "host;x-edge-audience;x-edge-nonce",
    }
    if creds.get("session_token"):
        query["X-Amz-Security-Token"] = creds["session_token"]
    canonical_query = "&".join("%s=%s" % (_quote(k), _quote(query[k])) for k in sorted(query))
    canonical_request = "\n".join([
        "GET",
        "/",
        canonical_query,
        "host:%s\nx-edge-audience:%s\nx-edge-nonce:%s\n" % (host, audience, nonce),
        "host;x-edge-audience;x-edge-nonce",
        hashlib.sha256(b"").hexdigest(),
    ])
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    key = _signing_key(creds["secret_key"], date_stamp, region, "sts")
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return "https://%s/?%s&X-Amz-Signature=%s" % (host, canonical_query, signature)


def sigv4_headers(method, url, body, headers, creds, region, service="lambda", now=None):
    """SigV4 `Authorization` and `x-amz-*` headers for a request with a body (standard library only).

    Signs host, content-type, every x-edge-* header and the x-amz-* headers. Returns only the added headers.
    """
    now = now or _now()
    parts = urllib.parse.urlsplit(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body or b"").hexdigest()
    to_sign = {"host": parts.netloc, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    if creds.get("session_token"):
        to_sign["x-amz-security-token"] = creds["session_token"]
    for name, value in headers.items():
        lower = name.lower()
        if lower == "content-type" or lower.startswith("x-edge-"):
            to_sign[lower] = " ".join(str(value).split())
    names = sorted(to_sign)
    canonical_query = "&".join(
        "%s=%s" % (_quote(k), _quote(v))
        for k, v in sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)))
    canonical_request = "\n".join([
        method.upper(),
        _canonical_path(parts.path, service),
        canonical_query,
        "".join("%s:%s\n" % (n, to_sign[n]) for n in names),
        ";".join(names),
        payload_hash,
    ])
    scope = "%s/%s/%s/aws4_request" % (date_stamp, region, service)
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    key = _signing_key(creds["secret_key"], date_stamp, region, service)
    signature = hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    added = {k: v for k, v in to_sign.items() if k.startswith("x-amz-")}
    added["Authorization"] = "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (
        creds["access_key"], scope, ";".join(names), signature)
    return added


def edge_identity_headers(settings, url, body, headers):
    """Headers to add for an `iam` or `agentcore-jwt` request to `url`; `headers` holds those already set."""
    from .common import fail
    mode = settings.get("edge_auth")
    extra = {}
    pod_id = settings.get("edge_pod_id") or (settings.get("cfg") or {}).get("pod_id")
    if pod_id:
        extra["X-Edge-Pod-Id"] = str(pod_id)
    if mode == "agentcore-jwt":
        jwt = (os.environ.get(EDGE_JWT_ENV) or "").strip()
        if not jwt:
            fail("agentcore-jwt mode needs the Cognito JWT in the %s environment variable." % EDGE_JWT_ENV)
        extra["Authorization"] = "Bearer %s" % jwt
        return extra
    if mode != "iam":
        return {}
    audience = urllib.parse.urlsplit(url).netloc
    creds = load_aws_credentials(settings)
    sts_region = caller_region() or resolve_region(audience)
    if not sts_region:
        fail("iam mode needs an AWS region. Set AWS_REGION.")
    signing_region = resolve_region(audience) or sts_region
    extra["X-Edge-Audience"] = audience
    nonce = secrets.token_hex(16)
    extra["X-Edge-Caller-Proof"] = build_caller_proof(creds, audience, sts_region, nonce=nonce)
    extra["X-Edge-Nonce"] = nonce
    merged = dict(headers)
    merged.update(extra)
    extra.update(sigv4_headers("POST", url, body, merged, creds, signing_region))
    return extra
