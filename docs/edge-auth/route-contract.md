# Edge route contract (reconstructed from client code)

Status: draft for the edge-auth mission. Date: 2026-12-05.

This document records what the ActionBoard plugin sends to the current edge and what it expects back, so a new backend can serve the same routes. It is reconstructed from the plugin's client code only. The current edge's own source is not in this repository, so anything about how the edge decides, validates or forwards is marked **Unknown (Worker internals)**.

All paths are in `packages/actionboard-mcp/src/actionboard_mcp/actionboard_cli/` (abbreviated `cli/` below). URLs are named by their constant in `cli/common.py`, never by hostname.

## 1. Settings that pick the route

| Setting | Source | Evidence |
|---|---|---|
| Edge base URL | `ACTIONBOARD_EDGE_PROXY_URL`, else `edge_proxy_url` in the credentials file, else `DEFAULT_EDGE_PROXY_URL` | `cli/auth.py:74-78`, `cli/common.py:22` |
| GraphQL endpoint | `<edge base>/graphql` | `cli/auth.py:79` |
| Direct mode | A configured AppSync API key and no explicit edge URL keeps the old direct mode, which sends `x-api-key` and no `X-Edge-Auth` | `cli/auth.py:69-81`, `cli/api.py:117-122` |
| Sign-in page base | `ACTIONBOARD_LOGIN_URL`, else `cli_login_url` in credentials, else `DEFAULT_CLI_LOGIN_URL` | `cli/auth.py:132-136`, `cli/common.py:35` |
| Hosted login, OAuth callback | `DEFAULT_COGNITO_DOMAIN`, `DEFAULT_COGNITO_CLIENT_ID`, `DEFAULT_OAUTH_CALLBACK_URL` (all overridable) | `cli/auth.py:117-131`, `cli/common.py:25-30` |

Note: `config.json` (`.actionboard/config.json`) is read for AppSync endpoint, S3 and Pod settings (`cli/auth.py:62-104`) but not for the edge URL. See ADR 0002 for the consequence for decision D3.

## 2. `POST /graphql`

### 2.1 Transport and headers

Built in `graphql_request` (`cli/api.py:105-143`):

- Method `POST`, body JSON `{"query": <document>, "variables": <object>}` (`cli/api.py:124-126`).
- Always: `Content-Type: application/json`, `Accept: application/json`, `User-Agent: ActionBoard-CLI/1.2` (`cli/api.py:112-116`).
- With a bearer token: `Authorization: Bearer <token>` (`cli/api.py:119-120`).
- With a bearer token and no API key (edge mode): also `X-Edge-Auth: Bearer <main-pool token>` (`cli/api.py:121-122`).
- Without a bearer token: neither header. Only the three sign-in operations are sent this way (see 2.2).
- Timeout 60 seconds (`cli/api.py:130`).

Response handling: HTTP errors are surfaced with the body (`cli/api.py:132-138`). A JSON body with a non-empty `errors` array raises with the joined `message` fields (`cli/api.py:150-154`). The client reads `data` (`cli/api.py:156`). Each application operation returns an envelope `{success, message, data}` that callers unwrap (`cli/pod_services.py:150-160`, `cli/api.py:179-182`).

### 2.2 Two token kinds and the two headers

The plugin holds two kinds of Cognito token:

- **Main-pool token** (login access token, stored as `access_token`; ID token as `id_token`). Obtained by sign-in or refresh (`cli/auth.py:384-438`, `463-519`). Default lifetime assumed 3600 seconds when the server omits `expiresIn` (`cli/auth.py:434-435`). `ensure_main_token` also accepts `ACTIONBOARD_ACCESS_TOKEN` from the environment (`cli/auth.py:536-538`).
- **Pod ID token**, one per Pod, from the exchange in 2.4. Cached in `pod_tokens[podId]` with `expires_at = now + expiresIn` (3600 by default) (`cli/auth.py:648-653`). `ACTIONBOARD_POD_ID_TOKEN` overrides the cache (`cli/auth.py:441-444`). Cached tokens are used only while `token_is_valid` holds, which requires `exp` to be more than 60 seconds away (`cli/auth.py:26-33`, `449-451`).

`_edge_auth_token` (`cli/api.py:8-22`) implements the rule stated in its docstring: "The edge proxy only accepts main-pool tokens in X-Edge-Auth; pod tokens ride in Authorization." If the bearer token being sent equals any cached Pod ID token, or `ACTIONBOARD_POD_ID_TOKEN`, it returns `ensure_main_token(...)` instead (`cli/api.py:15-21`). Otherwise it returns the bearer token unchanged.

