# ADR 0002 — Edge auth on Lambda Web Functions: endpoint type, setting names, caller identity

- Status: proposed (awaiting operator confirmation at the mission checkpoint)
- Date: 2026-12-05

## Context

The plugin reaches ActionBoard through an edge that serves `POST /graphql` and `POST /s3/sign`. The mission adds an AWS-hosted backend on Lambda Web Functions behind CloudFront, reachable by signed-in users, by IAM roles and by Amazon Bedrock AgentCore agents, without changing the AppSync API, its resolvers, or the existing Cognito user pool settings. The reconstructed route contract is in `docs/edge-auth/route-contract.md`. This ADR records three decisions: D2 (endpoint type), D3 (setting names) and D4 (how IAM and AgentCore callers prove which profile they act for, and how that proof stays fresh).

### What the client code shows about AppSync identity

- Application calls carry a Cognito token: a Pod ID token for Board and Pod work, and a main-pool token for the sign-in, Pod listing, Pod token exchange and profile operations (`route-contract.md` sections 2.2 and 2.3). The Pod ID token carries a `custom:profileId` claim (`cli/auth.py:644-646`) and its `sub` is the user ID used for goals (`cli/pod_services.py:313-318`).
- The profile lookup `assistprofile_getMyProfile` is documented in code as taking the main token because the Pod pool's keys are not trusted for it (`cli/operations.py:938`). So the resolvers, or the layer in front of them, distinguish at least two user pools.
- Direct mode sends an `x-api-key` header plus `Authorization: Bearer <token>`; edge mode sends no API key (`cli/api.py:117-122`). Which AppSync authorization mode checks the bearer token, and whether the current edge adds a credential of its own when it forwards, cannot be known from client code. The schema capture in `tests/contract/` only validates the plugin's documents against introspection (`check_live_schema.py:26-34`); it does not capture auth directives or claims.
- Token lifetimes: main and Pod tokens default to 3600 seconds when the server omits `expiresIn` (`cli/auth.py:434`, `652`). Actual lifetimes come from the tokens' `exp` claim and cannot be determined from the client. Google and LinkedIn sessions cannot be renewed: `auth_refreshToken` is refused for them and the plugin says so (`cli/auth.py:458-460`, `522-530`). Renewal of other sessions goes through the `auth_refreshToken` mutation (`cli/auth.py:463-519`).

Conclusion: a resolver sees a Cognito user token. A backend cannot make AppSync treat a request as "profile X" without presenting a token that Cognito issued for that user, unless AppSync or the pool is changed, which is out of scope. Every option for D4 is therefore a way to obtain or hold a valid Cognito token for the linked profile.

### What the AWS documentation says (verified 2026-12-05)

Each fact cites the page it comes from.

