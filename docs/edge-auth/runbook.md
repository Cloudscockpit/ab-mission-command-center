# Edge auth runbook: deploy, verify, observe, roll back, tear down

This runbook covers the CDK app in `infra/edge-auth/`. Commands run from that directory. Every command that changes AWS (bootstrap, deploy, destroy, console or API edits) needs the operator's explicit go for that action. A go for the dev stack is not a go for production, and production uses its own account and values.

## 1. Prerequisites

Do not deploy until every item below has an answer.

1. **The operator's explicit go** for the specific deploy, in writing, naming the account and Region.
2. **The pool owners' answers.** The questions and what each decides:
   - Refresh tokens for Google and LinkedIn sign-ins: whether the app client issues them, whether `grant_type=refresh_token` renews them, and how long they last. If not renewable, links for those profiles last only as long as the user's session, and `callers.md` says so.
   - **The callback URL.** The login page needs `<publicBaseUrl>/auth/callback` registered on the Cognito app client (or on a separate client for it). This is the one pool change the design needs, and without it no sign-in completes. The URL is known only after the first deploy unless you use a custom domain, so either choose the custom domain first or ask for the registration between the two deploy steps (section 3).
   - How AppSync authorizes requests, and whether the current edge adds a credential of its own when it forwards. **Answered by inspection (2026-12-05):** the ActionBoard AppSync APIs authorize with an API key only, so the backend sends `x-api-key` from the stack's `AppSyncApiKeySecret` (Interface I8, section 3) and forwards the user's tokens as before.
   - Whether to add a machine-to-machine app client (client-credentials grant). Without it the `agentcore-jwt` path is unavailable and AgentCore agents use `iam`. If added, list its ID in `m2mClientIds`.
   - Whether the backend may store a linked user's refresh token (KMS-encrypted, expiring, revocable, never logged). If not, do not deploy: linked callers need a different design.
3. **A confirmed home Region.** The Region must offer Lambda Web Functions, and the AWS documentation does not list Regions. Confirm availability in the target account first. An endpoint's type and Region cannot change after creation, so a wrong choice means a new endpoint and a traffic migration. CloudFront and STS regional hosts must also suit it.
4. **The Pod bucket pattern and key prefixes.** `podBucketPattern` names the Pod buckets the presign role may touch, and `s3KeyPrefixes` lists the key prefixes it may touch (default `PremiumBoardKB/`). Get both from the Pod bucket owners. The pattern is a glob (section 2).
5. **The caller Regions** for `stsRegions`: every Region a caller's `AWS_REGION` may be set to.
6. **Tooling and account.** Node 24, `npm ci` run, and an account that has been bootstrapped for CDK (`npx cdk bootstrap` is itself a deploy and needs a go). No AWS access keys: use SSO or a role.

## 2. Context values

All values come from CDK context. `cdk.json` holds fake placeholders (the placeholder account, `example.invalid` hosts). Nothing account-specific is committed. Never put real values in a file that is committed.

One stack is deployed per ActionBoard site (`bd` in `ap-southeast-1`, `us` in `us-east-1`; see `callers.md`, "Choosing the site"). Keep each site's values in its own **site file**: copy `deploy/site.example.json` to `deploy/<site>.local.json` (gitignored by `deploy/*.local.json`), fill it in, and pass `-c edgeAuth:siteFile=deploy/<site>.local.json` on every command. A site file overrides `cdk.json`; an unknown key or an unsupported value type stops synth, so a typo cannot fall back to a placeholder. Single values can still be given with `-c edgeAuth:<key>=<value>` when no site file is used.