Result, for every authenticated `/graphql` call in edge mode:

| Operation class | `Authorization` | `X-Edge-Auth` |
|---|---|---|
| Main-token operations | main-pool token | the same main-pool token |
| Pod-token operations | Pod ID token | main-pool token (swapped in by `_edge_auth_token`) |
| Sign-in operations | absent | absent |

`commands.py:691-692` states the same consequence: through the edge every call also carries the main token, so a Pod token by itself is not a session. `edge_http` (section 3) sends the main token in both headers (`cli/api.py:36-37`).

**Unknown (Worker internals):** whether the edge validates `X-Edge-Auth`, how, which routes it lets through unauthenticated, what it forwards to AppSync (and with which AppSync credential), and whether it reads `Authorization` at all.

### 2.3 Operations the plugin sends (`cli/operations.py`)

Main-pool token (and the same value in `X-Edge-Auth`):

| Operation | Defined | Sent at |
|---|---|---|
| `auth_me` (`QUERY_ME`) | `operations.py:72` | `cli/auth.py:405-412`, only when the profile ID is still unknown after sign-in |
| `pods_getMyPods` (`QUERY_MY_PODS`) | `operations.py:90` | `cli/auth.py:574-579` |
| `pods_getMyPods` (`QUERY_MY_PODS_STORAGE`) | `operations.py:1055` | `cli/pod_services.py:491-496` |
| `pods_createExchangeCode` | `operations.py:110` | `cli/auth.py:611-618` |
| `pods_consumeExchangeCode` | `operations.py:123` | `cli/auth.py:627-634` |
| `assistprofile_getMyProfile` | `operations.py:939` | `cli/api.py:188-193`. The comment at `operations.py:938` says it takes the main token because "the Pod pool's keys are not trusted for it" |

Pod ID token in `Authorization`, main-pool token in `X-Edge-Auth` (this is every other operation, called through `commands.py`, `api.py` and `pod_services.py` with `bearer_token=pod_id_token`, for example `cli/api.py:171-177`, `219`, `244`, `272`, `286`, `299`, `316`, `cli/pod_services.py:140-149`, `commands.py:281`, `380`, `861`, `1070`):

- Boards: `boards_getMyBoards` (`operations.py:143`, `165`).
- Missions and plans: `assistprofile_listMissionsByBoard` (`189-241`, optional arguments `filter`, `search`, `sort` are sent only when used), `getMissionInvitation` (`244`), `getMyMissionInvitations` (`267`, `293`), `acceptMissionInvitation` (`319`), `getMission` (`335`), `getMissionPlan` (`366`), `listMissionPlansByMission` (`390`), `createMission` (`450`), `updateMission` (`472`), `updateMissionStatus` (`494`), `listMissionFiles` (`525`, `532`), `deleteMissionFile` (`539`), `createMissionComment` (`546`), `deleteMission` (`558`), `createMissionPlan` (`565`), `updateMissionPlan` (`587`), `submitMissionPlan` (`605`), `submitReports` (`626`).
- Files: `filemanager_filesByBoardAndFolder` (`417`), `foldersByBoardIdIndex` (`650`, `670`), `createFolder` (`689`), `createFile` (`705`), `getFile` (`1030`), `deleteFile` (`1040`).
- ActionLists, actions and goals: `actionlists_*` (`828-951`), `actiongoals_*` (`960-1028`).

No token (sign-in operations):

| Operation | Defined | Sent at | Notes |
|---|---|---|---|
| `auth_login` | `operations.py:4` | `cli/auth.py:180-186` | email and password |
| `auth_exchangeSocialSessionKey` | `operations.py:29` | `cli/auth.py:343-349` | variable `key` |
| `auth_refreshToken` | `operations.py:53` | `cli/auth.py:489-495` | variables `input.refreshToken`, `input.username`; the plugin tries email, user ID, then `cognito:username` as the username |

### 2.4 Auth-code path and Pod token exchange

Auth-code path (social and hosted sign-in):

1. The plugin opens the hosted login URL built from `cognito_domain`, `cognito_client_id`, `oauth_callback_url`, scope `openid email profile aws.cognito.signin.user.admin`, and a base64url `state` that encodes a localhost return URL with a random `nonce` (`cli/auth.py:292-304`).
2. The browser returns to `http://localhost:<port>/actionboard-cli/callback?nonce=...&authorization-code=...` (or `cli-code`, or `error`) on a listener bound to 127.0.0.1 and ::1, ports from `BROWSER_LOGIN_PORTS` (`cli/auth.py:193-223`, `259-278`). The nonce is checked with a constant-time compare (`cli/auth.py:266`).
3. For `authorization-code`, the plugin sends `auth_exchangeSocialSessionKey(key: <code>)` with no token (`cli/auth.py:343-349`) and passes the result to `store_auth_result`.