1. **Programming model.** A Web Function is a standard HTTP server, not a handler. "Your application must start an HTTP server that listens on the host and port specified by the `AWS_LAMBDA_HTTP_ENDPOINT` environment variable" and must begin listening within 10 seconds. Node.js loads `index.js` at the package root by default. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-nodejs.html and https://docs.aws.amazon.com/lambda/latest/dg/web-functions-configuration.html
2. **Packaging.** A revision is a .zip stored in a versioned Amazon S3 bucket and referenced by bucket, key and optional object version; the entry file and all dependencies go in the package; Web Functions run only on Arm64. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-configuration.html The bucket needs a policy that lets the Lambda service principal read objects and versions. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-create.html
3. **Runtimes.** `nodejs24.x` and `nodejs26.x` are Supported. `python3.15` is in public preview, "not covered by the Lambda SLA or Technical Support", and not for production. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-runtimes.html The Python guide describes ASGI/WSGI apps in `main.py` exposed as `app`. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-python.html
4. **Region availability.** Not documented in the pages read (the Web Functions overview, runtimes, endpoints, replication, quotas and creation pages). The quotas page names Regions only for other features. The operator must confirm the chosen home Region by creating a Web Function there. Pages: https://docs.aws.amazon.com/lambda/latest/dg/web-functions.html, https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html
5. **Endpoint types.** `HomeRegion`, `MultiRegion` and `PerRegion`; type and Regions cannot change after creation; `LatestRevision` auto-deployment exists only for `HomeRegion`; `MultiRegion` replication of policy and code is eventually consistent. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-endpoints.html and https://docs.aws.amazon.com/lambda/latest/dg/web-functions-endpoint-replication.html
6. **CloudFront OAC and SigV4a.** The CloudFront guide for Web Function origins says a `MultiRegion` (global) endpoint is supported with `SigningProtocol: sigv4a` and a regional endpoint with `sigv4`; both need `SigningBehavior: always-amz-auth` and `OriginAccessControlOriginType: lambda`; a global endpoint that routes to an opt-in Region returns 403; Lambda@Edge origin request and response triggers are not supported on these behaviours. https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-lambda-web.html This resolves the open question in brief constraint 5: OAC can sign for `MultiRegion`.
7. **Endpoint auth.** `IamAuth` requires SigV4 (SigV4a for `MultiRegion`) with service name `lambda` and `X-Amz-Content-SHA256`; Lambda removes the `Authorization` header after validating; behind CloudFront a non-AWS `Authorization` value is passed through; `ApplicationManaged` authenticates nothing and does not evaluate the resource-based policy. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-endpoint-access-control.html
8. **Headers added by Lambda.** Only `lambda-web-request-id` and `lambda-web-endpoint-name`; no caller identity. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-http.html
9. **CloudFormation resources.** `AWS::Lambda::WebFunction` (only `FunctionName` and `Tags`), `AWS::Lambda::WebFunctionRevision` (immutable; every property change needs replacement) and `AWS::Lambda::WebFunctionEndpoint` (`AuthType` updates without interruption; `EndpointName`, `EndpointType`, `Regions` and `FunctionName` need replacement). https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-webfunction.html , https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-webfunctionrevision.html , https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-webfunctionendpoint.html
10. **Resource-based policy in CloudFormation.** `AWS::Lambda::ResourcePolicy` accepts a web function ARN (pattern `...:web-function/<name>`, no wildcards) and takes the whole `PolicyDocument`. https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-lambda-resourcepolicy.html A Web Function has one policy and `PutResourcePolicy` replaces it, so every statement must live in one `ResourcePolicy` resource. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-endpoint-access-control.html A policy that grants access to an unspecified set of principals is rejected; a statement for `cloudfront.amazonaws.com` is valid only because it constrains `aws:SourceArn`. https://docs.aws.amazon.com/lambda/latest/dg/web-functions-permissions.html
11. **CDK.** The CDK L1 constructs `CfnWebFunction`, `CfnWebFunctionRevision` and `CfnWebFunctionEndpoint` are absent from `aws-cdk-lib` 2.272.0 and present in 2.273.0 (checked by reading the `aws_lambda` module of both published Python wheels). So the minimum is 2.273.0; the brief's 2.278.0 is an example of a version that has them, not the minimum. The API reference lists them at https://docs.aws.amazon.com/cdk/api/v2/docs/aws-cdk-lib.aws_lambda.CfnWebFunctionEndpoint.html (Context7 reports "type last changed v2.273.0"). The policy uses the existing `CfnResourcePolicy`.

### Findings that contradict the brief or the plan

- **D1 (Python handlers) rests on a preview runtime.** The only Python runtime for Web Functions is `python3.15`, in public preview (fact 3). Production handlers should be Node.js 24 on `nodejs24.x`, or the operator accepts a preview runtime for both Web Functions. The CDK app can stay in Python. Handler tests then run with Node's built-in test runner, not unittest.
- **Constraint 15 is not enough for acting on behalf of a profile.** A Cognito client-credentials token identifies an app client, not a user, so it has no `custom:profileId` and no user `sub`. It can authenticate an AgentCore agent to the backend, but it cannot make AppSync see a profile (D4 below).
- **Adding a callback URL to the Cognito app client is a pool change.** The plugin's current hosted login redirects to `DEFAULT_OAUTH_CALLBACK_URL`, a callback registered with the app client (`cli/common.py:28-30`). A new login Web Function that runs the OAuth code flow itself needs its own registered callback, or has to reuse that existing callback with a `state` it controls. Either way the owners of the pool must agree (open question 2).

## D2 — Endpoint type

### Decision

The backend endpoint is a `HomeRegion` endpoint with `IamAuth` behind CloudFront, using an OAC with `SigningProtocol: sigv4`. The login endpoint is also `HomeRegion`, `ApplicationManaged`.

### Rejected alternatives

- **`MultiRegion`.** OAC does support it (fact 6), so this is a choice, not a limit. Rejected because: (a) direct IAM callers would have to sign with SigV4a, which needs asymmetric ECDSA signing that the Python standard library does not provide, so the plugin's stdlib signer in `storage.py` could not be reused (brief constraint 16) and the `[aws]` extra would need `botocore` with its CRT signer for every IAM caller; (b) policy changes replicate eventually with no completion signal (fact 5); (c) `LatestRevision` auto-deployment and egress connectors are unavailable; (d) AppSync, the STS endpoint and the Pod buckets are not multi-Region in this design, so the lower latency has no payoff; (e) opt-in Regions break signing.
- **`PerRegion`.** Adds one domain per Region with no routing benefit, and still needs the same replication and policy handling.
- **Lambda@Edge.** Not needed. The only viewer-side need found was the `Authorization` pass-through, which OAC with `always-amz-auth` already provides, and Lambda@Edge origin triggers are unsupported with these origins (fact 6).

