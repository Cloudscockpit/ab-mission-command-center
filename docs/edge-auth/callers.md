# Setting up callers

Each caller type needs the backend deployed (see `runbook.md`) and the values of the stack outputs: the CloudFront domain (`CloudFrontDomain`) and the backend endpoint domain (`BackendEndpointDomain`). Below, `<public base URL>` is the stack's `publicBaseUrl` (`https://` plus the CloudFront domain, or a custom domain), and `<endpoint domain>` is `BackendEndpointDomain`.

The plugin behaves exactly as before unless `ACTIONBOARD_EDGE_BACKEND` is set. Setting it together with `ACTIONBOARD_EDGE_PROXY_URL` stops with an error that names both.

| Caller | `ACTIONBOARD_EDGE_AUTH` | `ACTIONBOARD_EDGE_BACKEND` | Needs a link |
|---|---|---|---|
| A person | `cognito` (the default once a backend is set) | `<public base URL>` | No |
| An IAM role | `iam` | `https://<endpoint domain>` | Yes, for the role |
| An AgentCore agent, execution role | `iam` | `https://<endpoint domain>` | Yes, for the role |
| An AgentCore agent, JWT | `agentcore-jwt` | `<public base URL>` | Yes, for the app client |

## Choosing the site (Region)

One backend is deployed per ActionBoard site, in that site's AWS Region, and the plugin user picks the site instead of typing a URL:

| Site code | Site | AWS Region |
|---|---|---|
| `bd` | Bangladesh (actionboard.com.bd) | `ap-southeast-1` |
| `us` | United States (actionboard.ai) | `us-east-1` |

```sh
export ACTIONBOARD_EDGE_REGION=bd          # for one shell; same as setting ACTIONBOARD_EDGE_BACKEND to that site's URL
actionboard-cli configure --edge-region bd --edge-auth cognito   # or save it once
```

The plugin knows each site's public base URL (`EDGE_BACKENDS` in `actionboard_cli/common.py`). A site whose backend is not deployed yet is refused with a message that names the deployed ones. `ACTIONBOARD_EDGE_REGION` and `ACTIONBOARD_EDGE_BACKEND` together, or `--edge-region` with `--edge-backend`, is an error. `--edge-region` saves that site's URL as the trusted `edge_backend`, so everything below about `edge_backend` applies to it too. The `iam` and `agentcore-jwt` rows of the table above still take the endpoint domain or base URL from the stack outputs of the chosen site.

## People: sign in through the plugin

Use environment variables for one shell:

```sh
export ACTIONBOARD_EDGE_BACKEND="<public base URL>"
export ACTIONBOARD_EDGE_AUTH=cognito
actionboard-cli login            # or `ab login`; opens the backend's sign-in page
```

Or save the backend once, so that the project file `.actionboard/config.json` may select it:

```sh
actionboard-cli configure --edge-backend "<public base URL>" --edge-auth cognito
```

Notes:

- `--edge-backend` must be an `https://` URL with a host and no user info, query or fragment. Pass `""` to clear it.
- `edge_backend` and `edge_auth` in `.actionboard/config.json` are honored only when the URL's scheme, host, port and path all match the backend saved in the user-level credentials file. Otherwise the plugin ignores them and says so, because project files are untrusted input.
- Sign-in offers email and password, Google and LinkedIn through the Cognito hosted login. The sign-in page needs its callback URL registered on the Cognito app client (see `runbook.md`, prerequisites).
- To go back to the current edge, unset `ACTIONBOARD_EDGE_BACKEND` and `ACTIONBOARD_EDGE_AUTH` (and clear the saved value with `actionboard-cli configure --edge-backend ""`).
- Sessions that started with Google or LinkedIn may not renew; the pool owners' answer decides how long a link for such a profile lasts (see "Limits" below).

## IAM roles

### 1. Allow the role to call the endpoint