| Key | Meaning | Notes |
|---|---|---|
| `account`, `region` | Deploy target | Must be overridden. The home Region offers Web Functions. |
| `stackName` | CloudFormation stack name | Default `ActionBoardEdgeAuth`. |
| `namePrefix` | Prefix of function and log group names | Log groups are `/actionboard/edge-auth/<namePrefix>-backend` and `-login`. |
| `environment` | The `Environment` tag | `dev` or `prod`. |
| `destroyOnDelete` | `true` makes the table, key, revision bucket and logs deletable | Dev only. Default `false` keeps them. Applies at deploy time, so set it before the deploy you may later destroy. |
| `logRetentionDays` | CloudWatch retention | A valid retention value. Default 30. |
| `linkTtlDays` | Lifetime of a link | Default 30. |
| `publicBaseUrl` | Public base URL of the CloudFront domain, or a custom domain | Set after the first deploy (section 3). |
| `cognitoDomain`, `cognitoClientId`, `cognitoUserPoolId` | The pool's hosted-login domain, public app client and pool ID | From the pool owners. |
| `m2mClientIds` | Comma list of machine-to-machine client IDs | For `agentcore-jwt`. The backend accepts only these client IDs, and the login page links only these IDs. A placeholder in `cdk.json`; replace it or empty it. |
| `appsyncUrl` | AppSync GraphQL URL | From the pool owners. |
| `podBucketPattern` | Pod bucket glob | One setting with one meaning. The stack puts it in the presign role's S3 ARN, and the backend turns the same string into an anchored match. `*` matches any run of bucket-name characters; every other character is literal. For example `example-pod-bucket-*`. |
| `s3KeyPrefixes` | Comma list of allowed key prefixes | Each should end in `/`. |
| `crossAccountCallerPrincipals` | Optional array of cross-account callers | Exact IAM role ARNs or 12-digit account IDs, no wildcards (synth refuses them). Each entry adds a `lambda:InvokeWebFunctionEndpoint` statement for the backend endpoint to the one resource-based policy. Default empty. Pass it as JSON: `-c 'edgeAuth:crossAccountCallerPrincipals=["arn:aws:iam::111122223333:role/example-agent-role"]'`. |
| `stsRegions` | Comma list of regional STS hosts the proof check may call | Regions of callers. |
| `fileAssetsBucketName` | Optional. The CDK asset bucket of a Region bootstrapped with a custom bucket name | Check the `CDKToolkit` stack's `FileAssetsBucketName` parameter. When it is not the default, set this (for example `cdk-hnb659fds-assets-v2-${AWS::AccountId}-${AWS::Region}`); otherwise asset publishing fails with "exists, but we dont have access to it". |

Empty values are left out of the revision environment, because Web Function environment values must be at least one character long; the handlers read a missing optional setting (such as `m2mClientIds`) as empty. Before each deploy, `cdk diff` must not print "Could not create a change set": that line means CloudFormation's early validation rejected the template.

## 3. Deploy

Two steps, because the public URL is the CloudFront domain that exists only after the first deploy.

```sh
npm ci
npx tsc --noEmit
npx cdk synth --strict          # no AWS credentials needed; cdk-nag runs here
```

Pass the site file with `-c edgeAuth:siteFile=deploy/<site>.local.json` on every command (or the same set of `-c edgeAuth:<key>=...` values each time). Repeat this section once per site; each site is its own stack in its own Region.

**Step 1.** Review, then deploy with the placeholder `publicBaseUrl`:

```sh
npx cdk diff -c edgeAuth:account=<account-id> -c edgeAuth:region=<region> ...
npx cdk deploy -c edgeAuth:account=<account-id> -c edgeAuth:region=<region> ...
```

Read the stack outputs: `CloudFrontDomain`, `BackendEndpointDomain`, `LoginEndpointDomain`, `BackendEndpointArn`, `LoginEndpointArn`, `BackendFunctionArn`, `LoginFunctionArn`, `RevisionBucketName` and `AppSyncApiKeySecretArn`. Callers need `BackendEndpointArn` for their identity policy (`callers.md`).

**Set the AppSync API key (Interface I8).** The secret starts with a random value, so every forwarded GraphQL call answers 401 until this is done. Copy the longest-lived key of the site's AppSync API into the secret without printing it (the backend trims the trailing newline):

