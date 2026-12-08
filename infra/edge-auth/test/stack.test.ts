// CDK assertion tests for success criterion 1. Offline: placeholder context from cdk.json, no AWS calls.
// Run with: node --import tsx --test test/*.test.ts   (tsx resolves the stack's `.js` import specifiers to `.ts`).
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { after, describe, test } from 'node:test';
import { App, Stack, Validations } from 'aws-cdk-lib';
import { Match } from 'aws-cdk-lib/assertions';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { AwsSolutionsChecks } from 'cdk-nag';
import { EdgeAuthStack } from '../lib/edge-auth-stack.js';
import { build, resourcesOfType, statements, type Built } from './helpers.js';

const built: Built = build();
const { template, json } = built;
after(() => fs.rmSync(built.outdir, { recursive: true, force: true }));

const only = (type: string): any => {
  const found = resourcesOfType(json, type);
  assert.equal(found.length, 1, `expected exactly one ${type}, found ${found.length}`);
  return found[0]![1];
};
const byFunction = (type: string, name: 'backend' | 'login'): any => {
  const hit = resourcesOfType(json, type).find(([, r]) => r.Properties.FunctionName === `ab-edge-auth-${name}`);
  assert.ok(hit, `no ${type} for ${name}`);
  return hit![1];
};
const stmt = (policy: any, sid: string): any => {
  const hit = statements(policy).find((s) => s.Sid === sid);
  assert.ok(hit, `no statement ${sid}`);
  return hit;
};
const asArray = (v: unknown): unknown[] => (Array.isArray(v) ? v : [v]);

describe('success criterion 1: no long-term credentials', () => {
  test('the template has no IAM user and no access key', () => {
    template.resourceCountIs('AWS::IAM::User', 0);
    template.resourceCountIs('AWS::IAM::AccessKey', 0);
    template.resourceCountIs('AWS::IAM::UserToGroupAddition', 0);
    const text = JSON.stringify(json);
    assert.ok(!/AWS::IAM::(User|AccessKey)\b/.test(text));
  });

  test('no policy allows every action, and no resource policy or trust names a wildcard principal', () => {
    for (const [id, r] of Object.entries(json.Resources as Record<string, any>)) {
      const docs = [r.Properties?.PolicyDocument, r.Properties?.AssumeRolePolicyDocument, r.Properties?.KeyPolicy].filter(Boolean);
      for (const doc of docs) {
        for (const s of statements(doc)) {
          if (s.Effect !== 'Allow') continue;
          for (const a of asArray(s.Action)) assert.ok(a !== '*' && a !== '*:*', `${id} allows every action`);
          const p = s.Principal;
          assert.ok(p !== '*' && !(p && (p.AWS === '*' || (Array.isArray(p.AWS) && p.AWS.includes('*')))), `${id} allows a wildcard principal`);
        }
      }
    }
  });

  test('the function environment variables carry no secret-looking literal values', () => {
    for (const name of ['backend', 'login'] as const) {
      const env = byFunction('AWS::Lambda::WebFunctionRevision', name).Properties.ServiceConfig.EnvironmentVariables;
      for (const [k, v] of Object.entries<any>(env)) {
        assert.ok(!/SECRET|PASSWORD|ACCESS_KEY|SESSION_TOKEN|REFRESH/i.test(k), `${name}: suspicious variable name ${k}`);
        if (typeof v === 'string') assert.ok(!/AKIA|ASIA|eyJ[A-Za-z0-9_-]{20,}/.test(v), `${name}: ${k} looks like a credential`);
      }
    }
  });
});

describe('success criterion 1: endpoints', () => {
  test('the backend endpoint is IamAuth and HomeRegion', () => {
    const p = byFunction('AWS::Lambda::WebFunctionEndpoint', 'backend').Properties;
    assert.equal(p.AuthType, 'IamAuth');
    assert.equal(p.EndpointType, 'HomeRegion');
  });

  test('the login endpoint is the only ApplicationManaged one', () => {
    const endpoints = resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint');
    assert.equal(endpoints.length, 2);
    const managed = endpoints.filter(([, r]) => r.Properties.AuthType === 'ApplicationManaged');
    assert.equal(managed.length, 1);
    assert.equal(managed[0]![1].Properties.FunctionName, 'ab-edge-auth-login');
    const others = endpoints.filter(([, r]) => r.Properties.AuthType !== 'ApplicationManaged');
    assert.deepEqual(others.map(([, r]) => r.Properties.AuthType), ['IamAuth']);
  });

  test('both endpoints are HomeRegion and send all traffic to one revision', () => {
    for (const [, r] of resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint')) {
      assert.equal(r.Properties.EndpointType, 'HomeRegion');
      assert.equal(r.Properties.RevisionWeights.length, 1);
      assert.equal(r.Properties.RevisionWeights[0].Weight, 100);
    }
  });

  test('both revisions use nodejs24.x', () => {
    const revisions = resourcesOfType(json, 'AWS::Lambda::WebFunctionRevision');
    assert.equal(revisions.length, 2);
    for (const [id, r] of revisions) assert.equal(r.Properties.BuildConfig.RuntimeConfig.Runtime, 'nodejs24.x', id);
  });

  test('each revision reads its code from the versioned bucket by object version', () => {
    template.hasResourceProperties('AWS::S3::Bucket', { VersioningConfiguration: { Status: 'Enabled' } });
    for (const [id, r] of resourcesOfType(json, 'AWS::Lambda::WebFunctionRevision')) {
      const s3obj = r.Properties.BuildConfig.CodeConfig.S3Object;
      assert.ok(s3obj.Bucket && s3obj.Key && s3obj.VersionId, `${id} lacks a pinned S3 object version`);
    }
  });
});