Attach this identity policy to the role. `<endpoint ARN>` is the ARN of the backend endpoint (the `prod` endpoint of the backend Web Function). It is the stack output `BackendEndpointArn`. The stack also outputs `LoginEndpointArn`, `BackendFunctionArn` and `LoginFunctionArn`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "lambda:InvokeWebFunctionEndpoint",
      "Resource": "<endpoint ARN>"
    }
  ]
}
```

The role needs no permission for the caller proof: `sts:GetCallerIdentity` is always allowed.

**Same account.** For an `IamAuth` endpoint, an identity policy like the one above is enough for a role in the account that owns the endpoint.

**Cross-account.** The caller's account needs the identity policy above, and the endpoint's account must also allow the principal in the Web Function's resource-based policy. Put the principal in the stack's optional context list `crossAccountCallerPrincipals`, an array of exact IAM role ARNs or 12-digit account IDs (wildcards are refused at synth), for example `-c 'edgeAuth:crossAccountCallerPrincipals=["arn:aws:iam::111122223333:role/example-agent-role"]'`. The stack adds one `lambda:InvokeWebFunctionEndpoint` statement per entry to its single resource-based policy and redeploys. Listing an account ID admits every principal in that account that also has the identity policy, so prefer a role ARN. Do not add the statement with `put-resource-policy`: a function has one resource-based policy and that call replaces it whole, which would remove the CloudFront statement.

### 2. Link the role to a profile

A role acts only for a profile that a signed-in user linked it to, and the link works only after the role itself confirms it. This proves that the person who typed the ARN controls the role.

1. Open `<public base URL>/auth/login?intent=manage` in a browser and sign in. You land on `<public base URL>/auth/links`. The page session lasts 15 minutes.
2. Under "Link an IAM role or AgentCore app client", enter the role ARN, for example `arn:aws:iam::111122223333:role/example-agent-role`, and choose "Link".
3. The browser goes through a fresh hosted login. It must finish as the same account that opened the page; if a different account finishes it, the link is refused.
4. The page shows a confirmation code once. Copy it now; it is not shown again, and it is valid for 15 minutes. Until it is confirmed the link is pending and grants nothing.
5. Run the confirmation as the role (see step 3 below for the settings), with the code on standard input or `--code`:

```sh
printf '%s' "<code>" | actionboard-cli edge confirm-link
actionboard-cli edge confirm-link --code "<code>"
```

It prints `linked` on success, or `link not confirmed: <error>`. A wrong, expired or foreign code always gives `confirm_failed`, with the same body whatever the reason. `caller_already_linked` means another account holds an active link for this role. Standard input keeps the code out of the shell history and the process list.

6. The page now lists the link under "Linked callers" with its expiry. Until then it appears under "Pending links", where you can cancel it (`POST /auth/links/cancel`). A role path is dropped when the link is stored (`.../role/team/name` becomes `.../role/name`), because STS reports the role without its path and role names are unique per account.

A caller can have one link. Confirming as the same account that already owns the link renews it and restarts its lifetime.

### 3. Use the plugin in `iam` mode

```sh
export ACTIONBOARD_EDGE_BACKEND="https://<endpoint domain>"
export ACTIONBOARD_EDGE_AUTH=iam
export AWS_REGION=<a Region listed in the stack's stsRegions>
```

- The plugin signs every request with SigV4 for the service `lambda` (with `X-Amz-Content-SHA256`), builds the caller proof and `X-Edge-Audience`, sends `X-Edge-Pod-Id`, and skips its own Pod token exchange. It sends no ActionBoard tokens.
- The Region in `AWS_REGION` (or `AWS_DEFAULT_REGION`) is the Region of the STS host in the proof. It must be one of the stack's `stsRegions`, or the backend answers `bad_proof`.
- Name the Pod with `ab select --pod <podId> --board <boardId>`, or have the config file carry `pod_id`. Pod-class operations without a Pod return `pod_id_required`.
- Credentials: the plugin reads `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN`, or a shared credentials file named by `AWS_SHARED_CREDENTIALS_FILE` with `AWS_PROFILE`. For the standard AWS chain (profiles, SSO, container and instance roles), install the package with its optional `aws` extra (`actionboard-mcp[aws]`). The extra adds only `botocore`; the signer itself uses the standard library.

## AgentCore agents

### Execution-role path (recommended)

An agent that runs on AgentCore Runtime has an execution role. Treat that role as an IAM role:

1. Add the identity policy above to the execution role.
2. Link the execution role's ARN at `/auth/links` and confirm it from the agent with `actionboard-cli edge confirm-link`, as above.
3. In the agent's code, run the plugin in `iam` mode (the settings above). Use the Region of the Runtime for `AWS_REGION` and keep it in the stack's `stsRegions`.

The credentials the agent signs with are the role's session credentials, so the backend resolves them to `link#iam-role#<role ARN>`.