```sh
aws appsync list-api-keys --api-id <api-id> --region <region> \
  --query 'max_by(apiKeys, &expires).id' --output text \
| aws secretsmanager put-secret-value --secret-id <AppSyncApiKeySecretArn> --region <region> \
    --secret-string file:///dev/stdin > /dev/null
```

The backend reads the secret at most every five minutes, and again at once after AppSync answers 401, so a new value takes effect without a deploy. **Rotation:** AppSync API keys expire (at most 365 days). Before the key in use expires, create or extend a key in AppSync, put it in the secret as above, and only then delete the old key.

**Between the steps.** Send the pool owners `https://<CloudFrontDomain>/auth/callback` (or your custom domain) and wait for the registration.

**Step 2.** Deploy again with `-c edgeAuth:publicBaseUrl=https://<CloudFrontDomain>`. The URL reaches the functions as an environment variable, which is fixed per revision, so this creates a new revision of each function.

For a development stack, add `-c edgeAuth:destroyOnDelete=true` to both deploys. The deploy also runs a CDK helper function (`BucketDeployment`) that copies the handler bundles to the revision bucket.

The first deploy of a CloudFront distribution takes several minutes. Then run section 4 before telling anyone to use it.

## 4. Verify after deploy

A deploy is done only when each route has been called as each caller type and the response **body** was read, not only the status code. Use a test profile, a test Pod and a test Board. Do not paste tokens or presigned URLs into chat or tickets.

Positive checks:

| Check | How | Expected body |
|---|---|---|
| Sign-in (`cognito`) | Set `ACTIONBOARD_EDGE_BACKEND=https://<CloudFrontDomain>`, run `actionboard-cli login`, then `ab status` | A signed-in state with a profile ID. |
| GraphQL (`cognito`) | `ab pods`, `ab boards --pod <podId>` | The Pod and Board lists. |
| S3 sign and transfer (`cognito`) | Upload and download a small file in the test Board | The file round-trips. On a 403 read the S3 XML `<Code>` (`AccessDenied`, `InvalidAccessKeyId`, `SignatureDoesNotMatch`) before guessing. |
| Link an IAM role | Section "IAM roles" in `callers.md`: start the link in the browser, then run `actionboard-cli edge confirm-link` as the role | `linked`, and the role is listed at `/auth/links` with an expiry. |
| GraphQL and S3 (`iam`) | Run the same `ab` commands with `ACTIONBOARD_EDGE_AUTH=iam`, the endpoint domain and the role's credentials | The same results as for the person who linked the role. |
| JWT (`agentcore-jwt`) | Only when a machine-to-machine client exists and is linked | The same results. |
| Cross-account caller (only if configured) | Call as a role listed in `crossAccountCallerPrincipals`, with its own identity policy | Same results as an `iam` caller. A role not in the list and not in the account is refused by Lambda. |
| Revocation | Revoke the link at `/auth/links`, repeat an `iam` call | `{"error":"not_linked"}` with 403. |

Negative checks (each must fail, and the body must name the expected reason):