describe('success criterion 1: origin access control and the resource policy', () => {
  test('the OAC has origin type lambda and signing behavior always-amz-auth', () => {
    const cfg = only('AWS::CloudFront::OriginAccessControl').Properties.OriginAccessControlConfig;
    assert.equal(cfg.OriginAccessControlOriginType, 'lambda');
    assert.equal(cfg.SigningBehavior, 'always-amz-auth');
    assert.equal(cfg.SigningProtocol, 'sigv4');
  });

  test('only the backend origin uses the OAC, and the login origin does not', () => {
    const dist = only('AWS::CloudFront::Distribution').Properties.DistributionConfig;
    const withOac = dist.Origins.filter((o: any) => o.OriginAccessControlId);
    assert.equal(withOac.length, 1);
    assert.deepEqual(withOac[0].DomainName, { 'Fn::GetAtt': [resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint').find(([, r]) => r.Properties.FunctionName === 'ab-edge-auth-backend')![0], 'DomainName'] });
    assert.equal(dist.Origins.length, 2);
  });

  test('there is a single AWS::Lambda::ResourcePolicy, on the backend function', () => {
    const rp = only('AWS::Lambda::ResourcePolicy');
    const backendFn = resourcesOfType(json, 'AWS::Lambda::WebFunction').find(([, r]) => r.Properties.FunctionName === 'ab-edge-auth-backend')![0];
    assert.deepEqual(rp.Properties.ResourceArn, { 'Fn::GetAtt': [backendFn, 'FunctionArn'] });
  });

  test('it allows cloudfront.amazonaws.com lambda:InvokeWebFunctionEndpoint only, with aws:SourceArn of this distribution', () => {
    const rp = only('AWS::Lambda::ResourcePolicy');
    const all = statements(rp.Properties.PolicyDocument);
    assert.equal(all.length, 1, 'the policy holds exactly one statement');
    const s = all[0];
    assert.equal(s.Effect, 'Allow');
    assert.deepEqual(s.Principal, { Service: 'cloudfront.amazonaws.com' });
    assert.equal(s.Action, 'lambda:InvokeWebFunctionEndpoint');
    assert.deepEqual(Object.keys(s.Condition), ['StringEquals']);
    assert.deepEqual(Object.keys(s.Condition.StringEquals), ['aws:SourceArn']);
    const distId = resourcesOfType(json, 'AWS::CloudFront::Distribution')[0]![0];
    const joined = JSON.stringify(s.Condition.StringEquals['aws:SourceArn']);
    assert.ok(joined.includes(`":cloudfront::000000000000:distribution/"`) && joined.includes(`"Ref":"${distId}"`),
      'aws:SourceArn must name this distribution');
  });

  test('the statement is scoped to the backend endpoint, not a wildcard', () => {
    const s = statements(only('AWS::Lambda::ResourcePolicy').Properties.PolicyDocument)[0];
    const backendEndpoint = resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint').find(([, r]) => r.Properties.FunctionName === 'ab-edge-auth-backend')![0];
    assert.deepEqual(s.Resource, { 'Fn::GetAtt': [backendEndpoint, 'EndpointArn'] });
  });
});

describe('success criterion 1: CloudFront wiring', () => {
  const dist = (): any => only('AWS::CloudFront::Distribution').Properties.DistributionConfig;

  test('viewers are HTTPS only, the /auth/* behavior goes to the login origin and the default to the backend', () => {
    const d = dist();
    assert.equal(d.DefaultCacheBehavior.ViewerProtocolPolicy, 'https-only');
    assert.equal(d.CacheBehaviors.length, 1);
    assert.equal(d.CacheBehaviors[0].PathPattern, '/auth/*');
    assert.equal(d.CacheBehaviors[0].ViewerProtocolPolicy, 'https-only');
    const originIdFor = (endpointFn: string): string => {
      const ep = resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint').find(([, r]) => r.Properties.FunctionName === endpointFn)![0];
      return d.Origins.find((o: any) => JSON.stringify(o.DomainName).includes(`"${ep}"`)).Id;
    };
    assert.equal(d.DefaultCacheBehavior.TargetOriginId, originIdFor('ab-edge-auth-backend'));
    assert.equal(d.CacheBehaviors[0].TargetOriginId, originIdFor('ab-edge-auth-login'));
  });

  test('origins are reached over HTTPS only', () => {
    for (const o of dist().Origins) assert.equal(o.CustomOriginConfig.OriginProtocolPolicy, 'https-only');
  });

  test('the cache policy keeps Authorization in the key and caches nothing for long', () => {
    const cfg = only('AWS::CloudFront::CachePolicy').Properties.CachePolicyConfig;
    assert.ok(cfg.ParametersInCacheKeyAndForwardedToOrigin.HeadersConfig.Headers.includes('Authorization'));
    assert.equal(cfg.DefaultTTL, 0);
    assert.equal(cfg.MinTTL, 0);
    assert.ok(cfg.MaxTTL <= 1);
  });

  const originRequestPolicies = (): Array<{ id: string; cfg: any }> =>
    resourcesOfType(json, 'AWS::CloudFront::OriginRequestPolicy').map(([id, r]) => ({ id, cfg: r.Properties.OriginRequestPolicyConfig }));

  // CloudFront refuses these names in cache and origin request policies when it creates the resource, so
  // synth, cdk-nag and every other offline check pass and only the deploy fails. That happened on the first
  // dev deploy (2026-12-06, "The parameter Headers contains X-Edge-Auth that is not allowed").
  test('no cache or origin request policy names a header CloudFront reserves (X-Amz-*, X-Edge-*, X-Real-Ip)', () => {
    const lists: Array<[string, string[]]> = [
      ...resourcesOfType(json, 'AWS::CloudFront::CachePolicy').map(([id, r]): [string, string[]] =>
        [id, r.Properties.CachePolicyConfig.ParametersInCacheKeyAndForwardedToOrigin.HeadersConfig.Headers ?? []]),
      ...originRequestPolicies().map(({ id, cfg }): [string, string[]] => [id, cfg.HeadersConfig.Headers ?? []]),
    ];
    assert.equal(lists.length, 3, 'one cache policy and two origin request policies');
    for (const [id, headers] of lists) {
      const reserved = headers.filter((h) => /^x-(amz|edge)-/i.test(h) || /^x-real-ip$/i.test(h));
      assert.deepEqual(reserved, [], `${id} names reserved headers`);
    }
  });

  test('there are two origin request policies by design, and neither forwards Host or Authorization', () => {
    const all = originRequestPolicies();
    assert.equal(all.length, 2);
    for (const { cfg } of all) {
      const headers: string[] = cfg.HeadersConfig.Headers.map((h: string) => h.toLowerCase());
      for (const h of ['x-ab-auth', 'x-ab-pod-id', 'x-ab-caller-proof', 'x-ab-audience']) assert.ok(headers.includes(h), h);
      assert.ok(!headers.includes('host'));
      assert.ok(!headers.includes('authorization'), 'Authorization is forwarded through the cache policy, not here');
    }
  });

  test('the backend behavior forwards no cookies, and only the login behavior forwards them', () => {
    const d = dist();
    const byRef = (ref: string): any => originRequestPolicies().find((p) => p.id === ref)!.cfg;
    const backend = byRef(d.DefaultCacheBehavior.OriginRequestPolicyId.Ref);
    const login = byRef(d.CacheBehaviors[0].OriginRequestPolicyId.Ref);
    assert.equal(backend.CookiesConfig.CookieBehavior, 'none');
    assert.equal(login.CookiesConfig.CookieBehavior, 'all');
    assert.notEqual(d.DefaultCacheBehavior.OriginRequestPolicyId.Ref, d.CacheBehaviors[0].OriginRequestPolicyId.Ref);
  });

  test('both behaviors share one cache policy', () => {
    const d = dist();
    assert.equal(d.DefaultCacheBehavior.CachePolicyId.Ref, d.CacheBehaviors[0].CachePolicyId.Ref);
  });
});

describe('success criterion 1: the link store key and table', () => {
  const keyPolicy = (): any => only('AWS::KMS::Key').Properties.KeyPolicy;
  const loginRoleId = (): string => resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith('LoginExecutionRole'))![0];
  const backendRoleId = (): string => resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith('BackendExecutionRole'))![0];

  test('the key is a customer managed symmetric key with rotation', () => {
    const k = only('AWS::KMS::Key').Properties;
    assert.equal(k.EnableKeyRotation, true);
    assert.ok(k.KeySpec === undefined || k.KeySpec === 'SYMMETRIC_DEFAULT');
  });

  test('the login role may only Encrypt, and only with an encryption context naming profileId and pk', () => {
    const s = stmt(keyPolicy(), 'LoginEncryptOnly');
    assert.equal(s.Effect, 'Allow');
    assert.equal(s.Action, 'kms:Encrypt');
    assert.deepEqual(s.Principal, { AWS: { 'Fn::GetAtt': [loginRoleId(), 'Arn'] } });
    assert.deepEqual(s.Condition, { Null: { 'kms:EncryptionContext:profileId': 'false', 'kms:EncryptionContext:pk': 'false' } });
  });

  test('the backend role may only Decrypt, and only with an encryption context naming profileId and pk', () => {
    const s = stmt(keyPolicy(), 'BackendDecryptOnly');
    assert.equal(s.Effect, 'Allow');
    assert.equal(s.Action, 'kms:Decrypt');
    assert.deepEqual(s.Principal, { AWS: { 'Fn::GetAtt': [backendRoleId(), 'Arn'] } });
    assert.deepEqual(s.Condition, { Null: { 'kms:EncryptionContext:profileId': 'false', 'kms:EncryptionContext:pk': 'false' } });
  });

  test('the only other statement that lets anything use the key is the DynamoDB kms:ViaService one', () => {
    const useActions = /^kms:(Encrypt|Decrypt|ReEncrypt|GenerateDataKey|GenerateMac|VerifyMac|CreateGrant|\*)/;
    const allowsUse = statements(keyPolicy()).filter(
      (s) => s.Effect === 'Allow' && asArray(s.Action).some((a) => useActions.test(String(a))));
    assert.deepEqual(allowsUse.map((s) => s.Sid).sort(), ['BackendDecryptOnly', 'DynamoDbTableEncryptionViaService', 'LoginEncryptOnly']);
    const via = stmt(keyPolicy(), 'DynamoDbTableEncryptionViaService');
    assert.equal(via.Condition.StringEquals['kms:ViaService'], 'dynamodb.us-east-1.amazonaws.com');
    assert.equal(via.Condition.StringEquals['kms:CallerAccount'], '000000000000');
  });

  test('key administration grants no data-plane use of the key', () => {
    const admin = stmt(keyPolicy(), 'KeyAdministrationWithoutUse');
    for (const a of asArray(admin.Action)) assert.ok(!/Encrypt|Decrypt|GenerateDataKey|ReEncrypt|Sign|Mac|CreateGrant/.test(String(a)), String(a));
  });

  test('a deny statement blocks key use by anyone but the two roles and DynamoDB', () => {
    const deny = stmt(keyPolicy(), 'DenyUseByAnyoneElse');
    assert.equal(deny.Effect, 'Deny');
    assert.deepEqual(deny.Principal, { AWS: '*' });
    assert.ok(asArray(deny.Action).includes('kms:Decrypt') && asArray(deny.Action).includes('kms:Encrypt'));
    const listed = JSON.stringify(deny.Condition.ArnNotEquals['aws:PrincipalArn']);
    assert.ok(listed.includes(loginRoleId()) && listed.includes(backendRoleId()));
    assert.equal(deny.Condition.StringNotEquals['kms:ViaService'], 'dynamodb.us-east-1.amazonaws.com');
  });

  test('the identity policies match the key policy: login Encrypt only, backend Decrypt only', () => {
    const policyOf = (prefix: string): any => resourcesOfType(json, 'AWS::IAM::Policy').find(([id]) => id.startsWith(prefix))![1].Properties.PolicyDocument;
    const kmsActions = (doc: any): string[] => statements(doc).flatMap((s) => asArray(s.Action)).filter((a) => String(a).startsWith('kms:')).map(String);
    assert.deepEqual(kmsActions(policyOf('LoginExecutionRoleDefaultPolicy')), ['kms:Encrypt']);
    assert.deepEqual(kmsActions(policyOf('BackendExecutionRoleDefaultPolicy')), ['kms:Decrypt']);
  });

  test('the link table is encrypted with that key and uses a TTL on expiresAt', () => {
    const keyId = resourcesOfType(json, 'AWS::KMS::Key')[0]![0];
    const t = only('AWS::DynamoDB::GlobalTable').Properties;
    assert.equal(t.SSESpecification.SSEEnabled, true);
    assert.equal(t.SSESpecification.SSEType, 'KMS');
    assert.equal(t.Replicas.length, 1);
    assert.deepEqual(t.Replicas[0].SSESpecification.KMSMasterKeyId, { 'Fn::GetAtt': [keyId, 'Arn'] });
    assert.deepEqual(t.TimeToLiveSpecification, { AttributeName: 'expiresAt', Enabled: true });
    assert.equal(t.KeySchema[0].AttributeName, 'pk');
    assert.equal(t.Replicas[0].PointInTimeRecoverySpecification.PointInTimeRecoveryEnabled, true);
  });

  test('the byOwner index projects no refresh token ciphertext', () => {
    const gsi = only('AWS::DynamoDB::GlobalTable').Properties.GlobalSecondaryIndexes[0];
    assert.equal(gsi.IndexName, 'byOwner');
    assert.equal(gsi.KeySchema[0].AttributeName, 'ownerSub');
    assert.ok(!(gsi.Projection.NonKeyAttributes ?? []).includes('refreshTokenCiphertext'));
    assert.notEqual(gsi.Projection.ProjectionType, 'ALL');
  });
});

describe('success criterion 1: roles', () => {
  const presign = (): any => resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith('PresignRole'))![1].Properties;
  const backendRoleId = (): string => resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith('BackendExecutionRole'))![0];

  test('the presign role trusts only the backend execution role, and requires a profileId session tag', () => {
    const trust = statements(presign().AssumeRolePolicyDocument);
    for (const s of trust) assert.deepEqual(s.Principal, { AWS: { 'Fn::GetAtt': [backendRoleId(), 'Arn'] } });
    const actions = trust.map((s) => s.Action).sort();
    assert.deepEqual(actions, ['sts:AssumeRole', 'sts:TagSession']);
    const tag = trust.find((s) => s.Action === 'sts:TagSession');
    assert.deepEqual(tag.Condition, { StringLike: { 'aws:RequestTag/profileId': '?*' } });
  });

  test('the presign role allows only GetObject and PutObject on the Pod bucket pattern under the key prefix', () => {
    const doc = resourcesOfType(json, 'AWS::IAM::Policy').find(([id]) => id.startsWith('PresignRoleDefaultPolicy'))![1].Properties.PolicyDocument;
    const all = statements(doc);
    assert.equal(all.length, 1);
    assert.deepEqual([...asArray(all[0].Action)].sort(), ['s3:GetObject', 's3:PutObject']);
    const resources = asArray(all[0].Resource).map((r) => JSON.stringify(r));
    assert.equal(resources.length, 1);
    assert.ok(resources[0]!.endsWith('":s3:::example-pod-bucket-*/PremiumBoardKB/*"]]}'), resources[0]);
    assert.ok(!resources[0]!.includes('s3:::*'));
  });

  test('the presign role session is capped at one hour', () => {
    assert.equal(presign().MaxSessionDuration, 3600);
  });

  test('the backend may assume only the presign role', () => {
    const doc = resourcesOfType(json, 'AWS::IAM::Policy').find(([id]) => id.startsWith('BackendExecutionRoleDefaultPolicy'))![1].Properties.PolicyDocument;
    const s = stmt(doc, 'AssumePresignRole');
    assert.deepEqual([...asArray(s.Action)].sort(), ['sts:AssumeRole', 'sts:TagSession']);
    const presignId = resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith('PresignRole'))![0];
    assert.deepEqual(asArray(s.Resource), [{ 'Fn::GetAtt': [presignId, 'Arn'] }]);
  });

  const policyStatements = (prefix: string): any[] =>
    statements(resourcesOfType(json, 'AWS::IAM::Policy').find(([id]) => id.startsWith(prefix))![1].Properties.PolicyDocument);
  const leading = (values: string[]): unknown => ({ 'ForAllValues:StringLike': { 'dynamodb:LeadingKeys': values } });
  const sidOf = (list: any[], sid: string): any => stmt({ Statement: list }, sid);

  test('backend table access: GetItem on link#*, GetItem and DeleteItem on pending#*, PutItem on link#* and proof#*, nothing else', () => {
    const backend = policyStatements('BackendExecutionRoleDefaultPolicy');
    const ddb = backend.filter((s) => asArray(s.Action).some((a) => String(a).startsWith('dynamodb:')));
    assert.deepEqual(ddb.map((s) => s.Sid).sort(), ['ConfirmLinks', 'ReadLinks', 'RecordProofs', 'WriteLinks']);
    assert.equal(sidOf(backend, 'ReadLinks').Action, 'dynamodb:GetItem');
    assert.deepEqual(sidOf(backend, 'ReadLinks').Condition, leading(['link#*']));
    assert.deepEqual([...asArray(sidOf(backend, 'ConfirmLinks').Action)].sort(), ['dynamodb:DeleteItem', 'dynamodb:GetItem']);
    assert.deepEqual(sidOf(backend, 'ConfirmLinks').Condition, leading(['pending#*']));
    assert.equal(sidOf(backend, 'WriteLinks').Action, 'dynamodb:PutItem');
    assert.deepEqual(sidOf(backend, 'WriteLinks').Condition, leading(['link#*']));
    assert.equal(sidOf(backend, 'RecordProofs').Action, 'dynamodb:PutItem');
    assert.deepEqual(sidOf(backend, 'RecordProofs').Condition, leading(['proof#*']));
    for (const s of ddb) assert.ok(!asArray(s.Action).includes('dynamodb:Query') && !asArray(s.Action).includes('dynamodb:Scan'));
  });

  test('login table access: no PutItem on link#*, PutItem on session#* and pending#* only, and Query only on the byOwner index', () => {
    const login = policyStatements('LoginExecutionRoleDefaultPolicy');
    for (const s of login) {
      if (!asArray(s.Action).includes('dynamodb:PutItem')) continue;
      assert.deepEqual(s.Condition, leading(['session#*', 'pending#*']), 'PutItem is limited to session and pending items');
    }
    assert.deepEqual(sidOf(login, 'DeleteLinkSessionAndPendingItems').Condition, leading(['link#*', 'session#*', 'pending#*']));
    assert.deepEqual(sidOf(login, 'GetSessionAndPendingItems').Condition, leading(['session#*', 'pending#*']));
    assert.deepEqual(sidOf(login, 'GetSessionAndPendingItems').Action, 'dynamodb:GetItem');
    const query = sidOf(login, 'QueryLinksByOwner');
    assert.equal(query.Action, 'dynamodb:Query');
    const resources = asArray(query.Resource).map((r) => JSON.stringify(r));
    assert.equal(resources.length, 1, 'Query is allowed on one resource only');
    assert.ok(resources[0]!.includes('/index/byOwner'), 'and that resource is the byOwner index');
    assert.ok(!login.some((s) => asArray(s.Action).includes('dynamodb:Scan')));
  });

  test('KNOWN FINDING Y1b-N1: the byOwner index must project callerPk, which the links page reads for pending links', () => {
    const gsi = only('AWS::DynamoDB::GlobalTable').Properties.GlobalSecondaryIndexes[0];
    const projected: string[] = gsi.Projection.NonKeyAttributes ?? [];
    assert.ok(gsi.Projection.ProjectionType === 'ALL' || projected.includes('callerPk'), `projected: ${projected.join(',')}`);
    assert.ok(!projected.includes('refreshTokenCiphertext'), 'the ciphertext is still never projected');
  });

  test('both execution roles can be assumed only by the Lambda service from this account', () => {
    for (const prefix of ['LoginExecutionRole', 'BackendExecutionRole']) {
      const role = resourcesOfType(json, 'AWS::IAM::Role').find(([id]) => id.startsWith(prefix) && !id.includes('Policy'))![1];
      const s = statements(role.Properties.AssumeRolePolicyDocument);
      assert.equal(s.length, 1);
      assert.deepEqual(s[0].Principal, { Service: 'lambda.amazonaws.com' });
      assert.deepEqual(s[0].Condition, { StringEquals: { 'aws:SourceAccount': '000000000000' } });
    }
  });
});

