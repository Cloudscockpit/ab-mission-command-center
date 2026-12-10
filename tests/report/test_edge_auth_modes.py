"""Edge backend modes (ACTIONBOARD_EDGE_BACKEND / ACTIONBOARD_EDGE_AUTH): mocked transport, no network, no keychain.

Covers the default mode (unchanged), `cognito`, `iam` and `agentcore-jwt`, backend selection and trust, the
configure round trip, profile resolution through Auth_me, and the failed sign-in redirect. All credentials and
tokens in this file are obviously fake. Tests named S3, S10 and so on are regression tests for the Wave 3b
security findings.
"""
import ast
import contextlib
import datetime
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["ACTIONBOARD_KEYCHAIN"] = "off"

from ab_cli import submit_mission  # noqa: E402
from actionboard_mcp.actionboard_cli import aws_auth, commands, common  # noqa: E402
from test_submit_mission import FakeHTTPResponse  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLI_DIR = os.path.join(ROOT, "packages", "actionboard-mcp", "src", "actionboard_mcp", "actionboard_cli")

BACKEND = "https://edge.example.invalid"
IAM_BACKEND = "https://abc123.lambda.us-east-1.example.invalid"
IAM_HOST = "abc123.lambda.us-east-1.example.invalid"
AWS_KEY = "AKIDFAKEFAKEFAKE0000"
AWS_SECRET = "fake-secret-access-key-not-real-0123456789"
AWS_SESSION = "fake-session-token-not-real-0123456789"
ACCESS_TOKEN = "fake-access-token-not-real-0123456789"
FAKE_JWT = "fake-agentcore-jwt-not-real-0123456789"
FIXED_NOW = datetime.datetime(2026, 12, 5, 12, 0, 0, tzinfo=datetime.timezone.utc)

CLEARED_ENV = (
    "ACTIONBOARD_EDGE_BACKEND", "ACTIONBOARD_EDGE_REGION", "ACTIONBOARD_EDGE_AUTH", "ACTIONBOARD_EDGE_PROXY_URL", "ACTIONBOARD_EDGE_JWT",
    "ACTIONBOARD_ACCESS_TOKEN", "ACTIONBOARD_POD_ID_TOKEN", "ACTIONBOARD_CREDENTIALS_FILE", "ACTIONBOARD_LOGIN_URL",
    "APPSYNC_GRAPHQL_ENDPOINT", "APPSYNC_URL", "APPSYNC_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SHARED_CREDENTIALS_FILE", "AWS_REGION",
    "AWS_DEFAULT_REGION", "S3_REGION", "S3_BUCKET_NAME", "S3_PREFIX", "COGNITO_DOMAIN", "COGNITO_CLIENT_ID",
    "COGNITO_REDIRECT_URI",
)


def headers_of(req):
    return {k.lower(): v for k, v in req.header_items()}


class Recorder:
    """An opener that records requests and answers from `routes` (URL suffix -> JSON body)."""

    def __init__(self, routes=None):
        self.requests = []
        self.routes = routes or {}

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        for suffix, body in self.routes.items():
            if req.full_url.endswith(suffix):
                return FakeHTTPResponse(json.dumps(body).encode("utf-8"))
        return FakeHTTPResponse(json.dumps({"data": {}}).encode("utf-8"))


class EdgeModeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ab-edge-modes-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cred_file = os.path.join(self.tmp, "credentials.json")
        self.config_file = os.path.join(self.tmp, "config.json")
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in CLEARED_ENV:
            os.environ.pop(name, None)
        os.environ["ACTIONBOARD_KEYCHAIN"] = "off"
        submit_mission._EDGE_CONTEXT.clear()
        self.addCleanup(submit_mission._EDGE_CONTEXT.clear)

    def write_json(self, path, data):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.chmod(path, 0o600)

    def settings(self, creds=None, cfg=None, env=None):
        if creds is not None:
            self.write_json(self.cred_file, creds)
        if cfg is not None:
            self.write_json(self.config_file, cfg)
        for k, v in (env or {}).items():
            os.environ[k] = v
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = submit_mission.resolve_settings(self.cred_file, self.config_file)
        self.stderr = err.getvalue()
        return result

    def set_aws_env(self):
        os.environ["AWS_ACCESS_KEY_ID"] = AWS_KEY
        os.environ["AWS_SECRET_ACCESS_KEY"] = AWS_SECRET
        os.environ["AWS_SESSION_TOKEN"] = AWS_SESSION

    def exits(self, fn, *args, **kwargs):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                fn(*args, **kwargs)
        self.assertNotEqual(caught.exception.code, 0)
        return err.getvalue()


# ----------------------------------------------------------------------------------------------- default mode

class DefaultModeTests(EdgeModeTestCase):
    def test_nothing_set_leaves_the_current_edge_selected(self):
        s = self.settings(creds={})
        self.assertEqual(s["edge_backend"], "")
        self.assertEqual(s["edge_auth"], "")
        self.assertEqual(s["edge_proxy"], submit_mission.DEFAULT_EDGE_PROXY_URL)
        self.assertEqual(s["endpoint"], submit_mission.DEFAULT_EDGE_PROXY_URL + "/graphql")
        self.assertIsNone(s["api_key"])
        self.assertEqual(self.stderr, "")

    def test_edge_http_sends_exactly_todays_headers_and_url(self):
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN
        s = self.settings(creds={})
        rec = Recorder({"/s3/sign": {"url": "https://bucket.s3.example.invalid/k?X=1", "region": "ap-southeast-1"}})
        submit_mission.edge_http(s, "/s3/sign", {"bucket": "b", "key": "k", "method": "PUT"}, opener=rec)
        (req,) = rec.requests
        self.assertEqual(req.full_url, submit_mission.DEFAULT_EDGE_PROXY_URL + "/s3/sign")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(headers_of(req), {
            "content-type": "application/json",
            "accept": "application/json",
            "user-agent": "ActionBoard-CLI/1.2",
            "x-edge-auth": "Bearer " + ACCESS_TOKEN,
            "authorization": "Bearer " + ACCESS_TOKEN,
        })

    def test_graphql_through_the_current_edge_sends_the_token_headers_only(self):
        s = self.settings(creds={})
        rec = Recorder({"/graphql": {"data": {"ok": True}}})
        submit_mission.graphql_request(s["endpoint"], s["api_key"], "query { a }", bearer_token=ACCESS_TOKEN, opener=rec)
        (req,) = rec.requests
        self.assertEqual(req.full_url, submit_mission.DEFAULT_EDGE_PROXY_URL + "/graphql")
        h = headers_of(req)
        self.assertEqual(h["authorization"], "Bearer " + ACCESS_TOKEN)
        self.assertEqual(h["x-edge-auth"], "Bearer " + ACCESS_TOKEN)
        for name in h:
            self.assertFalse(name.startswith("x-amz-") or name.startswith("x-ab-"), name)

    def test_pod_exchange_is_still_done_by_the_plugin(self):
        s = self.settings(creds={})
        self.assertNotEqual(submit_mission.ensure_main_token.__name__, "")
        self.assertFalse(submit_mission.edge_identity_mode(s))

    def test_the_proxy_url_variable_still_selects_a_custom_proxy(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_PROXY_URL": "https://proxy.example.invalid/"})
        self.assertEqual(s["edge_proxy"], "https://proxy.example.invalid")
        self.assertEqual(s["edge_backend"], "")

    def test_a_configured_api_key_keeps_direct_mode(self):
        s = self.settings(creds={"appsync_api_key": "da2-fake-key", "appsync_endpoint": "https://appsync.example.invalid/graphql"})
        self.assertEqual(s["edge_proxy"], "")
        self.assertEqual(s["api_key"], "da2-fake-key")

    def test_unsetting_the_variable_returns_to_the_current_edge(self):
        on = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND})
        self.assertEqual(on["endpoint"], BACKEND + "/graphql")
        del os.environ["ACTIONBOARD_EDGE_BACKEND"]
        off = self.settings()
        self.assertEqual(off["endpoint"], submit_mission.DEFAULT_EDGE_PROXY_URL + "/graphql")
        self.assertEqual(off["edge_backend"], "")