### JWT path through AgentCore Identity (depends on the pool owners)

This path needs a machine-to-machine app client (client-credentials grant) on the Cognito pool. It is not available until the pool owners add one and its ID is listed in the stack's `m2mClientIds`. Until then, use the execution-role path.

1. Configure an AgentCore Identity OAuth2 credential provider for that app client, following the AgentCore documentation, and have the agent obtain its access token from the provider.
2. Put the token in the agent's environment as `ACTIONBOARD_EDGE_JWT`. The plugin sends it as `Authorization: Bearer <JWT>` and never prints it.
3. Link the app client: at `/auth/links` enter the app client ID instead of a role ARN. Only app client IDs listed in the stack's `m2mClientIds` are accepted.
4. Run the plugin with `ACTIONBOARD_EDGE_AUTH=agentcore-jwt` and `ACTIONBOARD_EDGE_BACKEND="<public base URL>"` (CloudFront, not the endpoint domain), and name the Pod as above.
5. Confirm the link from the agent with the code the page showed: `actionboard-cli edge confirm-link` (the JWT in `ACTIONBOARD_EDGE_JWT` identifies the agent).

The token has no user. The backend identifies the agent by the token's `client_id` and acts for the profile only through the link.

## Listing, revoking and expiry

- **List.** `<public base URL>/auth/links` shows the links that the signed-in account owns, with each expiry time. It shows only your own links.
- **Revoke.** Choose "Revoke" next to a linked caller. The item is deleted, and the backend reads the link on every request, so the next request from that caller gets 403 (`not_linked`). Revoking does not end sessions that Cognito already issued: access tokens the backend fetched earlier live until their own expiry (about an hour), and the refresh token itself stays valid in Cognito until it expires or the user signs out everywhere in Cognito. See `threat-model.md`.
- **Expiry.** A link lasts 30 days by default (`linkTtlDays`, counted from creation or the last re-link). After that the backend answers `link_expired` even before DynamoDB removes the item, and the owner links again. A Cognito refresh token can also end the link sooner: `link_refresh_failed` means Cognito refused the refresh.
- **Cancel.** A pending link can be cancelled at `/auth/links` before it is confirmed. It also expires on its own after 15 minutes.
- **Renew.** Link the same caller again as the same account, and confirm it again.

## Limits

- Google and LinkedIn profiles: if the app client issues no renewable refresh token for federated sessions, the sign-in that creates the link returns no refresh token and the link is refused (`sign-in returned no refresh token`), or the link lasts only as long as the user's Cognito session. The pool owners' answer decides this (see `runbook.md`).
- Every link acts with the full rights of the account that created it. Link only roles and app clients you control, and prefer an account made for agents.
- `/s3/sign` accepts `expiresIn` from 1 to 3000 seconds, and refuses object keys that contain `*`, `?` or `$`.
- The proof carries a signed `X-Edge-Nonce` (16 random bytes in hex, new for every request), which the plugin adds on its own. A caller that builds proofs itself must sign `host;x-edge-audience;x-edge-nonce`.