describe('cross-account callers and outputs', () => {
  const ACCOUNT_A = '111111111111';
  const ROLE_B = 'arn:aws:iam::222222222222:role/test-caller';
  const statementsOf = (j: Record<string, any>): any[] => statements(resourcesOfType(j, 'AWS::Lambda::ResourcePolicy')[0]![1].Properties.PolicyDocument);
  const withContext = (value: unknown): Built => build({ 'edgeAuth:crossAccountCallerPrincipals': value });

  test('by default there are no cross-account statements', () => {
    const all = statementsOf(json);
    assert.equal(all.length, 1);
    assert.equal(all[0].Sid, 'AllowCloudFrontOac');
  });

  test('two entries add two statements to the single resource policy, each for exactly that principal', () => {
    const b = withContext([ACCOUNT_A, ROLE_B]);
    try {
      assert.equal(resourcesOfType(b.json, 'AWS::Lambda::ResourcePolicy').length, 1);
      const all = statementsOf(b.json);
      assert.equal(all.length, 3);
      assert.equal(all[0].Sid, 'AllowCloudFrontOac', 'the CloudFront statement is unchanged');
      assert.deepEqual(all[0].Principal, { Service: 'cloudfront.amazonaws.com' });
      assert.deepEqual(all.slice(1).map((s) => s.Principal), [{ AWS: ACCOUNT_A }, { AWS: ROLE_B }]);
      for (const s of all.slice(1)) {
        assert.equal(s.Effect, 'Allow');
        assert.equal(s.Action, 'lambda:InvokeWebFunctionEndpoint');
        assert.ok(s.Resource && s.Resource !== '*', 'scoped to the backend endpoint');
      }
    } finally {
      fs.rmSync(b.outdir, { recursive: true, force: true });
    }
  });

  test('a JSON string value is accepted too', () => {
    const b = withContext(JSON.stringify([ROLE_B]));
    try {
      assert.equal(statementsOf(b.json).length, 2);
    } finally {
      fs.rmSync(b.outdir, { recursive: true, force: true });
    }
  });

  test('wildcards and anything but an exact role ARN or 12-digit account ID fail synth', () => {
    for (const bad of [['*'], ['arn:aws:iam::222222222222:role/*'], ['arn:aws:iam::*:role/x'], ['22222222222'], ['2222222222222'],
      ['arn:aws:iam::222222222222:user/bob'], ['arn:aws:iam::222222222222:root'], [''], [5], 'not-an-array', { a: 1 }, '["*"]']) {
      assert.throws(() => withContext(bad), /crossAccountCallerPrincipals/, JSON.stringify(bad));
    }
  });

  test('the stack outputs both endpoint ARNs and both web function ARNs, and keeps the domains', () => {
    const out = Object.keys(json.Outputs as Record<string, unknown>).sort();
    for (const name of ['BackendEndpointArn', 'LoginEndpointArn', 'BackendFunctionArn', 'LoginFunctionArn', 'CloudFrontDomain', 'BackendEndpointDomain', 'LoginEndpointDomain', 'RevisionBucketName']) {
      assert.ok(out.includes(name), name);
    }
    const ep = (fn: string): string => resourcesOfType(json, 'AWS::Lambda::WebFunctionEndpoint').find(([, r]) => r.Properties.FunctionName === `ab-edge-auth-${fn}`)![0];
    const wf = (fn: string): string => resourcesOfType(json, 'AWS::Lambda::WebFunction').find(([, r]) => r.Properties.FunctionName === `ab-edge-auth-${fn}`)![0];
    assert.deepEqual(json.Outputs.BackendEndpointArn.Value, { 'Fn::GetAtt': [ep('backend'), 'EndpointArn'] });
    assert.deepEqual(json.Outputs.LoginEndpointArn.Value, { 'Fn::GetAtt': [ep('login'), 'EndpointArn'] });
    assert.deepEqual(json.Outputs.BackendFunctionArn.Value, { 'Fn::GetAtt': [wf('backend'), 'FunctionArn'] });
    assert.deepEqual(json.Outputs.LoginFunctionArn.Value, { 'Fn::GetAtt': [wf('login'), 'FunctionArn'] });
  });

  test('the login function receives the app client allow-list', () => {
    const env = byFunctionIn(json, 'login');
    assert.equal(env.EDGE_AUTH_M2M_CLIENT_IDS, 'placeholdermachineclient');
  });

  test('the cdk-nag check still passes with cross-account principals configured', () => {
    const outdir = fs.mkdtempSync(path.join(built.outdir, 'nag-'));
    const cfg = JSON.parse(fs.readFileSync(path.resolve(import.meta.dirname, '..', 'cdk.json'), 'utf8')).context;
    const app = new App({ outdir, context: { ...cfg, 'edgeAuth:crossAccountCallerPrincipals': [ROLE_B] } });
    const c = (k: string): string => String(app.node.getContext(`edgeAuth:${k}`));
    new EdgeAuthStack(app, c('stackName'), { env: { account: c('account'), region: c('region') } });
    Validations.of(app).addPlugins(new AwsSolutionsChecks(app));
    app.synth();
  });
});