# ----------------------------------------------------------------------------------------------- cognito mode

class CognitoModeTests(EdgeModeTestCase):
    def test_a_backend_alone_selects_cognito_mode_and_replaces_the_proxy(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND + "/"})
        self.assertEqual(s["edge_backend"], BACKEND)
        self.assertEqual(s["edge_auth"], "cognito")
        self.assertEqual(s["edge_proxy"], BACKEND)
        self.assertEqual(s["endpoint"], BACKEND + "/graphql")
        self.assertIsNone(s["api_key"])
        self.assertFalse(submit_mission.edge_identity_mode(s))

    def test_requests_go_to_the_backend_with_the_plugin_token_headers(self):
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND})
        rec = Recorder({"/s3/sign": {"url": "https://bucket.s3.example.invalid/k", "region": "ap-southeast-1"}})
        submit_mission.edge_http(s, "/s3/sign", {"bucket": "b", "key": "k", "method": "GET"}, opener=rec)
        (req,) = rec.requests
        self.assertEqual(req.full_url, BACKEND + "/s3/sign")
        h = headers_of(req)
        self.assertEqual(h["x-ab-auth"], "Bearer " + ACCESS_TOKEN)
        self.assertEqual(h["authorization"], "Bearer " + ACCESS_TOKEN)
        self.assertFalse([n for n in h if n.startswith("x-amz-") or n == "x-ab-caller-proof"])

    def test_no_request_to_the_backend_names_a_header_cloudfront_reserves(self):
        # The backend sits behind CloudFront, which refuses X-Edge-* in its policies; only the existing
        # edge Worker takes X-Edge-Auth (DefaultModeTests).
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND})
        rec = Recorder({"/s3/sign": {"url": "https://bucket.s3.example.invalid/k", "region": "ap-southeast-1"},
                        "/graphql": {"data": {"ok": True}}})
        submit_mission.edge_http(s, "/s3/sign", {"bucket": "b", "key": "k", "method": "GET"}, opener=rec)
        submit_mission.graphql_request(s["endpoint"], s["api_key"], "query { a }", bearer_token=ACCESS_TOKEN, opener=rec)
        self.assertEqual(len(rec.requests), 2)
        for req in rec.requests:
            h = headers_of(req)
            self.assertEqual([n for n in h if n.startswith("x-edge-")], [], req.full_url)
            self.assertEqual(h["x-ab-auth"], "Bearer " + ACCESS_TOKEN, req.full_url)

    def test_the_plugin_still_exchanges_pod_tokens_in_cognito_mode(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND, "ACTIONBOARD_EDGE_AUTH": "cognito"})
        self.assertNotIn("edge_pod_id", s)
        self.assertFalse(submit_mission.edge_identity_mode(s))

    def _login(self, callback_query):
        """Run the browser sign-in; `callback_query(state, port)` builds the redirect the login page would send."""
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND})
        seen = {}
        exchange = Recorder({"/auth/exchange": {
            "tokens": {"accessToken": ACCESS_TOKEN, "idToken": "fake.id.token", "refreshToken": "fake-refresh-not-real", "expiresIn": 3600},
            "user": {"profileId": "profile-test-1", "email": "user@example.invalid"},
        }})

        def browser(auth_url):
            parts = urllib.parse.urlparse(auth_url)
            query = dict(urllib.parse.parse_qsl(parts.query))
            seen.update(query, host=parts.netloc, path=parts.path, scheme=parts.scheme)
            target = callback_query(query["state"], query["port"])
            try:
                with urllib.request.urlopen(target, timeout=10) as resp:
                    seen["status"] = resp.status
            except urllib.error.HTTPError as exc:
                seen["status"] = exc.code
            return True

        out, err = io.StringIO(), io.StringIO()
        with patch("webbrowser.open", browser), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                creds = submit_mission.login_with_browser(s, ports=(0,), opener=exchange, timeout=10)
                failure = None
            except SystemExit as exc:
                creds, failure = None, exc
        return s, seen, exchange, creds, failure, out.getvalue() + err.getvalue()

    def test_sign_in_goes_through_the_login_page_with_pkce_and_stores_token_and_profile(self):
        def ok(state, port):
            return "http://localhost:%s/actionboard-cli/callback?%s" % (
                port, urllib.parse.urlencode({"nonce": state, "state": state, "cli-code": "fake-one-time-code"}))
        s, seen, exchange, creds, failure, output = self._login(ok)
        self.assertIsNone(failure)
        self.assertEqual(seen["scheme"] + "://" + seen["host"], BACKEND)
        self.assertEqual(seen["path"], "/auth/login")
        self.assertEqual(seen["intent"], "signin")
        self.assertRegex(seen["code_challenge"], r"^[A-Za-z0-9_-]{43}$")
        self.assertIn(seen["port"], ("3000", "3001", str(seen["port"])))
        self.assertGreaterEqual(len(seen["state"]), 8)
        self.assertEqual(seen["status"], 200)
        (req,) = exchange.requests
        self.assertEqual(req.full_url, BACKEND + "/auth/exchange")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["code"], "fake-one-time-code")
        challenge = submit_mission.base64.urlsafe_b64encode(hashlib.sha256(body["verifier"].encode("ascii")).digest()).decode().rstrip("=")
        self.assertEqual(challenge, seen["code_challenge"], "the verifier matches the challenge sent to the page")
        self.assertEqual(creds["profile_id"], "profile-test-1")
        with open(self.cred_file, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["profile_id"], "profile-test-1")
        if os.name != "nt":
            # Windows has no POSIX modes (stat always reports 0o666); the user profile ACL protects the file there.
            self.assertEqual(oct(os.stat(self.cred_file).st_mode & 0o777), "0o600")
        for secret in (ACCESS_TOKEN, "fake-refresh-not-real"):
            self.assertNotIn(secret, output, "no token in CLI output")

    def test_an_error_redirect_is_a_failed_sign_in_and_stores_nothing(self):
        def failed(state, port):
            return "http://localhost:%s/actionboard-cli/callback?%s" % (
                port, urllib.parse.urlencode({"nonce": state, "state": state, "error": "login_failed"}))
        s, seen, exchange, creds, failure, output = self._login(failed)
        self.assertIsNotNone(failure)
        self.assertNotEqual(failure.code, 0)
        self.assertIn("login_failed", output)
        self.assertEqual(seen["status"], 400)
        self.assertEqual(exchange.requests, [], "no exchange is attempted")
        if os.path.exists(self.cred_file):
            with open(self.cred_file, encoding="utf-8") as fh:
                self.assertNotIn("access_token", fh.read())

    def test_a_redirect_with_the_wrong_state_is_ignored_and_does_not_end_the_login(self):
        results = []

        def forged_then_real(state, port):
            base = "http://localhost:%s/actionboard-cli/callback?" % port
            try:
                urllib.request.urlopen(base + urllib.parse.urlencode({"nonce": "wrong", "state": "wrong", "cli-code": "fake-forged"}), timeout=10)
            except urllib.error.HTTPError as exc:
                results.append(exc.code)
            return base + urllib.parse.urlencode({"nonce": state, "state": state, "cli-code": "fake-real-code"})
        s, seen, exchange, creds, failure, output = self._login(forged_then_real)
        self.assertEqual(results, [400])
        self.assertIsNone(failure)
        self.assertEqual(json.loads(exchange.requests[0].data.decode("utf-8"))["code"], "fake-real-code")

    def test_the_exchange_envelope_shape_is_accepted(self):
        res = submit_mission._redeem_cli_code(BACKEND, "fake-code", "v" * 43, path="/auth/exchange", opener=Recorder({
            "/auth/exchange": {"tokens": {"accessToken": "a"}, "user": {"profileId": "p"}}}))
        self.assertTrue(res["success"])
        self.assertEqual(res["data"]["user"]["profileId"], "p")
        wrapped = submit_mission._redeem_cli_code(BACKEND, "fake-code", "v" * 43, path="/auth/exchange", opener=Recorder({
            "/auth/exchange": {"success": True, "data": {"tokens": {"accessToken": "a"}, "user": {"profileId": "p"}}}}))
        self.assertTrue(wrapped["success"])
        self.assertEqual(wrapped["data"]["tokens"]["accessToken"], "a")