| Check | Expected |
|---|---|
| Call the backend endpoint domain with no SigV4 signature | Rejected by Lambda before the function runs. |
| Call `https://<CloudFrontDomain>/graphql` with no tokens and a non-sign-in operation | 403 `unauthenticated`. |
| Send both `X-Edge-Caller-Proof` and `X-Edge-Auth` | 403 `ambiguous_caller`. |
| Send a proof with `X-Edge-Audience` for a different host | 403 `bad_audience`. |
| Reuse the same proof a second time | 403 `proof_replayed`. |
| Send a proof whose signed headers lack `x-edge-nonce`, or an `X-Edge-Nonce` that is not 32 hex characters | 403 `bad_proof`. |
| Run `edge confirm-link` with a wrong code, an expired code or a code made for another caller | 403 `confirm_failed`, the same body each time. |
| Confirm a link for a caller that another account already holds | 409 `caller_already_linked`. |
| Start a link for an app client ID that is not in `m2mClientIds` | 400 on `/auth/links/add`. |
| `GET <publicBaseUrl>/auth/login?intent=link&...` (the old plugin flow) | Refused, never a redirect to the plugin. |
| Use a proof older than its 60 seconds | 403 `proof_expired`. |
| Use a role that was never linked | 403 `not_linked`. |
| A linked caller whose link has expired (in a dev stack, deploy with `linkTtlDays=1` and wait a day) | 403 `link_expired`. |
| `/s3/sign` for a bucket that is not one of the profile's Pods | 403 `bucket_not_allowed`. |
| `/s3/sign` for a key with `..`, an empty segment, the wrong prefix, or any of `*`, `?`, `$` | 403 `key_not_allowed`. |
| `/s3/sign` with `expiresIn` above 3000 | 400 `bad_request`. |
| `GET <publicBaseUrl>/auth/login?...&port=4000` | 400, never a redirect. |
| `POST /auth/links/add` or `/auth/links/revoke` with a foreign `Origin` or a wrong CSRF value | 403. |

Also confirm that the logs for these calls contain no token, signature or full presigned URL (sections 5 and the Logs Insights queries).

## 5. Observability

### Log groups and fields

Both functions write JSON lines to their log group (retention `logRetentionDays`).

- **Backend** (`/actionboard/edge-auth/<namePrefix>-backend`): one line per request with `msg` (`request`), `requestId` (the `lambda-web-request-id` header), `route` (`/graphql`, `/s3/sign` or `other`), `caller` (`cognito`, `iam`, `agentcore-jwt`, `anonymous` or `none`), `profileId`, `decision` (`allow` or `deny`), `reason`, `status` and `latencyMs`. A start line has `msg` `listening`.
- **Login** (`/actionboard/edge-auth/<namePrefix>-login`): the same shape as the backend without caller and profile: `msg` (`request`), `requestId`, `route` (the URL path), `decision`, `reason`, `status` and `latencyMs`. Notable `reason` values: `callback_nonce_mismatch`, `link_failed`, `pending_created`, `pending_cancelled`, `link_revoked`, and `unhandled_<ErrorName>`. Login lines carry no profile ID and never the confirmation code.

### Logs Insights queries

Denied calls by caller and reason:

```
fields @timestamp, caller, route, reason, status
| filter msg = "request" and decision = "deny"
| stats count() as denied by caller, reason
| sort denied desc
```

Sign requests by profile:

```
fields profileId, caller
| filter msg = "request" and route = "/s3/sign" and decision = "allow"
| stats count() as signed by profileId, caller
| sort signed desc
```

Errors by route:

```
fields route, status
| filter msg = "request" and status >= 500
| stats count() as errors by route, status
```

One request by ID:

```
fields @timestamp, route, caller, profileId, decision, reason, status, latencyMs
| filter requestId = "<request id>"
```

Slow requests:

```
filter msg = "request"
| stats pct(latencyMs, 50) as p50, pct(latencyMs, 99) as p99 by route
```

Replay and bad proofs (possible attack, or a clock problem on a caller):

```
fields @timestamp, reason
| filter msg = "request" and caller = "iam" and reason in ["proof_replayed", "bad_proof", "proof_expired", "bad_audience"]
| stats count() by reason, bin(5m)
```

Link activity (login log group):

```
fields @timestamp, reason
| filter msg = "request" and reason in ["pending_created", "pending_cancelled", "link_revoked", "link_failed", "callback_nonce_mismatch"]
| stats count() by reason, bin(1h)
```

Link confirmations and failures (backend log group):

```
fields @timestamp, caller, reason, status
| filter msg = "request" and route = "/links/confirm"
| stats count() by reason, status, bin(1h)
```

### Alarms

The stack creates no alarms (a follow-up): they depend on the operator's notification targets. Create these in the dev and production accounts, and have each alarm's description name its section here.