Pod token exchange (`ensure_pod_id_token`, `cli/auth.py:587-656`), all with the main-pool token:

1. `pods_createExchangeCode(podId, returnUrl)` returns `data.code`. `returnUrl` is `https://<pod hostname>` or `http://localhost:3000` when the hostname is unknown (`cli/auth.py:610-625`).
2. `pods_consumeExchangeCode(code, podId)` returns `data.idToken` (or `data.token`), `accessToken`, `userId`, `expiresIn` (`cli/auth.py:627-642`).
3. The plugin decodes the Pod ID token's claims without verifying them. If `custom:profileId` is present and no profile ID is stored yet, it stores it (`cli/auth.py:644-646`). The `sub` claim is the user ID for goals (`cli/pod_services.py:313-318`).

### 2.5 Unknown (Worker internals), `/graphql`

- Which AppSync authorization mode the API uses and what the edge adds to the upstream request. The client only shows that direct mode sends `x-api-key` (`cli/api.py:117-118`) and that edge mode sends none.
- Whether the edge forwards `Authorization`, `X-Edge-Auth`, or a derived header upstream.
- Allow-list of operations, CORS, caching, rate limits, and error body shapes beyond what `graphql_request` parses.
- Whether the edge rejects a Pod token placed in `X-Edge-Auth` (the client comment says it does).

## 3. `POST /s3/sign`

Client: `edge_http` and `edge_presign` (`cli/api.py:25-68`). Used for both upload and download (`cli/api.py:71-102`, `cli/pod_services.py:499-519`).

Request:

- Method `POST` to `<edge base>/s3/sign`.
- Headers: `Content-Type: application/json`, `Accept: application/json`, `User-Agent: ActionBoard-CLI/1.2`, `X-Edge-Auth: Bearer <main token>`, `Authorization: Bearer <main token>`. The main token is always used here, never a Pod token (`cli/api.py:28-38`). The call does not use `_edge_auth_token`.
- Body JSON: `bucket` (string), `key` (string), `method` (`"PUT"` or `"GET"`), `expiresIn` (integer seconds, client default 900), and `region` (string, only when known) (`cli/api.py:60-64`). The region comes from the argument, else `settings["s3_region"]`.
- Timeout 60 seconds.

Response, JSON object:

- `url` (required, the presigned URL). The client raises if it is missing (`cli/api.py:66-67`).
- `region` (optional). The client falls back to the region it sent (`cli/api.py:68`).

Client behaviour that the new backend must keep working:

- For `PUT`, the client sends the body to `url` with only `Content-Type` set, so the signature must not require other headers (`cli/api.py:72-73`, `cli/pod_services.py:507-508`).
- On a 301, 307 or 400 from S3 it re-signs for the bucket's real region, read from the `x-amz-bucket-region` header or a HEAD request, and retries once per region (`cli/pod_services.py:503-519`). `region` in the request therefore must be honoured.
- Errors: non-2xx becomes `edge proxy /s3/sign HTTP <code>: <body[:300]>` (`cli/api.py:45-51`); non-JSON becomes an error (`cli/api.py:54-57`). A 403 for a key outside the caller's Pods is a contract the new backend adds (success criterion 3); the current client treats any non-2xx as failure.

**Unknown (Worker internals):** which credential the current edge signs with, how it limits `bucket` and `key` to the caller's Pods, the maximum `expiresIn` it accepts, and whether it ignores `expiresIn`.

## 4. `POST {login}/api/cli/exchange`

Client: `_redeem_cli_code` (`cli/auth.py:356-381`). `{login}` is the sign-in page base URL (`cli_login_url`).

Flow: the plugin opens `{login}/cli?port=<port>&nonce=<nonce>&challenge=<PKCE S256 challenge>` (`cli/auth.py:306-311`). The page returns to the localhost callback with `cli-code` (`cli/auth.py:272`). The plugin redeems it.

Request:

- Method `POST` to `{login}/api/cli/exchange`, headers `Content-Type: application/json`, `Accept: application/json`, `User-Agent: ActionBoard-CLI/1.2`, no token.
- Body JSON `{"code": <cli-code>, "verifier": <PKCE verifier>}` (`cli/auth.py:362`). The challenge is `base64url(sha256(verifier))` without padding (`cli/auth.py:307-308`).
- Timeout 30 seconds. The client parses the body even on an HTTP error status (`cli/auth.py:370-374`), so a JSON error body with `success: false` and `message` is the right failure shape.