# ----------------------------------------------------------------------------------------------- iam mode

def verify_sigv4(testcase, req, secret, service="lambda"):
    """Recompute the request signature from scratch, independently of aws_auth, and compare."""
    h = headers_of(req)
    auth = h["authorization"]
    m = re.match(r"AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/([^/]+)/aws4_request, SignedHeaders=([^,]+), Signature=([0-9a-f]{64})$", auth)
    testcase.assertIsNotNone(m, "Authorization has the SigV4 shape")
    access_key, date, region, svc, signed, signature = m.groups()
    testcase.assertEqual(svc, service)
    names = signed.split(";")
    testcase.assertEqual(names, sorted(names))
    parts = urllib.parse.urlsplit(req.full_url)
    values = dict(h)
    values["host"] = parts.netloc
    canonical_headers = "".join("%s:%s\n" % (n, " ".join(str(values[n]).split())) for n in names)
    payload_hash = hashlib.sha256(req.data or b"").hexdigest()
    testcase.assertEqual(h["x-amz-content-sha256"], payload_hash)
    canonical = "\n".join([req.get_method(), urllib.parse.quote(parts.path or "/", safe="/-_.~"), parts.query,
                           canonical_headers, signed, payload_hash])
    amz_date = h["x-amz-date"]
    testcase.assertTrue(amz_date.startswith(date))
    scope = "%s/%s/%s/aws4_request" % (date, region, svc)
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret).encode("utf-8")
    for part in (date, region, svc, "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    expected = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    testcase.assertTrue(hmac.compare_digest(expected, signature), "the SigV4 signature verifies")
    return {"access_key": access_key, "region": region, "signed": names}


def proof_params(proof):
    parts = urllib.parse.urlsplit(proof)
    return parts, dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))