### Consequences

- The endpoint type and Region cannot change later; a move to another type means a new endpoint and a migration of the CloudFront origin (fact 5). A `PerRegion` or `MultiRegion` endpoint can be added later next to this one without touching callers that use the CloudFront domain.
- Region availability of Web Functions is not documented (fact 4). The operator's chosen home Region must be checked by a dev deployment before the stack is built around it.
- The resource-based policy is a single `AWS::Lambda::ResourcePolicy` on the function ARN holding every statement (CloudFront with `aws:SourceArn`, and the caller roles). No other stack may write a policy for the same function (fact 10).
- Handlers use `nodejs24.x` unless the operator accepts the preview Python runtime. Revisions need a versioned bucket with a policy for the Lambda service principal; the default CDK asset bucket is not shown to satisfy this, so the CDK app owns a bucket (not verified, to confirm in R1).

## D3 — Setting names

### Decision

One environment variable selects the backend and gives its URL, and one companion variable selects the mode:

| | Environment variable | `config.json` key | Values |
|---|---|---|---|
| Backend base URL | `ACTIONBOARD_EDGE_BACKEND` | `edge_backend` | `https://` URL. Unset or empty means today's edge and today's code path |
| Auth mode | `ACTIONBOARD_EDGE_AUTH` | `edge_auth` | `cognito` (default once a backend is set), `iam`, `agentcore-jwt` |

The names extend the existing `ACTIONBOARD_EDGE_PROXY_URL` and `edge_proxy_url` family (`cli/auth.py:74`). The resolution order is the one used for the other settings: argument, environment, `config.json`, credentials file (`cli/auth.py:62-104`). Setting both `ACTIONBOARD_EDGE_BACKEND` and `ACTIONBOARD_EDGE_PROXY_URL` is an error.

### Rejected alternatives

- **Reuse `ACTIONBOARD_EDGE_PROXY_URL` for the new URL.** Cannot select an auth mode, and "unset means today" would blur with an operator who already overrides the Worker URL. Also hides the switch.
- **One variable that encodes both, such as `iam:https://...`.** Harder to validate, to document and to read in a config file.
- **A boolean such as `ACTIONBOARD_USE_AWS_EDGE`.** Needs a second setting for the URL anyway.
- **Infer the mode from the environment (for example, detect an AWS role).** A plugin that silently changes how it authenticates depending on ambient credentials is surprising and risky, and the existing code already refuses to let an unrelated `~/.aws` profile move traffic (`cli/auth.py:153-157`).

### Consequences

- Unset gives exactly the current behaviour: none of the new branches run (`route-contract.md` section 6).
- `config.json` is a project file, and missions and repositories are untrusted input. A project that sets `edge_backend` could send a user's tokens to a host of its choice. The key is therefore honoured only when its host equals the host stored in the user's own credentials file, written by `configure` or by a first sign-in that the user confirmed. Otherwise the plugin ignores it and says so. This is a deliberate tightening compared with the other `config.json` keys.
- `iam` and `agentcore-jwt` need the optional `actionboard-mcp[aws]` extra only where botocore is needed; `cognito` mode adds no dependency (brief constraint 16).
- The sign-in page URL in the new mode comes from the backend (a login URL published by the stack), with `ACTIONBOARD_LOGIN_URL` still able to override it.

## D4 — Caller identity for IAM roles and AgentCore agents, and the refresh model

### Decision

**Proof of profile, IAM path (direct SigV4, and AgentCore through its execution role).** Lambda's SigV4 check says the caller may invoke the endpoint but does not say who it is, and it removes `Authorization` (facts 7 and 8). The backend therefore asks the caller for a second proof in its own header, `X-AB-Caller-Proof` (named `X-Edge-Caller-Proof` until 2026-12-08, when the first deploy showed that CloudFront reserves the `X-Edge-` prefix): a presigned `sts:GetCallerIdentity` request for the regional STS endpoint, signed with the same credentials, with `X-Amz-Expires` of 60 seconds or less and a signed header that names the backend's own domain (the audience), as in the EKS and Vault IAM patterns. The backend validates the URL shape (host is a regional STS host from an allow-list, action is `GetCallerIdentity`, audience header present and equal to its own domain, expiry within the limit), forwards it to STS, and takes the returned ARN. An `assumed-role` ARN is normalised to the role ARN. The role ARN is then looked up in the authorization map, which yields exactly one profile ID. No match means 403.

**Proof of profile, JWT path (AgentCore Identity through CloudFront).** The agent sends a Cognito JWT in `Authorization`. The backend verifies signature, issuer, expiry and `client_id` against the pool's JWKS and looks up the app client ID, and the agent's `sub` when present, in the authorization map.

