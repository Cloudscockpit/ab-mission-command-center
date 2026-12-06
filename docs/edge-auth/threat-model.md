# Edge auth threat model

Scope: the CDK app in `infra/edge-auth/` and its two Web Functions, as built. It does not cover AppSync, the Cognito pool or the plugin's own keychain handling, except where the design depends on them. The design is in `architecture.md`. Residual risks are marked **Residual** and are repeated in the summary.

The main design fact: the backend stores one encrypted Cognito refresh token per link, so a compromise of the backend concentrates secrets that a stateless proxy would never hold. Most mitigations below exist for that reason.

## Assets

| Asset | Why it matters | Where it lives |
|---|---|---|
| Refresh-token store | A refresh token lets its holder act as a user at Cognito until it expires or is revoked. | `refreshTokenCiphertext` in the link table, encrypted with the KMS key (context `profileId` and `pk`). |
| KMS key | Decrypting it, or changing its policy, exposes every stored refresh token. | One customer managed key, rotation on. |
| User tokens (access, ID, Pod tokens) | They authorize AppSync calls for a profile. | In transit in headers; in the plugin's store; in backend memory for under an hour (cache). Never in logs, URLs or cookies. |
| Presigned URLs | A bearer link to one object. | Returned in the `/s3/sign` response body only; never logged. |
| Link table items | Control which caller acts for which profile. | The link table (`link#`, `proof#`, `session#` items). |
| Presign role | Can read and write Pod objects under the allowed prefixes. | Assumed by the backend only, narrowed per request. |
| Login session state | Binds a browser, a Cognito code and the plugin's PKCE challenge. | `session#` items with a TTL of 15 minutes or less, plus `__Host-` cookies. |

## Trust boundaries

1. Internet to CloudFront. Untrusted callers, HTTPS only.
2. CloudFront to the backend endpoint. Trusted by OAC (SigV4) and a resource policy that names the distribution. The endpoint's own domain is also reachable directly by any principal that Lambda's `IamAuth` admits.
3. CloudFront to the login endpoint. `ApplicationManaged`: public at its own domain, so the login code is the only gate.
4. The functions to DynamoDB, KMS, STS, Cognito and AppSync. Authorized by the execution roles.
5. The backend to the presign role. Trusts only the backend role, narrowed per request.
6. The user's browser and the plugin on the user's machine. The plugin trusts a backend host only when the user saved it.
7. AWS accounts of IAM callers. A role in another account is trusted only through a link its owner's account created.

## Threats and mitigations

### Public login endpoint