def verify_proof(testcase, proof, audience, secret, nonce, region="us-east-1"):
    parts, q = proof_params(proof)
    testcase.assertEqual(parts.scheme, "https")
    testcase.assertEqual(parts.netloc, "sts.%s.amazonaws.com" % region)
    testcase.assertEqual(parts.path, "/")
    signature = q.pop("X-Amz-Signature")
    canonical_query = "&".join("%s=%s" % (urllib.parse.quote(k, safe="-_.~"), urllib.parse.quote(q[k], safe="-_.~")) for k in sorted(q))
    canonical = "\n".join(["GET", "/", canonical_query, "host:%s\nx-ab-audience:%s\nx-ab-nonce:%s\n" % (parts.netloc, audience, nonce),
                           "host;x-ab-audience;x-ab-nonce", hashlib.sha256(b"").hexdigest()])
    date = q["X-Amz-Date"][:8]
    scope = "%s/%s/sts/aws4_request" % (date, region)
    to_sign = "\n".join(["AWS4-HMAC-SHA256", q["X-Amz-Date"], scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    key = ("AWS4" + secret).encode("utf-8")
    for part in (date, region, "sts", "aws4_request"):
        key = hmac.new(key, part.encode("utf-8"), hashlib.sha256).digest()
    testcase.assertTrue(hmac.compare_digest(hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest(), signature))
    return q


class IamModeTests(EdgeModeTestCase):
    def setUp(self):
        super().setUp()
        self.set_aws_env()
        os.environ["AWS_REGION"] = "us-east-1"
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN  # must never be sent in this mode
        clock = patch.object(aws_auth, "_now", lambda: FIXED_NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def iam_settings(self, backend=IAM_BACKEND):
        return self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": backend, "ACTIONBOARD_EDGE_AUTH": "iam"})

    def call(self, s, path="/graphql", payload=None, routes=None):
        rec = Recorder(routes or {path: {"data": {"ok": True}, "url": "https://bucket.s3.example.invalid/k", "region": "us-east-1"}})
        submit_mission.edge_http(s, path, payload or {"query": "query { a }"}, opener=rec)
        return rec.requests[-1]

    def test_settings_select_iam_mode_and_the_backend(self):
        s = self.iam_settings()
        self.assertEqual((s["edge_backend"], s["edge_auth"], s["edge_proxy"]), (IAM_BACKEND, "iam", IAM_BACKEND))
        self.assertTrue(submit_mission.edge_identity_mode(s))

    def test_headers_carry_the_proof_the_audience_and_a_lambda_sigv4_signature(self):
        req = self.call(self.iam_settings())
        h = headers_of(req)
        self.assertEqual(req.full_url, IAM_BACKEND + "/graphql")
        self.assertEqual(h["x-ab-audience"], IAM_HOST)
        self.assertTrue(h["x-ab-caller-proof"].startswith("https://sts.us-east-1.amazonaws.com/?"))
        self.assertEqual(h["x-amz-content-sha256"], hashlib.sha256(req.data).hexdigest())
        self.assertEqual(h["x-amz-security-token"], AWS_SESSION)
        self.assertEqual(h["x-amz-date"], "20261205T120000Z")
        self.assertTrue(h["authorization"].startswith("AWS4-HMAC-SHA256 Credential=%s/20261205/us-east-1/lambda/aws4_request" % AWS_KEY))

    def test_no_actionboard_token_is_sent_and_no_bearer_authorization(self):
        for path in ("/graphql", "/s3/sign"):
            h = headers_of(self.call(self.iam_settings(), path))
            self.assertNotIn("x-ab-auth", h)
            self.assertNotIn("bearer", h["authorization"].lower())
            self.assertTrue(h["authorization"].startswith("AWS4-HMAC-SHA256"))
            self.assertFalse(any(ACCESS_TOKEN in v for v in h.values()), "the ActionBoard token is not sent")

    def test_the_request_signature_verifies_independently(self):
        req = self.call(self.iam_settings())
        info = verify_sigv4(self, req, AWS_SECRET)
        self.assertEqual(info["access_key"], AWS_KEY)
        self.assertEqual(info["region"], "us-east-1")
        for name in ("host", "x-amz-content-sha256", "x-amz-date", "x-amz-security-token", "x-ab-audience", "x-ab-caller-proof", "content-type"):
            self.assertIn(name, info["signed"])

    def test_the_proof_has_the_documented_shape_and_verifies_independently(self):
        req = self.call(self.iam_settings())
        proof = headers_of(req)["x-ab-caller-proof"]
        nonce = headers_of(req)["x-ab-nonce"]
        self.assertRegex(nonce, r"^[0-9a-f]{32}$")
        q = verify_proof(self, proof, IAM_HOST, AWS_SECRET, nonce)
        self.assertEqual(q["Action"], "GetCallerIdentity")
        self.assertEqual(q["X-Amz-Expires"], "60")
        self.assertEqual(q["X-Amz-SignedHeaders"], "host;x-ab-audience;x-ab-nonce")
        self.assertEqual(q["X-Amz-Date"], "20261205T120000Z")
        self.assertTrue(q["X-Amz-Credential"].startswith(AWS_KEY + "/20261205/us-east-1/sts/aws4_request"))
        self.assertEqual(q["X-Amz-Security-Token"], AWS_SESSION)
        self.assertLessEqual(len(proof), 4096)
        self.assertNotIn("#", proof)

    def test_x_ab_audience_is_a_signed_header_of_the_proof_and_equals_the_endpoint_host(self):
        req = self.call(self.iam_settings())
        proof = headers_of(req)["x-ab-caller-proof"]
        _, q = proof_params(proof)
        self.assertIn("x-ab-audience", q["X-Amz-SignedHeaders"].split(";"))
        nonce = headers_of(req)["x-ab-nonce"]
        with self.assertRaises(AssertionError):
            verify_proof(self, proof, "other.example.invalid", AWS_SECRET, nonce)
        with self.assertRaises(AssertionError):
            verify_proof(self, proof, IAM_HOST, AWS_SECRET, "0" * 32)

    def test_without_a_session_token_the_headers_have_no_security_token(self):
        del os.environ["AWS_SESSION_TOKEN"]
        h = headers_of(self.call(self.iam_settings()))
        self.assertNotIn("x-amz-security-token", h)
        self.assertNotIn("X-Amz-Security-Token", proof_params(h["x-ab-caller-proof"])[1])

    def test_a_host_without_a_region_uses_the_caller_region(self):
        os.environ["AWS_REGION"] = "eu-west-1"
        req = self.call(self.iam_settings("https://abc123.example.invalid"))
        h = headers_of(req)
        self.assertTrue(h["x-ab-caller-proof"].startswith("https://sts.eu-west-1.amazonaws.com/?"))
        self.assertIn("/eu-west-1/lambda/aws4_request", h["authorization"])

    def test_a_missing_region_is_an_error_that_names_the_fix(self):
        del os.environ["AWS_REGION"]
        with patch.object(aws_auth, "caller_region", lambda: None):
            msg = self.exits(self.call, self.iam_settings("https://abc123.example.invalid"))
        self.assertIn("AWS_REGION", msg)

    def test_missing_aws_credentials_are_an_error_that_does_not_print_secrets(self):
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            os.environ.pop(name, None)
        s = self.iam_settings()
        with patch.dict(sys.modules, {"botocore": None, "botocore.session": None}):
            msg = self.exits(self.call, s)
        self.assertIn("AWS credentials", msg)

    def test_the_pod_is_named_in_a_signed_header_and_the_plugin_skips_its_own_exchange(self):
        s = self.iam_settings()
        token = submit_mission.ensure_pod_id_token(s, submit_mission.ensure_main_token(s), "pod-test-1")
        self.assertEqual(token, submit_mission.EDGE_IDENTITY_PLACEHOLDER)
        self.assertNotEqual(token, ACCESS_TOKEN)
        req = self.call(s)
        self.assertEqual(headers_of(req)["x-ab-pod-id"], "pod-test-1")
        self.assertIn("x-ab-pod-id", verify_sigv4(self, req, AWS_SECRET)["signed"])

    def test_the_placeholder_main_token_is_not_the_environment_token(self):
        s = self.iam_settings()
        self.assertEqual(submit_mission.ensure_main_token(s, interactive=False), submit_mission.EDGE_IDENTITY_PLACEHOLDER)

    def test_graphql_requests_are_signed_too_and_drop_the_bearer_token(self):
        s = self.iam_settings()
        rec = Recorder({"/graphql": {"data": {"ok": True}}})
        submit_mission.graphql_request(s["endpoint"], s["api_key"], "query { a }", bearer_token=submit_mission.EDGE_IDENTITY_PLACEHOLDER, opener=rec)
        h = headers_of(rec.requests[0])
        self.assertTrue(h["authorization"].startswith("AWS4-HMAC-SHA256"))
        self.assertNotIn("x-ab-auth", h)
        self.assertNotIn(submit_mission.EDGE_IDENTITY_PLACEHOLDER, " ".join(h.values()))
        verify_sigv4(self, rec.requests[0], AWS_SECRET)

    def test_presign_goes_to_the_backend_endpoint_with_the_same_proof_headers(self):
        s = self.iam_settings()
        rec = Recorder({"/s3/sign": {"url": "https://bucket.s3.example.invalid/k?X-Amz-Security-Token=fake", "region": "us-east-1"}})
        url, region = submit_mission.edge_presign(s, "bucket", "PremiumBoardKB/a", "PUT", opener=rec)
        self.assertEqual(rec.requests[0].full_url, IAM_BACKEND + "/s3/sign")
        self.assertEqual(region, "us-east-1")
        self.assertIn("x-ab-caller-proof", headers_of(rec.requests[0]))

    def test_the_signing_helpers_are_deterministic_only_for_a_fixed_nonce(self):
        creds = {"access_key": AWS_KEY, "secret_key": AWS_SECRET, "session_token": AWS_SESSION}
        a = aws_auth.build_caller_proof(creds, IAM_HOST, "us-east-1", now=FIXED_NOW, nonce="a" * 32)
        self.assertEqual(a, aws_auth.build_caller_proof(creds, IAM_HOST, "us-east-1", now=FIXED_NOW, nonce="a" * 32))
        self.assertNotEqual(a, aws_auth.build_caller_proof(creds, IAM_HOST, "us-east-1", now=FIXED_NOW, nonce="b" * 32))
        self.assertNotEqual(aws_auth.build_caller_proof(creds, IAM_HOST, "us-east-1", now=FIXED_NOW),
                            aws_auth.build_caller_proof(creds, IAM_HOST, "us-east-1", now=FIXED_NOW),
                            "without a given nonce a random one is used")

    def test_S3_two_requests_in_one_second_never_share_a_proof_or_a_signature(self):
        # The backend refuses a second use of the same proof signature, so same-second requests must differ.
        s = self.iam_settings()
        first, second = self.call(s), self.call(s)
        h1, h2 = headers_of(first), headers_of(second)
        self.assertEqual(h1["x-amz-date"], h2["x-amz-date"], "same second, same clock")
        self.assertNotEqual(h1["x-ab-nonce"], h2["x-ab-nonce"])
        self.assertNotEqual(h1["x-ab-caller-proof"], h2["x-ab-caller-proof"])
        sig = lambda p: proof_params(p)[1]["X-Amz-Signature"]  # noqa: E731
        self.assertNotEqual(sig(h1["x-ab-caller-proof"]), sig(h2["x-ab-caller-proof"]))
        verify_sigv4(self, second, AWS_SECRET)

    def test_the_nonce_is_a_signed_header_of_the_request_signature_too(self):
        info = verify_sigv4(self, self.call(self.iam_settings()), AWS_SECRET)
        self.assertIn("x-ab-nonce", info["signed"])

    def test_every_request_in_a_row_gets_a_fresh_nonce(self):
        s = self.iam_settings()
        nonces = {headers_of(self.call(s))["x-ab-nonce"] for _ in range(20)}
        self.assertEqual(len(nonces), 20)

    def test_botocore_credentials_are_used_only_when_the_standard_library_finds_none(self):
        for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            os.environ.pop(name, None)

        class Frozen:
            access_key, secret_key, token = "AKIDFAKEBOTOCORE0000", "fake-botocore-secret", None

        class Creds:
            def get_frozen_credentials(self):
                return Frozen()

        class Session:
            def get_credentials(self):
                return Creds()

            def get_config_variable(self, name):
                return "us-east-1"

        class FakeBotocoreSession:
            @staticmethod
            def get_session():
                return Session()

        fake = type(sys)("botocore")
        fake.session = FakeBotocoreSession
        with patch.dict(sys.modules, {"botocore": fake, "botocore.session": FakeBotocoreSession}):
            creds = aws_auth.load_aws_credentials({"creds": {}})
        self.assertEqual(creds["access_key"], "AKIDFAKEBOTOCORE0000")
        self.assertIsNone(creds["session_token"])

    def test_profile_id_comes_from_auth_me_through_the_backend_and_is_cached_in_memory_only(self):
        s = self.iam_settings()
        routes = {"/graphql": {"data": {"auth_me": {"data": {"user": {"profileId": "profile-iam-1"}}}}}}
        rec = Recorder(routes)
        self.assertEqual(submit_mission.identity_profile_id(s, opener=rec), "profile-iam-1")
        self.assertEqual(submit_mission.identity_profile_id(s, opener=rec), "profile-iam-1")
        self.assertEqual(len(rec.requests), 1, "the second lookup is served from memory")
        body = json.loads(rec.requests[0].data.decode("utf-8"))
        self.assertIn("auth_me", body["query"])
        self.assertTrue(headers_of(rec.requests[0])["authorization"].startswith("AWS4-HMAC-SHA256"))
        with open(self.cred_file, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {}, "nothing was written to the credentials file")
        self.assertEqual(submit_mission._EDGE_CONTEXT["identity_profile"], {IAM_BACKEND: "profile-iam-1"})

    def test_fetch_my_profile_uses_the_identity_lookup_in_iam_mode(self):
        s = self.iam_settings()
        rec = Recorder({"/graphql": {"data": {"auth_me": {"data": {"user": {"profileId": "profile-iam-2"}}}}}})
        self.assertEqual(submit_mission.fetch_my_profile(s, submit_mission.EDGE_IDENTITY_PLACEHOLDER, opener=rec), {"profileId": "profile-iam-2"})

    def test_a_backend_that_returns_no_profile_is_an_error_that_says_to_check_the_link(self):
        s = self.iam_settings()
        msg = self.exits(submit_mission.identity_profile_id, s, opener=Recorder({"/graphql": {"data": {"auth_me": {"data": {"user": {}}}}}}))
        self.assertIn("linked", msg)

    def test_the_cache_is_per_backend(self):
        s1 = self.iam_settings()
        submit_mission.identity_profile_id(s1, opener=Recorder({"/graphql": {"data": {"auth_me": {"data": {"user": {"profileId": "p1"}}}}}}))
        s2 = self.iam_settings("https://other.lambda.us-east-1.example.invalid")
        rec = Recorder({"/graphql": {"data": {"auth_me": {"data": {"user": {"profileId": "p2"}}}}}})
        self.assertEqual(submit_mission.identity_profile_id(s2, opener=rec), "p2")
        self.assertEqual(len(rec.requests), 1)

    def test_nothing_secret_is_printed_by_the_header_builder(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.call(self.iam_settings())
        for secret in (AWS_SECRET, AWS_SESSION, ACCESS_TOKEN):
            self.assertNotIn(secret, out.getvalue() + err.getvalue())


# ----------------------------------------------------------------------------------------------- agentcore-jwt mode

class AgentcoreJwtModeTests(EdgeModeTestCase):
    def jwt_settings(self):
        os.environ["ACTIONBOARD_EDGE_JWT"] = FAKE_JWT
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN  # must never be sent in this mode
        return self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND, "ACTIONBOARD_EDGE_AUTH": "agentcore-jwt"})

    def test_requests_carry_the_jwt_in_authorization_and_nothing_else_from_actionboard(self):
        s = self.jwt_settings()
        self.assertTrue(submit_mission.edge_identity_mode(s))
        rec = Recorder({"/graphql": {"data": {"ok": True}}})
        submit_mission.edge_http(s, "/graphql", {"query": "query { a }"}, opener=rec)
        (req,) = rec.requests
        self.assertEqual(req.full_url, BACKEND + "/graphql")
        h = headers_of(req)
        self.assertEqual(h["authorization"], "Bearer " + FAKE_JWT)
        self.assertNotIn("x-ab-auth", h)
        self.assertNotIn("x-ab-caller-proof", h)
        self.assertFalse([n for n in h if n.startswith("x-amz-")])
        self.assertFalse(any(ACCESS_TOKEN in v for v in h.values()))

    def test_the_pod_is_named_in_x_ab_pod_id(self):
        s = self.jwt_settings()
        submit_mission.ensure_pod_id_token(s, submit_mission.ensure_main_token(s), "pod-test-2")
        rec = Recorder()
        submit_mission.edge_http(s, "/graphql", {"query": "query { a }"}, opener=rec)
        self.assertEqual(headers_of(rec.requests[0])["x-ab-pod-id"], "pod-test-2")

    def test_graphql_requests_use_the_jwt_and_drop_the_plugin_bearer(self):
        s = self.jwt_settings()
        rec = Recorder({"/graphql": {"data": {}}})
        submit_mission.graphql_request(s["endpoint"], s["api_key"], "query { a }", bearer_token=submit_mission.EDGE_IDENTITY_PLACEHOLDER, opener=rec)
        h = headers_of(rec.requests[0])
        self.assertEqual(h["authorization"], "Bearer " + FAKE_JWT)
        self.assertNotIn("x-ab-auth", h)

    def test_a_missing_jwt_is_an_error_naming_the_variable_and_never_a_silent_unauthenticated_call(self):
        s = self.jwt_settings()
        del os.environ["ACTIONBOARD_EDGE_JWT"]
        rec = Recorder()
        msg = self.exits(submit_mission.edge_http, s, "/graphql", {"query": "query { a }"}, opener=rec)
        self.assertIn("ACTIONBOARD_EDGE_JWT", msg)
        self.assertEqual(rec.requests, [])

    def test_the_jwt_is_never_printed(self):
        s = self.jwt_settings()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            submit_mission.edge_http(s, "/graphql", {"query": "query { a }"}, opener=Recorder())
        self.assertNotIn(FAKE_JWT, out.getvalue() + err.getvalue())

    def test_the_main_token_is_the_placeholder_not_the_environment_token(self):
        s = self.jwt_settings()
        self.assertEqual(submit_mission.ensure_main_token(s, interactive=False), submit_mission.EDGE_IDENTITY_PLACEHOLDER)


# ----------------------------------------------------------------------------------------------- selection, trust, configure

class BackendSelectionTests(EdgeModeTestCase):
    def test_both_the_backend_and_the_proxy_variable_is_an_error_naming_both(self):
        os.environ["ACTIONBOARD_EDGE_BACKEND"] = BACKEND
        os.environ["ACTIONBOARD_EDGE_PROXY_URL"] = "https://proxy.example.invalid"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("ACTIONBOARD_EDGE_BACKEND", msg)
        self.assertIn("ACTIONBOARD_EDGE_PROXY_URL", msg)

    def test_a_saved_or_configured_backend_plus_the_proxy_variable_is_also_an_error(self):
        self.write_json(self.cred_file, {"edge_backend": BACKEND})
        os.environ["ACTIONBOARD_EDGE_PROXY_URL"] = "https://proxy.example.invalid"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("ACTIONBOARD_EDGE_PROXY_URL", msg)

    def test_the_auth_mode_without_a_backend_is_an_error(self):
        os.environ["ACTIONBOARD_EDGE_AUTH"] = "iam"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("ACTIONBOARD_EDGE_BACKEND", msg)

    def test_an_unknown_mode_is_an_error_listing_the_choices(self):
        os.environ["ACTIONBOARD_EDGE_BACKEND"] = BACKEND
        os.environ["ACTIONBOARD_EDGE_AUTH"] = "magic"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        for mode in ("cognito", "iam", "agentcore-jwt"):
            self.assertIn(mode, msg)

    def test_the_mode_is_case_insensitive(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND, "ACTIONBOARD_EDGE_AUTH": "IAM"})
        self.assertEqual(s["edge_auth"], "iam")

    def test_plain_http_and_other_unacceptable_backends_are_rejected(self):
        for bad in ("http://edge.example.invalid", "ftp://edge.example.invalid", "edge.example.invalid", "https://", "https://user:pw@edge.example.invalid",
                    "https://edge.example.invalid/?q=1", "https://edge.example.invalid/#frag", "https://edge.example.invalid:notaport", "javascript:alert(1)", "//edge.example.invalid"):
            os.environ["ACTIONBOARD_EDGE_BACKEND"] = bad
            msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
            self.assertIn("https://", msg, bad)
        os.environ.pop("ACTIONBOARD_EDGE_BACKEND")

    def test_normalize_https_base(self):
        n = submit_mission.normalize_https_base
        self.assertEqual(n(" https://Edge.example.invalid/ "), "https://Edge.example.invalid")
        self.assertEqual(n("https://edge.example.invalid/base/"), "https://edge.example.invalid/base")
        self.assertEqual(n("https://edge.example.invalid:8443"), "https://edge.example.invalid:8443")
        for bad in ("", None, "http://x.example.invalid", "https://", "https://u@x.example.invalid", "https://x.example.invalid?a=1"):
            self.assertIsNone(n(bad), bad)

    def test_a_trusted_credentials_backend_selects_the_mode_saved_with_it(self):
        s = self.settings(creds={"edge_backend": BACKEND, "edge_auth": "iam"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (BACKEND, "iam"))

    def test_the_environment_wins_over_the_credentials_file(self):
        s = self.settings(creds={"edge_backend": BACKEND, "edge_auth": "iam"},
                          env={"ACTIONBOARD_EDGE_BACKEND": "https://env.example.invalid", "ACTIONBOARD_EDGE_AUTH": "cognito"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), ("https://env.example.invalid", "cognito"))


class ConfigKeyTrustTests(EdgeModeTestCase):
    def test_a_config_key_for_an_untrusted_host_is_ignored_with_a_warning(self):
        s = self.settings(creds={}, cfg={"edge_backend": "https://evil.example.invalid", "edge_auth": "iam"})
        self.assertEqual(s["edge_backend"], "")
        self.assertEqual(s["edge_proxy"], submit_mission.DEFAULT_EDGE_PROXY_URL)
        self.assertIn("ignoring edge_backend", self.stderr)
        self.assertNotIn("evil.example.invalid", s["endpoint"])

    def test_a_config_key_for_a_different_host_than_the_trusted_one_is_ignored(self):
        s = self.settings(creds={"edge_backend": BACKEND}, cfg={"edge_backend": "https://other.example.invalid", "edge_auth": "iam"})
        self.assertEqual(s["edge_backend"], BACKEND)
        self.assertEqual(s["edge_auth"], "cognito", "the untrusted config edge_auth is ignored too")
        self.assertIn("ignoring edge_backend", self.stderr)

    def test_a_config_key_for_the_trusted_host_is_honoured_with_its_mode(self):
        s = self.settings(creds={"edge_backend": BACKEND}, cfg={"edge_backend": BACKEND, "edge_auth": "iam"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (BACKEND, "iam"))
        self.assertEqual(self.stderr, "")

    def test_the_host_comparison_ignores_case(self):
        s = self.settings(creds={"edge_backend": BACKEND}, cfg={"edge_backend": "https://EDGE.example.invalid", "edge_auth": "agentcore-jwt"})
        self.assertEqual(s["edge_auth"], "agentcore-jwt")

    def test_a_config_edge_auth_without_a_trusted_backend_does_nothing(self):
        s = self.settings(creds={}, cfg={"edge_auth": "iam"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), ("", ""))

    def test_a_config_edge_auth_cannot_change_the_mode_of_a_backend_it_does_not_name(self):
        s = self.settings(creds={"edge_backend": BACKEND, "edge_auth": "cognito"}, cfg={"edge_auth": "iam"})
        self.assertEqual(s["edge_auth"], "cognito")
        self.assertIn("ignoring edge_auth", self.stderr)

    def test_S10_the_whole_url_is_compared_not_just_the_host(self):
        base = {"edge_backend": BACKEND + "/api"}
        for other in (BACKEND + ":8443/api", BACKEND + "/other", BACKEND, BACKEND + "/api/v2", "http://edge.example.invalid/api"):
            s = self.settings(creds=base, cfg={"edge_backend": other, "edge_auth": "iam"})
            self.assertEqual(s["edge_backend"], BACKEND + "/api", other)
            self.assertEqual(s["edge_auth"], "cognito", "an untrusted config edge_auth is ignored too: " + other)
            self.assertIn("ignoring edge_backend", self.stderr, other)

    def test_S10_equivalent_spellings_of_the_trusted_url_are_trusted(self):
        for same in (BACKEND + "/api/", "https://EDGE.example.invalid/api", "https://edge.example.invalid:443/api"):
            s = self.settings(creds={"edge_backend": BACKEND + "/api"}, cfg={"edge_backend": same, "edge_auth": "iam"})
            self.assertEqual(s["edge_auth"], "iam", same)
            self.assertEqual(self.stderr, "", same)

    def test_the_environment_backend_needs_no_prior_trust(self):
        s = self.settings(creds={}, cfg={}, env={"ACTIONBOARD_EDGE_BACKEND": BACKEND})
        self.assertEqual(s["edge_backend"], BACKEND)

    def test_non_string_config_values_are_ignored(self):
        s = self.settings(creds={"edge_backend": BACKEND}, cfg={"edge_backend": ["x"], "edge_auth": 5})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (BACKEND, "cognito"))


class ConfigureRoundTripTests(EdgeModeTestCase):
    def configure(self, *argv):
        args = commands.build_parser().parse_args(["configure", "--credentials-file", self.cred_file, *argv])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = commands.cmd_configure(args)
            except SystemExit as exc:
                return exc.code, out.getvalue() + err.getvalue()
        return code, out.getvalue() + err.getvalue()

    def saved(self):
        with open(self.cred_file, encoding="utf-8") as fh:
            return json.load(fh)

    def test_trusting_a_backend_saves_it_and_the_mode(self):
        code, _ = self.configure("--edge-backend", BACKEND + "/", "--edge-auth", "iam")
        self.assertEqual(code, 0)
        data = self.saved()
        self.assertEqual((data["edge_backend"], data["edge_auth"]), (BACKEND, "iam"))
        if os.name != "nt":
            # Windows has no POSIX modes (stat always reports 0o666); the user profile ACL protects the file there.
            self.assertEqual(oct(os.stat(self.cred_file).st_mode & 0o777), "0o600")

    def test_round_trip_trust_then_project_config_then_clear(self):
        self.configure("--edge-backend", BACKEND)
        s = self.settings(cfg={"edge_backend": BACKEND, "edge_auth": "agentcore-jwt"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (BACKEND, "agentcore-jwt"))
        code, _ = self.configure("--edge-backend", "")
        self.assertEqual(code, 0)
        self.assertNotIn("edge_backend", self.saved())
        self.assertNotIn("edge_auth", self.saved())
        s = self.settings()
        self.assertEqual(s["edge_backend"], "")
        self.assertEqual(s["edge_proxy"], submit_mission.DEFAULT_EDGE_PROXY_URL)

    def test_clearing_removes_the_mode_saved_with_the_backend(self):
        self.configure("--edge-backend", BACKEND, "--edge-auth", "iam")
        self.configure("--edge-backend", "")
        data = self.saved()
        self.assertNotIn("edge_backend", data)
        self.assertNotIn("edge_auth", data)

    def test_an_http_backend_is_refused_and_nothing_is_saved(self):
        code, output = self.configure("--edge-backend", "http://edge.example.invalid")
        self.assertNotEqual(code, 0)
        self.assertIn("https://", output)
        self.assertFalse(os.path.exists(self.cred_file))

    def test_an_auth_mode_needs_a_backend(self):
        code, output = self.configure("--edge-auth", "iam")
        self.assertNotEqual(code, 0)
        self.assertIn("--edge-backend", output)

    def test_the_auth_mode_can_be_changed_for_an_already_trusted_backend(self):
        self.configure("--edge-backend", BACKEND)
        self.assertEqual(self.configure("--edge-auth", "agentcore-jwt")[0], 0)
        self.assertEqual(self.saved()["edge_auth"], "agentcore-jwt")

    def test_only_the_three_modes_are_accepted_by_the_parser(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            commands.build_parser().parse_args(["configure", "--edge-backend", BACKEND, "--edge-auth", "magic"])

    def test_configure_does_not_print_credentials(self):
        _, output = self.configure("--edge-backend", BACKEND, "--aws-access-key-id", AWS_KEY, "--aws-secret-access-key", AWS_SECRET)
        self.assertNotIn(AWS_SECRET, output)


class EdgeRegionTests(EdgeModeTestCase):
    """The plugin user picks an ActionBoard site (bd, us) instead of typing a backend URL."""

    BD = "https://bd-edge.example.invalid"

    def setUp(self):
        super().setUp()
        sites = {"bd": dict(common.EDGE_BACKENDS["bd"], url=self.BD), "us": dict(common.EDGE_BACKENDS["us"], url="")}
        p = patch.dict(common.EDGE_BACKENDS, sites, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def configure(self, *argv):
        return ConfigureRoundTripTests.configure(self, *argv)

    def saved(self):
        return ConfigureRoundTripTests.saved(self)

    def test_the_sites_match_the_signup_regions_and_their_aws_regions(self):
        self.assertEqual(set(common.EDGE_BACKENDS), set(common.SIGNUP_REGIONS))
        self.assertEqual(common.EDGE_BACKENDS["bd"]["aws_region"], "ap-southeast-1")
        self.assertEqual(common.EDGE_BACKENDS["us"]["aws_region"], "us-east-1")

    def test_the_parser_choices_are_the_site_codes(self):
        action = next(a for a in commands.build_parser()._subparsers._group_actions[0].choices["configure"]._actions
                      if "--edge-region" in a.option_strings)
        self.assertEqual(tuple(action.choices), common.EDGE_REGION_CHOICES)

    def test_the_environment_region_selects_that_site_backend(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_REGION": "BD"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (self.BD, "cognito"))

    def test_the_environment_region_takes_an_auth_mode(self):
        s = self.settings(creds={}, env={"ACTIONBOARD_EDGE_REGION": "bd", "ACTIONBOARD_EDGE_AUTH": "iam"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (self.BD, "iam"))

    def test_a_site_without_a_deployed_backend_is_an_error_naming_the_deployed_ones(self):
        os.environ["ACTIONBOARD_EDGE_REGION"] = "us"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("United States", msg)
        self.assertIn("deployed: bd", msg)

    def test_an_unknown_site_is_an_error_listing_the_choices(self):
        os.environ["ACTIONBOARD_EDGE_REGION"] = "eu"
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("bd, us", msg)

    def test_the_region_and_a_backend_url_together_are_an_error(self):
        os.environ["ACTIONBOARD_EDGE_REGION"] = "bd"
        os.environ["ACTIONBOARD_EDGE_BACKEND"] = BACKEND
        msg = self.exits(submit_mission.resolve_settings, self.cred_file, self.config_file)
        self.assertIn("ACTIONBOARD_EDGE_REGION", msg)

    def test_configure_edge_region_trusts_that_site_backend_with_its_mode(self):
        code, _ = self.configure("--edge-region", "bd", "--edge-auth", "iam")
        self.assertEqual(code, 0)
        data = self.saved()
        self.assertEqual((data["edge_backend"], data["edge_auth"]), (self.BD, "iam"))
        s = self.settings(cfg={"edge_backend": self.BD, "edge_auth": "agentcore-jwt"})
        self.assertEqual((s["edge_backend"], s["edge_auth"]), (self.BD, "agentcore-jwt"))

    def test_configure_edge_region_for_an_undeployed_site_saves_nothing(self):
        code, output = self.configure("--edge-region", "us")
        self.assertNotEqual(code, 0)
        self.assertIn("United States", output)
        self.assertFalse(os.path.exists(self.cred_file))

    def test_configure_refuses_a_region_and_a_backend_together(self):
        code, output = self.configure("--edge-region", "bd", "--edge-backend", BACKEND)
        self.assertNotEqual(code, 0)
        self.assertIn("not both", output)

    def test_a_site_url_must_be_https(self):
        with patch.dict(common.EDGE_BACKENDS["bd"], {"url": "http://bd-edge.example.invalid"}):
            with self.assertRaises(ValueError):
                common.edge_backend_for_region("bd")


# ----------------------------------------------------------------------------------------------- edge confirm-link

class StatusRecorder(Recorder):
    """Answers every request with one HTTP status and body; non-2xx statuses are raised as HTTPError."""

    def __init__(self, status, body):
        super().__init__()
        self.status, self.body = status, body

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        raw = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode("utf-8")
        if self.status >= 400:
            raise urllib.error.HTTPError(req.full_url, self.status, "error", {}, io.BytesIO(raw))
        return FakeHTTPResponse(raw, status=self.status)


CONFIRM_CODE = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


class ConfirmLinkTests(EdgeModeTestCase):
    def setUp(self):
        super().setUp()
        self.set_aws_env()
        os.environ["AWS_REGION"] = "us-east-1"
        os.environ["ACTIONBOARD_ACCESS_TOKEN"] = ACCESS_TOKEN

    def run_cli(self, argv, opener, mode="iam", stdin=None, backend=IAM_BACKEND):
        if mode:
            os.environ["ACTIONBOARD_EDGE_BACKEND"] = backend
            os.environ["ACTIONBOARD_EDGE_AUTH"] = mode
        os.environ["ACTIONBOARD_CREDENTIALS_FILE"] = self.cred_file
        out, err = io.StringIO(), io.StringIO()
        code = 0
        stdin_ctx = patch("sys.stdin", io.StringIO(stdin)) if stdin is not None else contextlib.nullcontext()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), stdin_ctx:
            try:
                code = commands.main(["--config", self.config_file, "edge", "confirm-link"] + argv, opener=opener)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def sent(self, rec):
        (req,) = rec.requests
        return req, json.loads(req.data.decode("utf-8"))

    def test_the_code_from_the_option_is_posted_to_links_confirm_signed_in_iam_mode(self):
        rec = StatusRecorder(200, {"linked": True, "profileId": "profile-1"})
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec)
        self.assertEqual(code or 0, 0)
        self.assertEqual(out.strip(), "linked")
        req, body = self.sent(rec)
        self.assertEqual(req.full_url, IAM_BACKEND + "/links/confirm")
        self.assertEqual(body, {"code": CONFIRM_CODE})
        h = headers_of(req)
        self.assertTrue(h["authorization"].startswith("AWS4-HMAC-SHA256"))
        self.assertRegex(h["x-ab-nonce"], r"^[0-9a-f]{32}$")
        self.assertIn("x-ab-caller-proof", h)
        self.assertFalse(any(ACCESS_TOKEN in v for v in h.values()), "no ActionBoard token is sent")

    def test_the_code_from_standard_input_works_and_is_trimmed(self):
        rec = StatusRecorder(200, {"linked": True})
        code, out, _ = self.run_cli([], rec, stdin="  %s  \nsecond line is ignored\n" % CONFIRM_CODE)
        self.assertEqual(code or 0, 0)
        self.assertEqual(self.sent(rec)[1], {"code": CONFIRM_CODE})
        self.assertEqual(out.strip(), "linked")

    def test_an_option_wins_over_standard_input(self):
        rec = StatusRecorder(200, {"linked": True})
        self.run_cli(["--code", CONFIRM_CODE], rec, stdin="SOMETHINGELSE\n")
        self.assertEqual(self.sent(rec)[1]["code"], CONFIRM_CODE)

    def test_agentcore_jwt_mode_confirms_with_the_jwt(self):
        os.environ["ACTIONBOARD_EDGE_JWT"] = FAKE_JWT
        rec = StatusRecorder(200, {"linked": True})
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec, mode="agentcore-jwt", backend=BACKEND)
        self.assertEqual(code or 0, 0)
        req, _ = self.sent(rec)
        self.assertEqual(req.full_url, BACKEND + "/links/confirm")
        self.assertEqual(headers_of(req)["authorization"], "Bearer " + FAKE_JWT)
        self.assertNotIn(FAKE_JWT, out + err)

    def test_the_wrong_mode_exits_2_and_sends_nothing(self):
        for mode in ("cognito", None):
            rec = StatusRecorder(200, {"linked": True})
            if mode is None:
                for name in ("ACTIONBOARD_EDGE_BACKEND", "ACTIONBOARD_EDGE_AUTH"):
                    os.environ.pop(name, None)
            code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec, mode=mode, backend=BACKEND)
            self.assertEqual(code, 2, mode)
            self.assertIn("iam or agentcore-jwt", err)
            self.assertEqual(rec.requests, [])
            self.assertNotIn(CONFIRM_CODE, out + err)

    def test_a_403_prints_only_the_error_code_and_exits_1(self):
        rec = StatusRecorder(403, {"error": "confirm_failed", "detail": "secret-detail-not-to-print"})
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec)
        self.assertEqual(code, 1)
        self.assertIn("confirm_failed", err)
        self.assertNotIn("linked", err.replace("link not confirmed", ""))
        self.assertNotIn("secret-detail-not-to-print", out + err)
        self.assertNotIn(CONFIRM_CODE, out + err)
        self.assertEqual(out, "")

    def test_a_409_prints_only_the_error_code_and_exits_1(self):
        rec = StatusRecorder(409, {"error": "caller_already_linked"})
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec)
        self.assertEqual(code, 1)
        self.assertIn("caller_already_linked", err)
        self.assertNotIn(CONFIRM_CODE, out + err)
        self.assertEqual(out, "")

    def test_a_non_json_denial_still_reports_a_code_and_never_the_body(self):
        rec = StatusRecorder(403, b"<html>secret-body-not-to-print</html>")
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec)
        self.assertEqual(code, 1)
        self.assertIn("confirm_failed", err)
        self.assertNotIn("secret-body", out + err)

    def test_other_statuses_report_the_status_only(self):
        rec = StatusRecorder(502, {"error": "upstream_unavailable"})
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], rec)
        self.assertEqual(code, 1)
        self.assertIn("502", err)
        self.assertEqual(out, "")

    def test_the_code_is_never_printed_in_any_outcome(self):
        for status, body in ((200, {"linked": True}), (403, {"error": "confirm_failed"}), (409, {"error": "caller_already_linked"}), (500, {})):
            _, out, err = self.run_cli(["--code", CONFIRM_CODE], StatusRecorder(status, body))
            self.assertNotIn(CONFIRM_CODE, out + err, status)
            self.assertNotIn(AWS_SECRET, out + err)
            self.assertNotIn(AWS_SESSION, out + err)

    def test_no_code_at_all_is_an_error_that_sends_nothing(self):
        rec = StatusRecorder(200, {"linked": True})
        code, out, err = self.run_cli([], rec, stdin="\n")
        self.assertNotEqual(code, 0)
        self.assertIn("--code", err)
        self.assertEqual(rec.requests, [])

    def test_a_network_error_is_reported_without_the_code(self):
        def broken(req, timeout=None):
            raise urllib.error.URLError("connection refused")
        code, out, err = self.run_cli(["--code", CONFIRM_CODE], broken)
        self.assertNotEqual(code, 0)
        self.assertNotIn(CONFIRM_CODE, out + err)

    def test_the_command_exists_in_the_parser(self):
        args = commands.build_parser().parse_args(["edge", "confirm-link", "--code", CONFIRM_CODE])
        self.assertEqual((args.subcommand, args.edge_command, args.code), ("edge", "confirm-link", CONFIRM_CODE))


