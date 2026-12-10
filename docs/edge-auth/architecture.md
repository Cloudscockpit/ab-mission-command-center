# Edge auth architecture

Status: opt-in AWS auth backend. The current edge keeps serving every user until a separate cutover decision (see `cutover.md`). The route shapes are in `route-contract.md`, and the reasoning behind the caller model is in `docs/adr/0002-edge-auth-caller-identity.md`. The CDK app is in `infra/edge-auth/`.

## What it is

An AWS-hosted backend for the ActionBoard plugin. It serves the same two routes as the current edge (`POST /graphql` and `POST /s3/sign`), adds `POST /links/confirm` for linked callers, and adds a sign-in and link-management page under `/auth/*`. It accepts three kinds of caller:

- **`cognito`**: a person signed in through the plugin, with Cognito tokens.
- **`iam`**: an IAM role (for example an Amazon Bedrock AgentCore agent's execution role) that proves its identity with a signed STS request.
- **`agentcore-jwt`**: an AgentCore agent that presents a Cognito machine-to-machine JWT.

The backend never changes AppSync, its resolvers or the existing Cognito pool settings. It forwards GraphQL to AppSync with the same tokens the current edge forwards, and it signs S3 file transfers only with short-lived STS credentials.

## Components

| Component | What it is | Auth |
|---|---|---|
| CloudFront distribution | One public domain. The default behavior goes to the backend, `/auth/*` goes to the login function. Authenticated responses are never cached. | Viewer: HTTPS only. Origin to backend: origin access control (OAC) with `SIGV4_ALWAYS_AMZ_AUTH`. |
| Backend Web Function | `nodejs24.x` on Arm64, `HomeRegion` endpoint, one `prod` endpoint. Serves `POST /graphql`, `POST /s3/sign` and `POST /links/confirm`. | Endpoint auth type `IamAuth`. One `AWS::Lambda::ResourcePolicy` allows `cloudfront.amazonaws.com` to call `lambda:InvokeWebFunctionEndpoint` on the endpoint only when `aws:SourceArn` is this distribution, plus one statement for each principal in the optional context list `crossAccountCallerPrincipals` (exact role ARNs or account IDs, no wildcards). |
| Login Web Function | Same runtime and endpoint type. Serves `/auth/login`, `/auth/callback`, `/auth/exchange`, `/auth/links`, `/auth/links/add`, `/auth/links/revoke` and `/auth/links/cancel`. | Endpoint auth type `ApplicationManaged`: it is public at its own domain, so its code owns all auth (PKCE, `state`, CSRF, redirect allow-list). |
| Link table | One DynamoDB table (`pk`, TTL attribute `expiresAt`, global secondary index `byOwner` on `ownerSub`), on-demand billing, point-in-time recovery. Holds link items, pending link items, proof replay items and login session items. | Encrypted with the customer managed KMS key. Only the two execution roles have table actions, each limited by `dynamodb:LeadingKeys` (below). |
| KMS key | Customer managed, rotation on. Encrypts linked refresh tokens (application level, with an encryption context of `profileId` and `pk`) and the table at rest. | Key policy: the login role may only `kms:Encrypt`, the backend role may only `kms:Decrypt` (both need the `profileId` and `pk` context keys), DynamoDB may use the key `kms:ViaService` for table encryption, and everyone else is denied. |
| Presign role | Assumed by the backend for every `/s3/sign` call. Allows `s3:GetObject` and `s3:PutObject` only on the Pod bucket pattern under the allowed key prefixes. | Trusts only the backend execution role, and only with a `profileId` session tag. The backend adds an inline session policy that narrows each session to one action on one object. |
| Revision bucket | Versioned S3 bucket with the bundled handler zips. | Block public access, TLS only, readable by the Lambda service in this account. |
| AppSync and Cognito | Existing services, owned by others. | Unchanged. The only pool changes this design needs are listed in `runbook.md` (prerequisites). |

Table permissions, all limited by `dynamodb:LeadingKeys` and none on other prefixes:

| Role | Allowed |
|---|---|
| Login | `PutItem` on `session#*` and `pending#*`; `DeleteItem` on `link#*`, `session#*` and `pending#*`; `GetItem` on `session#*` and `pending#*`; `Query` only on the `byOwner` index; `kms:Encrypt`. It never writes `link#*` items. |
| Backend | `GetItem` on `link#*`; `GetItem` and `DeleteItem` on `pending#*`; `PutItem` on `link#*` (only through the confirmation transaction) and on `proof#*`; `kms:Decrypt`; `sts:AssumeRole` and `sts:TagSession` on the presign role. |

The backend's origin request policy forwards no cookies. The login behavior forwards cookies, because the login page needs them.

Every resource is tagged `Project`, `Environment` and `Owner`. Log groups have an explicit retention.

## Diagram

```mermaid
flowchart LR
  subgraph callers [Callers]
    P[Person: plugin in cognito mode]
    R[IAM role or AgentCore execution role: iam mode]
    A[AgentCore agent with a JWT: agentcore-jwt mode]
    B[Browser: link management]
  end

  CF[CloudFront distribution]
  subgraph aws [Edge auth stack]
    BE["Backend Web Function (IamAuth)"]
    LG["Login Web Function (ApplicationManaged)"]
    T[(Link table)]
    K[KMS key]
    PR[Presign role]
  end
  AS[AppSync API]
  CG[Cognito user pool and hosted login]
  S3[Pod buckets]
  STS[Regional STS]

  P -- "/graphql, /s3/sign" --> CF
  A -- "Authorization: Bearer JWT" --> CF
  P -- "/auth/login, /auth/exchange" --> CF
  B -- "/auth/links" --> CF
  CF -- "OAC, SigV4" --> BE
  CF -- "no signing" --> LG
  R -- "SigV4 for service lambda, direct to endpoint domain" --> BE

  BE --> T
  BE -- Decrypt --> K
  BE -- "GetCallerIdentity proof" --> STS
  BE -- "refresh grant" --> CG
  BE -- "forward GraphQL" --> AS
  BE -- "AssumeRole with session policy" --> PR
  PR -. "presigned URL" .-> S3
  LG -- "authorization code flow" --> CG
  LG -- "PutItem, Query, DeleteItem" --> T
  LG -- Encrypt --> K
  T --- K
```

## Request flow by caller type

All three flows end in the same two routes. The backend is deny by default: any route, method, caller type or header it does not recognize ends in a short JSON error (`{"error": "<code>"}`) with 400, 403, 404 or 502, and every request writes one structured log line.

### `cognito` (a person)

1. The plugin signs in through `<backend>/auth/login` (PKCE challenge, `state`, port 3000 or 3001, `intent=signin`). The login function runs the Cognito hosted-login authorization-code flow, then redirects only to `http://localhost:<port>/actionboard-cli/callback` with a one-time code. The plugin redeems the code with `POST /auth/exchange` and its PKCE verifier and receives `{tokens, user}`. Tokens never appear in a URL.
2. For `POST /graphql` and `POST /s3/sign` the plugin sends the tokens as it does to the edge Worker today (route contract, section 2), in `Authorization` and a token header. Only the token header's name differs: `X-AB-Auth` instead of `X-Edge-Auth`, because CloudFront reserves every `X-Edge-*` name in cache and origin request policies (route contract, section 5). Through CloudFront both headers reach the backend.
3. **Caller proof:** the backend verifies the `X-AB-Auth` token as a main-pool Cognito access token (`aws-jwt-verify`, token use `access`). A token from one of the machine-to-machine clients is refused here, so an agent token cannot pose as a person.
4. The backend picks the operation class from the GraphQL root field. Upstream to AppSync, main-class operations carry the main token in both `Authorization` and `X-Edge-Auth`, and Pod-class operations carry the Pod token in `Authorization` and the main token in `X-Edge-Auth`. That call does not go through CloudFront, so it keeps the `X-Edge-Auth` name. Sign-in operations are forwarded with no token.
5. For `/s3/sign` the backend resolves the profile ID (the `custom:profileId` claim, else `assistprofile_getMyProfile`), and then applies the S3 rules below.

### `iam` (an IAM role)

1. The caller sends requests straight to the backend endpoint domain (not CloudFront), signed with SigV4 for service `lambda` with `X-Amz-Content-SHA256`. Lambda checks the signature and the caller's `lambda:InvokeWebFunctionEndpoint` permission, and removes the `Authorization` header before the function sees the request.
2. Lambda does not tell the function who signed, so the caller adds a second proof. **Caller proof:** `X-AB-Caller-Proof` is a presigned `sts:GetCallerIdentity` URL for a regional STS host, valid for 60 seconds or less, with `x-ab-audience` and `x-ab-nonce` among its signed headers. `X-AB-Audience` carries the endpoint domain and `X-AB-Nonce` the random nonce.
3. The backend checks, in order: the audience equals the request `Host`; the proof is an `https` URL with no port or credentials, on `sts.<region>.amazonaws.com` for a Region in `EDGE_AUTH_STS_REGIONS`, path `/`, action `GetCallerIdentity`, with no duplicate parameters; `X-Amz-Expires` is 1 to 60 and the proof is neither expired nor from the future; the signed headers are exactly `host;x-ab-audience;x-ab-nonce`, and `X-AB-Nonce` is 32 lowercase hex characters (16 random bytes, new for every request, so two proofs made in the same second still differ); the credential scope matches the Region and `sts`.
4. The backend calls the STS URL, forwarding `x-ab-audience` and `x-ab-nonce` (redirects refused, 10-second timeout). Only an `assumed-role` ARN is accepted.
5. **Replay guard:** only after STS has accepted the proof, the backend writes `proof#<sha256 of the signature>` to the link table with a conditional put (`attribute_not_exists(pk)`) and a 120-second TTL. A second use of the same proof gets 403 (`proof_replayed`), and a fake proof that STS rejects costs no table write. The session name is dropped, so every session of a role maps to `link#iam-role#arn:aws:iam::<account>:role/<role-name>` (without the role path).
6. **Acting for a profile:** the backend reads that link item (consistent read), checks `expiresAt`, decrypts the refresh token with KMS (context `profileId` and `pk`), refreshes at the Cognito token endpoint (`grant_type=refresh_token`, the public app client), and uses the resulting tokens. Main-class operations use the refreshed main token. Pod-class operations need `X-AB-Pod-Id`; the backend does the Pod token exchange itself (`pods_createExchangeCode`, then `pods_consumeExchangeCode`) and sends the Pod token in `Authorization` and the main token in `X-AB-Auth`. Tokens are cached in memory for less than their lifetime.
7. A role with no link, an expired link or a failed refresh gets 403 (`not_linked`, `link_expired`, `confirm_failed`, `caller_already_linked`, `link_refresh_failed`).

### `agentcore-jwt` (an AgentCore agent with a JWT)

1. An AgentCore Identity OAuth2 credential provider obtains a Cognito client-credentials token for the machine-to-machine app client. The agent sends it as `Authorization: Bearer <JWT>` with `X-AB-Pod-Id`, through CloudFront.
2. **Caller proof:** the backend verifies the JWT against the pool's keys with token use `access`, restricted to the clients in `EDGE_AUTH_M2M_CLIENT_IDS`. The `client_id` claim picks the link `link#oauth-client#<app client ID>`. A client-credentials token carries no user, so it only identifies the agent.
3. Acting for a profile works as in step 6 of the `iam` flow, from the link that a signed-in user created for that app client.

This path needs the pool owners to add a machine-to-machine app client. Without it, AgentCore agents use the `iam` path.

## How linked callers act for a profile

A link is the only way an IAM role or an app client acts for a profile, and it becomes active only when the caller itself confirms it. The steps:

1. A signed-in user starts the link in the browser at `/auth/links` (`POST /auth/links/add`, protected by a CSRF token and an `Origin` check). Only a role ARN, or an app client ID listed in `EDGE_AUTH_M2M_CLIENT_IDS`, is accepted. There is no plugin-initiated link flow.
2. The browser goes through a fresh hosted login, which must finish as the same account. The login function captures that user's Cognito refresh token on the server, encrypts it with the KMS key (context `profileId` and the final `link#...` key) and writes a **pending** item `pending#<sha256 of the code>` with `callerPk`, `profileId`, `ownerSub`, `refreshTokenCiphertext`, `createdAt` and an `expiresAt` 15 minutes ahead. It shows a one-time confirmation code (20 random bytes, base32, 32 characters) once, on that page. The code is never logged or stored in plain text.
3. The role or agent runs `actionboard-cli edge confirm-link` (`--code` or standard input) in `iam` or `agentcore-jwt` mode within 15 minutes. That sends `POST /links/confirm` with `{"code": "<code>"}`, authenticated as the caller. It is the only route an authenticated but unlinked caller may use.
4. The backend checks that the resolved caller key equals the pending item's `callerPk`, then runs one DynamoDB transaction: it writes the link item (`profileId`, `ownerSub`, `refreshTokenCiphertext`, `createdAt`, `expiresAt` 30 days ahead by default, `EDGE_AUTH_LINK_TTL_DAYS`) and deletes the pending item. The put is refused if another owner holds an active link; an expired link that DynamoDB has not yet removed does not block it.
5. Responses of `/links/confirm`: 200 `{"linked": true, "profileId": "<id>"}`; 403 `{"error": "confirm_failed"}` with the same body for an unknown, expired, malformed or mismatched code, so it is not an oracle; 409 `{"error": "caller_already_linked"}` when another owner holds an active link.

The owner can cancel a pending link at `/auth/links` (`POST /auth/links/cancel`). One caller has one link. The link tells AppSync nothing new: AppSync sees the user's own Cognito tokens, as if the user had signed in.

## S3 signing (`POST /s3/sign`, all callers)

The request body is `bucket`, `key`, `method` (`GET` or `PUT`), `expiresIn` (1 to 3000 seconds, default 900) and optional `region`. The backend denies unless all of these hold:

- the bucket matches `EDGE_AUTH_POD_BUCKET_PATTERN` and is one of the profile's own Pod buckets (`pods_getMyPods`, cached per profile for 5 minutes);
- the key starts with an allowed prefix from `EDGE_AUTH_S3_KEY_PREFIXES` (default `PremiumBoardKB/`) and has no empty, `.` or `..` segment, no leading slash, backslash or control character, and none of `*`, `?` or `$` (they would widen the per-request session policy).

`EDGE_AUTH_POD_BUCKET_PATTERN` (CDK context `podBucketPattern`) is a glob with the IAM wildcard meaning: `*` matches any run of bucket-name characters and everything else is literal. The stack uses it in the presign role's S3 ARN, and the backend converts it to an anchored, escaped expression, so both sides agree.

It then calls `sts:AssumeRole` on the presign role with the `profileId` session tag and an inline policy that allows exactly one action (`s3:PutObject` for `PUT`, `s3:GetObject` for `GET`) on exactly one object ARN. The session lasts `min(3600, max(900, expiresIn + 600))` seconds, so it outlives the URL. The response is `{url, region}`.

## Error codes

`bad_request`, `bad_token`, `ambiguous_caller` (both a proof and `X-AB-Auth`), `unauthenticated`, `signin_with_credentials`, `bad_audience`, `bad_proof`, `proof_expired`, `proof_replayed`, `proof_rejected`, `not_linked`, `link_expired`, `confirm_failed`, `caller_already_linked`, `link_decrypt_failed`, `link_refresh_failed`, `pod_id_required`, `pod_exchange_failed`, `no_profile`, `bucket_not_allowed`, `key_not_allowed`, `store_unavailable`, `upstream_unavailable`, `not_found`, `payload_too_large`, `internal_error`. They appear in the response body and in the `reason` log field.