Response consumed by `store_auth_result` (`cli/auth.py:384-438`) and by the caller (`cli/auth.py:337-340`):

```
{
  "success": true,
  "message": "<text, shown on failure>",
  "data": {
    "tokens": {
      "accessToken": "<required; the client fails without it>",
      "idToken": "<optional but expected>",
      "refreshToken": "<optional>",
      "expiresIn": <seconds, default 3600>
    },
    "user": {
      "profileId": "<expected>", "userId": "...", "email": "...", "name": "..."
    }
  }
}
```

The profile ID is taken from `user.profileId`, else the `custom:profileId` claim of the ID token, else an `auth_me` call with the access token (`cli/auth.py:399-416`). A missing profile ID does not fail sign-in, so a profile ID check has to be a separate test. This is the same shape as `auth_login` and `auth_exchangeSocialSessionKey` results (`operations.py:4-27`, `29-51`), which `store_auth_result` also consumes. The stored credentials hold `access_token`, `id_token`, `refresh_token`, `expires_at`, `profile_id`, `user_id`, `email`, `name` (`cli/auth.py:418-436`).

**Unknown (Worker internals / page internals):** how the existing page validates the `cli-code`, its lifetime and single-use behaviour, and which Cognito client it uses.

## 5. Differences to record when the new backend is built

These are not verified against the current edge; they are the places where the reconstructed contract and the planned backend may diverge, to test in the live smoke run.

1. `X-Edge-Auth` and `Authorization` both carry tokens today. Behind CloudFront with OAC, `Authorization` is passed through and `X-Edge-Auth` is a custom header, which the distribution's origin request policy must forward. The managed policy `AllViewerExceptHostHeader` forwards all viewer headers except `Host` (CloudFront Developer Guide, restrict access to a Lambda Web Function origin).
   **Found on the first dev deploy (2026-12-06):** CloudFront refuses any `X-Edge-*` name in a cache or origin request policy. It reserves that prefix, as it does `X-Amz-*` ("The parameter Headers contains X-Edge-Auth that is not allowed"). The AWS backend therefore takes the main token in `X-AB-Auth`, and its other headers are `X-AB-Pod-Id`, `X-AB-Caller-Proof`, `X-AB-Audience` and `X-AB-Nonce`. The plugin still sends `X-Edge-Auth` to the edge Worker. The backend still sends `X-Edge-Auth` upstream to AppSync, because that call does not pass through this distribution. A stack test now refuses reserved names in the policies.
2. `Authorization` must be in the cache policy for every behaviour, or CloudFront drops it on `GET` and `HEAD` (same page).
3. On a direct SigV4 request the endpoint removes the `Authorization` header, so a direct IAM caller cannot use it for a profile token. The proof goes in a different header (ADR 0002, D4).
4. CloudFront signs `POST` origin requests with an unsigned payload, so body integrity rests on TLS (same CloudFront page).

## 6. Proposed plugin settings (decision D3)

Recorded here as the client-side part of the contract; the reasoning and the rejected options are in `docs/adr/0002-edge-auth-caller-identity.md`.

| Purpose | Environment variable | `.actionboard/config.json` key | Values |
|---|---|---|---|
| Select the new backend and give its base URL | `ACTIONBOARD_EDGE_BACKEND` | `edge_backend` | an `https://` base URL; unset or empty means the current edge |
| Select the auth mode | `ACTIONBOARD_EDGE_AUTH` | `edge_auth` | `cognito` (default when a backend is set), `iam`, `agentcore-jwt` |

Rules:

1. With both unset, `resolve_settings` takes none of the new branches, so behaviour is exactly the current resolution at `cli/auth.py:74-79`.
2. Precedence follows the existing order for other settings: command-line argument, then environment variable, then `config.json`, then the credentials file (`cli/auth.py:62-104`).
3. If `ACTIONBOARD_EDGE_BACKEND` and `ACTIONBOARD_EDGE_PROXY_URL` are both set, the plugin stops with an error that names both variables. It does not guess.
4. The `config.json` key is honoured only for a host that the user has already trusted in the user-level credentials file (ADR 0002, consequences), because `config.json` lives in project directories.
5. In `cognito` mode the request shape is the one in sections 2 and 3. In the other modes the shape is defined by the backend's handlers (ADR 0002, D4).