| Alarm | Source | Condition | First step |
|---|---|---|---|
| Backend 5xx | CloudFront `5xxErrorRate` for the distribution, or a metric filter on `status >= 500` in the backend log group | Above 1 percent for 5 minutes | Run "Errors by route". `upstream_unavailable` means AppSync, Cognito, STS or DynamoDB; `internal_error` means a code defect. Roll back (section 6) if a deploy just happened. |
| Denied-call spike | Metric filter on `decision = deny` in the backend log group | More than twice the usual rate for 15 minutes | Run "Denied calls by caller and reason". A spike of `bad_token` or `not_linked` can mean an auth regression or an attack. |
| Replay or bad-proof spike | Metric filter on `proof_replayed`, `bad_proof` in the backend log group | More than a handful in 5 minutes | Run "Replay and bad proofs". Look for one role or one source repeating. |
| Link store errors | Metric filter on `store_unavailable` and `link_decrypt_failed` in the backend log group; DynamoDB `ThrottledRequests` and `SystemErrors` for the link table | Any in 5 minutes | Check the table and the KMS key state. A disabled or deleted key stops every linked caller. |
| Refresh failures | Metric filter on `link_refresh_failed` | More than a few in an hour | Cognito refused refresh tokens: a federated session, an expired token or a pool setting change. |
| Slow requests | A metric filter on `latencyMs`, or CloudFront origin latency | p99 above the baseline you measured | Run "Slow requests". |
| Login problems | Metric filter on `reason` starting `unhandled_` and on `callback_nonce_mismatch` in the login log group | Any `unhandled_`; a burst of nonce mismatches | Check the Cognito callback URL registration and the hosted-login domain. |

Also watch the Lambda service's own throttling and error metrics for the two functions in the Region (look up the metric names in the Web Functions documentation for your Region before wiring alarms).

## 6. Rollback

The default plugin setting is unchanged, so the first rollback is on the client: **unset `ACTIONBOARD_EDGE_BACKEND` and `ACTIONBOARD_EDGE_AUTH`** (and run `actionboard-cli configure --edge-backend ""` if you saved a backend). The plugin then uses the current edge again. This needs no AWS change and applies per user.

To roll back the backend itself:

1. **Previous revision.** Each deploy creates new function revisions, and each endpoint sends 100 percent of its traffic to one revision through `RevisionWeights`. Prefer redeploying the previous known-good commit (`git checkout <previous tag or commit>`, then `npm ci` and `npx cdk deploy` with the same context values), which creates revisions from the old code and shifts traffic to them. To shift faster, set the endpoint's `RevisionWeights` to the previous revision ID in the Lambda console or API, then redeploy the previous commit so that the template and the endpoint agree again (the next CDK deploy resets the weights to its own revision). Use `npx cdk diff` to confirm which revision the template points at.
2. **Verify.** Repeat section 4 and read the response bodies.
3. **What it does not roll back.** Links created in the table and refresh tokens already stored stay as they are. Environment variables are fixed per revision, so a context change (for example `publicBaseUrl`) rolls back only by redeploying the older values. The Cognito callback URL registration stays. CloudFront and DynamoDB changes made by the stack move with the stack, not with the revision.

## 7. Teardown

1. Delete every test link at `/auth/links` (each holds an encrypted refresh token) and remove test records and objects created by the verification.
2. Confirm the stack was deployed with `destroyOnDelete=true` (dev only). With the default `false`, the link table, the KMS key, the revision bucket and the log groups are retained after a destroy and must be handled by hand.
3. With the operator's go: `npx cdk destroy -c edgeAuth:account=<account-id> -c edgeAuth:region=<region> ...` (same context as the deploy).
4. A destroyed customer managed key is scheduled for deletion after the KMS waiting period; until then it still costs money and stays visible.
5. Ask the pool owners to remove the callback URL (and the machine-to-machine client, if it was only for this stack).
6. List the account's resources tagged `Project=actionboard-edge-auth` to confirm nothing remains.