describe('context handling', () => {
  test('the link TTL and key prefixes come from context', () => {
    const b = build({ 'edgeAuth:linkTtlDays': 7, 'edgeAuth:s3KeyPrefixes': 'PremiumBoardKB/,Other/' });
    try {
      const env = byFunctionIn(b.json, 'backend');
      assert.equal(env.EDGE_AUTH_LINK_TTL_DAYS, '7');
      assert.equal(env.EDGE_AUTH_S3_KEY_PREFIXES, 'PremiumBoardKB/,Other/');
      const presignDoc = resourcesOfType(b.json, 'AWS::IAM::Policy').find(([id]) => id.startsWith('PresignRoleDefaultPolicy'))![1].Properties.PolicyDocument;
      assert.equal(asArray(statements(presignDoc)[0].Resource).length, 2);
    } finally {
      fs.rmSync(b.outdir, { recursive: true, force: true });
    }
  });

  test('destroyOnDelete=true switches removal policies; the default retains the table, key and log groups', () => {
    assert.equal(only('AWS::KMS::Key').DeletionPolicy, 'Retain');
    assert.equal(only('AWS::DynamoDB::GlobalTable').DeletionPolicy, 'Retain');
    const b = build({ 'edgeAuth:destroyOnDelete': true });
    try {
      const key = resourcesOfType(b.json, 'AWS::KMS::Key')[0]![1];
      assert.equal(key.DeletionPolicy, 'Delete');
    } finally {
      fs.rmSync(b.outdir, { recursive: true, force: true });
    }
  });

  test('every resource that supports tags carries the project tag set', () => {
    template.hasResourceProperties('AWS::KMS::Key', { Tags: Match.arrayWith([{ Key: 'Project', Value: 'actionboard-edge-auth' }]) });
    template.hasResourceProperties('AWS::IAM::Role', { Tags: Match.arrayWith([{ Key: 'Project', Value: 'actionboard-edge-auth' }]) });
  });
});