**Acting for the profile, all linked callers.** The map entry is created at link time by a signed-in user through the login page, and it holds a per-link Cognito refresh token for that user, encrypted with a customer managed KMS key. At request time the backend exchanges it at the Cognito token endpoint for the user's tokens (not through the `auth_refreshToken` resolver) and uses those tokens as in section 2 of the contract: the main token for pod-level operations and the exchange, the Pod ID token for the rest. Tokens are cached in memory for less than their lifetime and never logged. A link is time-boxed (default 30 days, set in CDK context), and the user can delete it from the login page.

**Human users.** Unchanged. The plugin keeps its own tokens as today, the backend only validates and forwards them, and holds nothing for them.

### Options considered

| Option | Security | Lifetime | Verdict |
|---|---|---|---|
| A. The caller carries a copy of the user's tokens | Anyone who reads the agent's environment or logs gets the user | About 1 hour for Google and LinkedIn sessions, since they cannot be renewed (`cli/auth.py:522-530`); the plugin's own renewal does not apply to a role | Rejected as the model. Kept only as a manual fallback. |
| B. Backend holds a per-link refresh token (recommended) | Secrets concentrated in one KMS-protected store; mitigated with encryption, a narrow read role, rotation, per-link expiry and revocation | As long as Cognito honours the refresh token. Not determinable from client code | Recommended |
| C. Machine-to-machine client credentials | Clean for authenticating a service | Long | Rejected for acting as a profile: the token has no user (`sub`) and no `custom:profileId`. Kept only to authenticate the AgentCore JWT path (constraint 15) |
| D. Backend calls AppSync with its own credential and asserts the profile | Weakest trust model | n/a | Rejected: needs AppSync or resolver changes (brief Out of Scope 2). Unknown whether the current Worker does this |
| E. Cognito admin or custom-auth flows to mint user tokens | Strong server control | Long | Rejected: needs pool changes (triggers, flows) |
| F. Role ARN header or a profile token alone as the IAM proof | Header is forgeable; a token alone is a bearer copy not bound to the role | n/a | Rejected |
| G. Signed `GetCallerIdentity` plus the profile token | Defence in depth | Token expires in about an hour so the proof dies | Rejected: the profile token adds nothing that the link does not already bind |

### Refresh model for constraint 9

- The backend refreshes with the Cognito refresh grant on the same public app client the plugin already uses (`DEFAULT_COGNITO_CLIENT_ID`), so no resolver is involved. The AppSync refusal for Google and LinkedIn sessions (`cli/auth.py:522-530`) applies to the `auth_refreshToken` mutation. Whether the pool's app client lets a refresh token minted through the hosted login renew federated sessions, and how long that refresh token lives, is not knowable from the client and must be confirmed by the pool's owners (open question 1). If it is refused for federated users, then for those profiles a link lasts only as long as the session (about an hour) and the docs must say so; for email and password profiles the link lasts until the refresh token or the link expires.
- Presigned file URLs are signed with STS sessions that outlive the URL they issue (constraint 8), independent of the Cognito token lifetime.

### Consequences

- The backend becomes a store of per-user refresh tokens. This raises the stakes of the backend's own IAM, KMS key policy and logging, and has to be in the threat model. The store must be deny-by-default and keyed by profile ID.
- The AgentCore JWT path depends on the pool's owners adding a machine-to-machine app client (constraint 15). If they cannot, the IAM path covers AgentCore agents and the docs say so.
- Each replayable proof (the presigned STS request) is valid for at most 60 seconds, which needs a replay cache or an accepted short window. The backend calls only allow-listed STS hosts, to rule out server-side request forgery.
- No AppSync, resolver or existing Cognito setting changes are required, with two possible exceptions that need the pool's owners: the callback URL for the login page (open question 2) and the machine-to-machine client.

## Open questions for the operator

1. Does the pool's app client issue refresh tokens through the hosted login for Google and LinkedIn users, how long are they valid, and may the backend use the refresh grant against that client? If not, linked callers for federated profiles last about an hour.
2. May the login Web Function use its own OAuth callback URL on the existing app client, or must it reuse the current callback with a `state` allow-list? Either changes or depends on pool settings.
3. Which AppSync authorization mode checks the bearer token, and does the current edge add a credential of its own when forwarding? This decides whether option D was ever in play and how the backend should forward.
4. Is the Python 3.15 preview runtime acceptable, or do the handlers move to Node.js 24? This changes D1 and the tests.
5. Is Web Functions available in the chosen home Region (the documentation does not list Regions)?
6. May the backend keep per-user refresh tokens at all, given the concentration of secrets? If not, linked callers fall back to option A and the AgentCore story is limited accordingly.