| Threat | Mitigation | Status |
|---|---|---|
| Open redirect that sends tokens or codes to an attacker | The only redirect target is `http://localhost:<port>/actionboard-cli/callback` with port 3000 or 3001. The Cognito `redirect_uri` is fixed from `publicBaseUrl`. Other values return 400. | Mitigated. **Residual:** another local process that listens on 3000 or 3001 first can receive the one-time code, but it cannot redeem it without the PKCE verifier. |
| Silent link injection (S1) | There is no plugin-initiated link flow: `intent=link` on `GET /auth/login` is refused. A link can start only from the signed-in, CSRF-protected page (`POST /auth/links/add`), so a crafted URL cannot send a victim with an existing hosted-login session through a link with no interaction. Even then the link stays pending until the caller confirms it (below). | Mitigated. |
| Login CSRF and cross-account linking | A random per-login transaction bound to a `__Host-` cookie, `state` checked on the callback, a CSRF token and `Origin` check on every POST, `SameSite=Lax`, `HttpOnly` and `Secure` cookies, and a link refused if a different account finishes the login. | Mitigated. |
| Authorization code interception | PKCE (S256) both between the login page and Cognito and between the plugin and the page. The plugin's one-time code is single use, lasts 120 seconds or less, and is bound to the plugin's challenge. The code and tokens are exchanged server to server or by `POST /auth/exchange`. | Mitigated. |
| Tokens in URLs, cookies or logs | Tokens travel only in the `POST /auth/exchange` response body. The Cognito authorization code appears once in the callback query string and is useless without the server-held verifier. Cookies hold random identifiers, not tokens. Login logs record event names and statuses only. | Mitigated. **Residual:** CloudFront access logs, if enabled, record query strings (including that single-use code). |
| Brute force or abuse of the public endpoint | Short-lived single-use codes, conditional deletes, no enumeration of links (list shows only the owner's), and a 160-bit confirmation code that is valid for 15 minutes and answers every failure with the same `confirm_failed`. | **Residual (S12):** there is no rate limit on the anonymous sign-in operations (`auth_login`, `auth_exchangeSocialSessionKey`, `auth_refreshToken`), and the stack has no web ACL (acknowledged cdk-nag finding); the current edge has the same gap. A WAF rate rule is a follow-up and a production decision for the operator. |
| Bypassing CloudFront | The login endpoint's own domain is public by design. | **Residual:** anything added only at CloudFront (such as a web ACL) does not protect the login function's own domain. |

### Direct reachability of the `IamAuth` endpoint

| Threat | Mitigation | Status |
|---|---|---|
| A caller bypasses CloudFront and reaches the backend | The endpoint requires SigV4 for `lambda:InvokeWebFunctionEndpoint`. The one resource-based policy statement allows only `cloudfront.amazonaws.com` with `aws:SourceArn` equal to this distribution. Direct IAM callers are admitted by their own identity policy. | Mitigated. The CDK assertion tests check the policy. |
| A principal with a broad `lambda:InvokeWebFunctionEndpoint` permission calls the endpoint | The function never authorizes a profile from the SigV4 check alone. It needs a verified proof (`iam`), a verified token (`cognito`, `agentcore-jwt`) and, for linked callers, a live link. Sign-in operations are the only requests accepted with no caller, as they are today. | Mitigated. |
| The resource policy is replaced from outside the stack | A function has one resource-based policy and `put-resource-policy` replaces it whole. Cross-account callers are added through the stack's `crossAccountCallerPrincipals` list (exact role ARNs or account IDs, wildcards refused at synth), so no one needs to edit the policy by hand (S7). | **Residual:** a person or script that overwrites it can still lock out CloudFront or admit other principals. Manage it only through the stack. |

### Caller proof: replay and SSRF

| Threat | Mitigation | Status |
|---|---|---|
| Replay of a captured proof | `X-Amz-Expires` at most 60 seconds, a stale or future-dated proof refused, a signed `x-edge-audience` equal to the request `Host`, a signed random `x-edge-nonce` (so two proofs in the same second never collide), and a conditional put of `proof#<hash of signature>` (120-second TTL) that makes the first use win. The put happens only after STS accepted the proof, so a fake proof causes no table write (S3, S5). | Mitigated. **Residual:** an attacker who captures a proof before its owner's request arrives could use it first; that needs a break of TLS or of the caller's host. |
| Header handling through CloudFront | The `iam` mode calls the backend endpoint directly, not through CloudFront. The CloudFront backend behavior also forwards `X-Edge-Nonce`, only so that the header is never silently dropped if a proof is sent that way. | Note only. |
| A proof meant for another service | The audience header is signed and must equal this endpoint's host. | Mitigated. |
| Server-side request forgery through the proof URL | The backend fetches only `https://sts.<region>.amazonaws.com/` for a Region in `EDGE_AUTH_STS_REGIONS`, with no port, credentials or fragment, path `/`, action `GetCallerIdentity`, no duplicate query parameters, only the signed headers `host` and `x-edge-audience`, redirects refused and a 10-second timeout. | Mitigated. Only the standard partition's STS hosts are accepted. |
| A non-role identity poses as a role | Only `assumed-role` ARNs are accepted. IAM users, the account root and federated users are refused. | Mitigated. |
| Any principal that can assume a linked role acts for the profile | The link names a role, so everyone who can assume it acts for the linked profile. | **Residual:** the role's trust policy is part of the link's security. Link only roles with tight trust policies. |

### Links: misuse and revocation

| Threat | Mitigation | Status |
|---|---|---|
| Linking a caller to someone else's profile | The profile is taken from the signed-in session of the user who creates the link. A link can be created only for the user's own profile. | Mitigated. |
| Linking a role or app client the user does not control (S2) | A link starts as a pending item (`pending#<hash of code>`, 15 minutes) and becomes active only when the caller itself calls `POST /links/confirm` with the one-time code, authenticated by its own `iam` proof or `agentcore-jwt` token. The backend requires the resolved caller key to equal the pending item's `callerPk`, and every failure returns the same `confirm_failed`. The code is shown once to the signed-in user, never logged, and stored only as a hash. The login page accepts only app client IDs listed in `m2mClientIds`. A squatter who types someone else's ARN gets a pending item that nobody can confirm. | Mitigated. **Residual:** whoever holds the code and can act as the caller can confirm, so share the code only with the caller. |
| A stolen pending item | It holds the same ciphertext, keyed by the hash of the code, with a 15-minute life. The code is not stored. | Mitigated. |
| A stolen link table item | The refresh token inside is ciphertext bound to the profile and key by the encryption context. Reading the table does not give the token. | Mitigated. |
| A stolen backend role | The role can decrypt any link whose item it can read; the key policy requires the context keys but not their values. | **Residual:** a compromise of the backend execution role or of code running as it exposes every linked refresh token. Limits: links expire (30 days by default), the role can write link items only from a pending item's ciphertext that the login role made (it has no `kms:Encrypt`, so it cannot make a usable one itself), and the key policy denies every other principal. |
| Revocation is incomplete | Revoking deletes the item, and the backend reads the link on every request (consistent read), so the next request fails. | **Residual (S13):** the refresh token still exists in Cognito until it expires or the user signs out everywhere, and access tokens already issued live up to an hour. The backend does not call Cognito's revoke endpoint. |
| An expired link keeps working | The backend checks `expiresAt` itself, so DynamoDB's lazy TTL deletion does not matter. | Mitigated. |
| One account owns many links and acts too broadly | A link acts with the full rights of its owner's account. | **Residual:** use a dedicated account for agents. |

### The KMS key and the DynamoDB statement

| Threat | Mitigation | Status |
|---|---|---|
| Another principal decrypts or encrypts refresh tokens | The key policy allows only the login role (`kms:Encrypt`) and the backend role (`kms:Decrypt`), each requiring the `profileId` and `pk` context keys, and denies every crypto action to everyone else unless the call comes through DynamoDB. | Mitigated. |
| The `kms:ViaService` statement for DynamoDB is broader than the two roles | DynamoDB needs the key for table encryption at rest, so a statement admits the account's principals when the call is made through `dynamodb.<region>.amazonaws.com` for this account (`kms:CallerAccount`). Direct `Encrypt` or `Decrypt` by those principals is denied by the deny statement. | Mitigated for refresh tokens: a principal that reads the table through DynamoDB gets only the application-level ciphertext, which it cannot decrypt. **Residual:** such a principal could delete or overwrite items (denying service or removing links) if its own IAM policy allows DynamoDB writes, and the account root can change the key policy. Keep DynamoDB and `kms:PutKeyPolicy` permissions on the table and key tight, and alert on key policy changes. |
| The key is disabled or deleted | Rotation is on, and with `destroyOnDelete` unset the key is retained. | **Residual:** a disabled or scheduled-for-deletion key stops every linked caller and makes stored tokens unrecoverable. Alarm on it. |

### Token lifetimes

| Item | Lifetime |
|---|---|
| Caller proof | 60 seconds at most; replay item 120 seconds |
| Plugin one-time code | 120 seconds or less |
| Login transaction | 600 seconds |
| Link-management web session | 900 seconds |
| Cognito access token (as issued by the pool) | About an hour; the backend caches it in memory for less than its lifetime and at most 59 minutes |
| Link | 30 days by default, fixed at creation; also bounded by the refresh token's validity at Cognito |
| STS session for a presigned URL | `min(3600, max(900, expiresIn + 600))` seconds; the URL lives `expiresIn` (at most 3000) seconds |

**Residual:** a leaked presigned URL is a bearer link to one object for up to `expiresIn` seconds. Clients ask for short lifetimes (900 by default).

### Supply chain

| Threat | Mitigation | Status |
|---|---|---|
| A malicious or vulnerable dependency | The handlers may use only the AWS SDK clients for DynamoDB, KMS, STS and S3, the S3 request presigner and `aws-jwt-verify`. Every dependency is pinned to an exact version with a lockfile, installed with `npm ci`, and `npm audit --omit=dev` is the check to run in CI. Handlers are bundled with esbuild into the revision, so nothing is installed at runtime. | Mitigated. **Residual:** transitive dependencies and the build tool chain, and the CDK helper function that `BucketDeployment` adds (acknowledged in cdk-nag). |
| A tampered revision | The revision bucket is versioned, private and TLS only, and revisions reference an exact object version. | Mitigated. |
| Deploy credentials | No long-term keys anywhere: no IAM user or access key in the stack, in CI or in the docs. | Mitigated. |

### Logging

| Threat | Mitigation | Status |
|---|---|---|
| Secrets in logs | The code never logs tokens, proofs, signatures, `Authorization` values, confirmation codes or presigned URLs. The backend logs only request ID, route, caller type, profile ID, decision, reason, status and latency; the login handler logs the same fields without caller type and profile ID. | Mitigated. |
| Personal data in logs | The profile ID is logged to answer incident questions. | **Residual:** a profile ID is an identifier. Retention is limited by `logRetentionDays`. |
| Unexpected failures leak detail | Errors return a short code, not internals; unhandled errors log only the error name. | Mitigated. |

### Plugin settings

| Threat | Mitigation | Status |
|---|---|---|
| A project file points the plugin at an attacker's backend (S10) | `edge_backend` and `edge_auth` in `.actionboard/config.json` are honored only when the URL's scheme, host, port and path equal the backend saved in the user's credentials file. Otherwise the plugin ignores them and says so. | Mitigated. |
| A confirmation code leaks through the shell | `edge confirm-link` reads the code from standard input or `--code`, and prints only success or the error code. | Mitigated. Prefer standard input. |
| The site table (`EDGE_BACKENDS`) sends a user to the wrong backend | The URLs are hard-coded in the plugin, never read from a project file; `ACTIONBOARD_EDGE_REGION` and `--edge-region` resolve only through that table, and the project-file trust rule above is unchanged. | Mitigated. |

### The AppSync API key (Interface I8)

The ActionBoard AppSync APIs authorize with an API key only, so the backend attaches `x-api-key` to every call it forwards, including the anonymous sign-in calls that carry no user token.

| Threat | Mitigation | Status |
|---|---|---|
| The key leaks through the template, the revision environment, logs or responses | The key lives only in `AppSyncApiKeySecret`; the template has no value, the environment holds only the ARN, errors are fixed codes and nothing logs it. Only the backend role can read the secret. | Mitigated, tested. |
| Parser differential on the anonymous path: a document the backend's classifier reads as a sign-in, but in which AppSync also finds another field (for example after a comment ended by `\r`, or around an escaped `\"""`), would run that field with the API key | The client's document is never forwarded on the anonymous path. The backend sends its own copy of the one matching sign-in document (identical to the plugin's `operations.py`, checked by a test) with only that operation's variable. The classifier also follows the spec for `\r` line terminators and `\"""` escapes. | Mitigated, tested. |
| The same differential on signed-in paths | Signed-in documents are forwarded as written, with the caller's own token; a hidden field runs with that caller's identity only, so it grants nothing the caller does not already have. The classifier fixes above apply. | Accepted. |
| A persistent 401 drives Secrets Manager reads at the request rate | Forced re-reads happen at most once every ten seconds; normal reads are cached for five minutes. | Mitigated. |
| The key expires (AppSync keys last at most 365 days) | Runbook section 3: rotate in AppSync, put the new key in the secret before deleting the old one. | Operational. |

## Residual risk summary

1. The backend execution role (or code in it) can decrypt every stored refresh token.
2. Whoever holds a link's confirmation code and controls the caller can confirm it; the code is shown once and expires in 15 minutes.
3. S13: revocation removes the backend's copy only. The backend does not call Cognito's revoke endpoint, so Cognito keeps the refresh token and issued access tokens until they expire (an hour or less for tokens the backend cached).
4. S12: there is no rate limit on the anonymous sign-in operations (inherited from the current edge), and no web ACL, rate limiting or CloudFront access log is in the stack. The login endpoint's own domain is public. Alarms are not in the stack and are a follow-up (`runbook.md`, section 5).
5. The `kms:ViaService` statement lets in-account principals with DynamoDB rights read ciphertext and modify items; the account root can change the key policy.
6. The function's single resource-based policy can be overwritten from outside the stack.
7. Presigned URLs are bearer links for their lifetime.
8. Whether federated (Google and LinkedIn) refresh tokens renew is the pool owners' setting, so those links may be short.
9. N3: `POST /links/confirm` has no per-caller throttle on failed attempts. The code is 160 bits and only an authenticated `iam` or `agentcore-jwt` caller reaches the lookup, so guessing is not feasible. A per-caller failure counter or a WAF rate rule is a follow-up.