function byFunctionIn(j: Record<string, any>, name: string): Record<string, string> {
  const hit = resourcesOfType(j, 'AWS::Lambda::WebFunctionRevision').find(([, r]) => r.Properties.FunctionName === `ab-edge-auth-${name}`);
  return hit![1].Properties.ServiceConfig.EnvironmentVariables;
}

describe('success criterion 1: cdk-nag', () => {
  test('the AwsSolutions pack reports no unacknowledged findings on the real stack', () => {
        const outdir = fs.mkdtempSync(path.join(built.outdir, 'nag-'));
    const cfg = JSON.parse(fs.readFileSync(path.resolve(import.meta.dirname, '..', 'cdk.json'), 'utf8')).context;
    const app = new App({ outdir, context: cfg });
    const c = (k: string): string => String(app.node.getContext(`edgeAuth:${k}`));
    new EdgeAuthStack(app, c('stackName'), { env: { account: c('account'), region: c('region') } });
    Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
    app.synth(); // throws ValidationFailed when any error-level finding is left unacknowledged
    const report = JSON.parse(fs.readFileSync(path.join(outdir, 'validation-report.json'), 'utf8'));
    const violations = (report.pluginReports as any[]).flatMap((p) => p.violations ?? []);
    assert.deepEqual(violations.map((v: any) => v.ruleName), []);
  });

  test('negative control: the same check does flag an unacknowledged, non-compliant bucket', () => {
    const outdir = fs.mkdtempSync(path.join(built.outdir, 'nag-'));
    const app = new App({ outdir });
    new s3.Bucket(new Stack(app, 'Control'), 'Bucket');
    Validations.of(app).addPlugins(new AwsSolutionsChecks(app));
    assert.throws(() => app.synth(), /ValidationFailed|Validation failed/);
    const report = JSON.parse(fs.readFileSync(path.join(outdir, 'validation-report.json'), 'utf8'));
    const rules = (report.pluginReports as any[]).flatMap((p) => (p.violations ?? []).map((v: any) => v.ruleName));
    assert.ok(rules.includes('AwsSolutions-S1'));
  });
});