# ----------------------------------------------------------------------------------------------- python 3.9

class Python39CompatibilityTests(unittest.TestCase):
    def parse(self, path):
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        try:
            ast.parse(source, filename=path, feature_version=(3, 9))
        except SyntaxError as exc:
            self.fail("%s is not valid Python 3.9: %s (line %s)" % (os.path.relpath(path, ROOT), exc.msg, exc.lineno))

    def test_every_changed_python_file_parses_as_python_3_9(self):
        paths = [os.path.join(CLI_DIR, name) for name in ("common.py", "auth.py", "api.py", "aws_auth.py", "commands.py", "storage.py")]
        paths += [os.path.abspath(__file__), os.path.join(ROOT, "packages", "actionboard-mcp", "tests", "sandbox", "sandbox_acceptance.py")]
        for path in paths:
            self.assertTrue(os.path.exists(path), path)
            self.parse(path)

    def test_the_whole_cli_package_parses_as_python_3_9(self):
        for name in sorted(os.listdir(CLI_DIR)):
            if name.endswith(".py"):
                self.parse(os.path.join(CLI_DIR, name))

    def test_the_new_module_uses_only_the_standard_library_at_import_time(self):
        with open(os.path.join(CLI_DIR, "aws_auth.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        top_level = {n.names[0].name.split(".")[0] for n in tree.body if isinstance(n, ast.Import)}
        top_level |= {(n.module or "").split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom)}
        self.assertTrue(top_level <= set(sys.stdlib_module_names if hasattr(sys, "stdlib_module_names") else top_level) | {""}, top_level)
        self.assertNotIn("botocore", top_level, "botocore is an optional extra, imported lazily")

    def test_botocore_is_only_an_optional_extra(self):
        with open(os.path.join(ROOT, "packages", "actionboard-mcp", "pyproject.toml"), encoding="utf-8") as fh:
            text = fh.read()
        deps = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.M | re.S).group(1)
        self.assertNotIn("botocore", deps)
        self.assertRegex(text, r"(?m)^aws\s*=\s*\[\"botocore")


if __name__ == "__main__":
    unittest.main()
