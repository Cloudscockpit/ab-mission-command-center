# ActionBoard edge auth: CDK app

TypeScript AWS CDK app for the edge auth backend: two Lambda Web Functions (`nodejs24.x`, Arm64) behind one CloudFront distribution.

- `backend`: `IamAuth` `HomeRegion` endpoint, default behavior. CloudFront signs with origin access control (`SIGV4_ALWAYS_AMZ_AUTH`). One `AWS::Lambda::ResourcePolicy` allows `cloudfront.amazonaws.com` only with `aws:SourceArn`.
- `login`: `ApplicationManaged` `HomeRegion` endpoint, served at `/auth/*`. It is public at its own domain; its code owns all auth.
- Link table (`pk`, TTL `expiresAt`, index `byOwner`) encrypted with a customer managed KMS key. The key policy lets only the two execution roles use the key directly (login: `kms:Encrypt`, backend: `kms:Decrypt`, both only with a `profileId` and `pk` encryption context), plus DynamoDB through `kms:ViaService` for table encryption. Everyone else is denied.
- Presign role: trusts only the backend execution role (with a `profileId` session tag); `s3:GetObject` and `s3:PutObject` only under the allowed prefixes of the Pod buckets. The backend narrows each session to one object and one action with an inline session policy.
- Revisions: handlers are bundled with esbuild (`handlers/<name>/src/index.ts` to `index.js`, ESM, plus `{"type":"module"}`), uploaded to a versioned bucket, and referenced by key and version. Synth fails with a clear message if an entry file is missing.
- Configuration reaches handlers as revision environment variables (the Web Functions docs allow them; they are immutable per revision, so a change creates a new revision).
- AppSync API key secret (Interface I8): the ActionBoard AppSync APIs authorize with an API key, so the backend sends `x-api-key` read from `AppSyncApiKeySecret` (only the backend role can read it; the template holds no value). The operator puts the key in after the first deploy (runbook, section 3).
- One stack per ActionBoard site, each in its own Region. Site values live in a gitignored `deploy/<site>.local.json` (copy `deploy/site.example.json`) passed with `-c edgeAuth:siteFile=...`.

## Use

```
npm ci
npx tsc --noEmit
npx cdk synth --strict     # no AWS credentials needed
```

cdk-nag `AwsSolutionsChecks` runs on synth. Each acknowledgement has a written reason in `lib/edge-auth-stack.ts`.

## Context

All values come from CDK context (`cdk.json` holds fake placeholders; override with a site file or `-c edgeAuth:<key>=...`). Nothing account-specific is committed.

| Key | Purpose |
|---|---|
| `siteFile` | path of a gitignored JSON file with the values below for one site; overrides `cdk.json`, refuses unknown keys |
| `account`, `region` | deploy target. The home Region must offer Web Functions (not documented; confirm first) |
| `stackName`, `namePrefix`, `environment` | names and the `Environment` tag |
| `destroyOnDelete` | `true` makes the table, key, bucket and logs deletable (dev only; default keeps them) |
| `logRetentionDays` | a valid CloudWatch retention value (default 30) |
| `linkTtlDays` | link lifetime (default 30) |
| `publicBaseUrl` | the public base URL of the CloudFront domain (set after the first deploy, or use a custom domain) |
| `cognitoDomain`, `cognitoClientId`, `cognitoUserPoolId`, `m2mClientIds` | Cognito settings (comma list for client IDs) |
| `appsyncUrl` | AppSync GraphQL URL |
| `podBucketPattern`, `s3KeyPrefixes` | Pod bucket name glob and comma list of allowed key prefixes |
| `crossAccountCallerPrincipals` | optional array of exact IAM role ARNs or 12-digit account IDs added to the single resource policy as `lambda:InvokeWebFunctionEndpoint` on the backend endpoint; wildcards are refused at synth (default empty) |
| `stsRegions` | comma list of regional STS hosts the proof check may call |

Handler dependencies (I5) and tooling are pinned exactly in `package.json`.