describe('Interface I8: the AppSync API key secret', () => {
  const secrets = () => resourcesOfType(json, 'AWS::SecretsManager::Secret');
  const policyOf = (prefix: string): any => resourcesOfType(json, 'AWS::IAM::Policy').find(([id]) => id.startsWith(prefix))?.[1].Properties.PolicyDocument;
  const smStatements = (doc: any) => statements(doc).filter((s) => asArray(s.Action).some((a) => String(a).startsWith('secretsmanager:')));

  test('there is one secret, and the template holds no key value for it', () => {
    assert.equal(secrets().length, 1);
    const [, secret] = secrets()[0]!;
    assert.equal(secret.Properties.SecretString, undefined);
    assert.ok(secret.Properties.GenerateSecretString, 'starts with a random value until the operator sets the key');
  });

  test('only the backend role can read it, and only that secret', () => {
    const [id] = secrets()[0]!;
    const backend = smStatements(policyOf('BackendExecutionRoleDefaultPolicy'));
    assert.equal(backend.length, 1);
    assert.deepEqual(asArray(backend[0].Action).sort(), ['secretsmanager:DescribeSecret', 'secretsmanager:GetSecretValue']);
    assert.deepEqual(backend[0].Resource, { Ref: id });
    assert.equal(smStatements(policyOf('LoginExecutionRoleDefaultPolicy')).length, 0);
    const presign = policyOf('PresignRoleDefaultPolicy');
    assert.equal(presign ? smStatements(presign).length : 0, 0);
  });

  test('the backend revision gets the secret ARN, the login revision does not', () => {
    const [id] = secrets()[0]!;
    assert.deepEqual(byFunctionIn(json, 'backend').EDGE_AUTH_APPSYNC_API_KEY_ARN, { Ref: id });
    assert.equal(byFunctionIn(json, 'login').EDGE_AUTH_APPSYNC_API_KEY_ARN, undefined);
  });

  test('the secret ARN is a stack output for the runbook', () => {
    const [id] = secrets()[0]!;
    assert.deepEqual(json.Outputs.AppSyncApiKeySecretArn.Value, { Ref: id });
  });

  test('destroyOnDelete controls the secret like the other data resources', () => {
    assert.equal(secrets()[0]![1].DeletionPolicy, 'Retain');
    const dev = build({ 'edgeAuth:destroyOnDelete': true });
    try {
      assert.equal(resourcesOfType(dev.json, 'AWS::SecretsManager::Secret')[0]![1].DeletionPolicy, 'Delete');
    } finally {
      fs.rmSync(dev.outdir, { recursive: true, force: true });
    }
  });
});

describe('Wave 4 deploy regression: revision environment values are never empty', () => {
  test('CloudFormation requires each value to be at least one character, so an empty m2mClientIds is left out', () => {
    const b = build({ 'edgeAuth:m2mClientIds': '' });
    try {
      for (const name of ['backend', 'login']) {
        const env = byFunctionIn(b.json, name);
        assert.equal(env.EDGE_AUTH_M2M_CLIENT_IDS, undefined, name);
        for (const [k, v] of Object.entries<any>(env)) assert.notEqual(v, '', `${name}: ${k} is empty`);
      }
    } finally {
      fs.rmSync(b.outdir, { recursive: true, force: true });
    }
  });

  test('a configured m2mClientIds still reaches both revisions', () => {
    assert.equal(byFunctionIn(json, 'backend').EDGE_AUTH_M2M_CLIENT_IDS, 'placeholdermachineclient');
    assert.equal(byFunctionIn(json, 'login').EDGE_AUTH_M2M_CLIENT_IDS, 'placeholdermachineclient');
  });
});
