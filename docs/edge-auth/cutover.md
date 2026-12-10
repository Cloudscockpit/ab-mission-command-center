# Edge auth cutover plan

The AWS auth backend is opt-in. This plan describes how, and whether, it ever becomes the plugin's default. Nothing in it is scheduled: each step waits for the criteria below and for a separate decision by the operator.

## Current state

- The Cloudflare Worker (the `DEFAULT_EDGE_PROXY_URL` constant in `actionboard_cli/common.py`) keeps serving all users.
- With `ACTIONBOARD_EDGE_BACKEND` and `ACTIONBOARD_EDGE_AUTH` unset, the plugin behaves exactly as before. Users, agents and tests opt in by setting them (see `callers.md`).
- The AWS backend runs side by side with the Worker. Neither depends on the other.

## Criteria for changing the plugin default

All must hold, each with evidence recorded where the operator can read it.

1. The backend has run in a production account (not only dev) for an agreed period with no unexplained 5xx and no open High or Critical security finding (`threat-model.md`).
2. The runbook's verification (section 4 of `runbook.md`), including the negative checks, passed on the production stack after the last deploy.
3. The route contract holds against the real AppSync API: every operation class works for `cognito` callers, file upload and download round-trip, and the sign-in page works for email and password, Google and LinkedIn.
4. The pool owners' answers are final: callback URL registered, refresh-token behavior for federated sign-ins known and documented in `callers.md`, and the machine-to-machine client decision made.
5. Alarms from `runbook.md` exist, notify a person, and have fired and been handled at least once in a test.
6. Rollback was rehearsed: unsetting the variables returns a client to the Worker, and a backend rollback to a previous revision was tested.
7. The cost of CloudFront, the Web Functions, DynamoDB and KMS at the expected traffic is known and accepted.
8. The operator gives an explicit go for the flip.

## Steps

1. **Pilot.** A small, named group of volunteers sets the two variables and reports problems. The Worker stays the default for everyone else.
2. **Agents.** IAM and AgentCore callers are new capabilities that the Worker does not have, so they need no flip. They adopt the backend as they are linked.
3. **Default flip.** A plugin release changes the default backend to the AWS backend for `cognito` mode, in a release of its own with its own changelog entry. The Worker URL stays available through `ACTIONBOARD_EDGE_PROXY_URL`, and the release notes show how to use it. Never flip the default inside a feature change.
4. **Observation.** After the flip, watch the denied-call and 5xx alarms and the support channel for the agreed period, with the Worker still running.
5. **Retire the Worker.** Only after the observation period and a plugin version floor are agreed, the Worker is retired with the owners of the account that hosts it (below).

## Communication

- Before the pilot: tell users what changes (nothing, unless they opt in), what the two settings are, and how to go back.
- Before the flip: announce the release, the date window and the rollback in the changelog, the plugin documentation and the usual user channels, at least one release cycle ahead.
- During the flip and the observation period: name one place for problem reports, and report status there.
- Before retirement: announce the Worker's end date and the minimum plugin version that works without it. Older plugin versions keep pointing at the Worker's URL, so the notice must be long enough for them to update.

## Retiring the Worker

This is done together with the owners of the account that hosts the Worker, not by this project alone.

1. Agree the floor: the plugin version from which the AWS backend is the default, and how long older versions are supported.
2. Watch the Worker's own request metrics until traffic is at or near zero for an agreed period.
3. Stop routing to it first (disable the route or the custom domain), keep the code and configuration, and watch for complaints.
4. Delete it only after a further agreed period. Keep a record of its configuration, because the route contract was reconstructed from client code and the Worker's own behavior is the reference for anything not yet documented.
5. Remove the Worker URL's default from the plugin in a later release.

## Rollback

| Stage | Rollback |
|---|---|
| Pilot | The volunteer unsets the two variables. |
| After the flip | Users set `ACTIONBOARD_EDGE_PROXY_URL` to the Worker, or the project ships a plugin release that restores the old default. The Worker is still running, so this works immediately. |
| Backend defect | Roll the stack back one revision (section 6 of `runbook.md`). |
| After the Worker's route is disabled | Re-enable it (step 3 above keeps the code and configuration for this). |
| After the Worker is deleted | Rebuild it from the recorded configuration and the route contract, or fix forward on the AWS backend. This is the point of no easy return, so keep the earlier steps long enough. |

What a rollback does not undo: links created in the backend and the refresh tokens stored for them remain until they expire or are revoked, and the Cognito callback URL stays registered.
