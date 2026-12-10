// Tests for the per-site deploy settings (lib/site.ts). Offline; the site files are temporary.
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { after, describe, test } from 'node:test';
import { App } from 'aws-cdk-lib';
import { applySiteFile, REQUIRED_SITE_KEYS, SITE_KEYS, synthesizerFor } from '../lib/site.js';
import { EdgeAuthStack } from '../lib/edge-auth-stack.js';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'edge-auth-site-'));
after(() => fs.rmSync(dir, { recursive: true, force: true }));
const infraRoot = path.resolve(import.meta.dirname, '..');
const cdkContext = JSON.parse(fs.readFileSync(path.join(infraRoot, 'cdk.json'), 'utf8')).context as Record<string, unknown>;

const FULL = {
  account: '111122223333', region: 'ap-southeast-1', publicBaseUrl: 'https://edge-auth.example.invalid',
  cognitoDomain: 'example.auth.ap-southeast-1.amazoncognito.com', cognitoClientId: 'exampleclientid',
  cognitoUserPoolId: 'ap-southeast-1_EXAMPLE', appsyncUrl: 'https://example.appsync-api.ap-southeast-1.amazonaws.com/graphql',
  podBucketPattern: 'example-pod-*', stsRegions: 'ap-southeast-1',
};

function appWith(site: unknown, extra: Record<string, unknown> = {}): App {
  const file = path.join(dir, `site-${Math.random().toString(36).slice(2)}.json`);
  fs.writeFileSync(file, typeof site === 'string' ? site : JSON.stringify(site));
  return new App({ context: { ...cdkContext, 'edgeAuth:siteFile': file, ...extra } });
}

describe('per-site deploy settings', () => {
  test('without edgeAuth:siteFile nothing changes', () => {
    const app = new App({ context: cdkContext });
    assert.equal(applySiteFile(app), null);
    assert.equal(app.node.getContext('edgeAuth:region'), 'us-east-1');
  });

  test('site values override the cdk.json placeholders, including the principal list', () => {
    const app = appWith({ ...FULL, $comment: 'notes are ignored', destroyOnDelete: true, m2mClientIds: '', crossAccountCallerPrincipals: ['111122223333'] });
    assert.ok(applySiteFile(app));
    assert.equal(app.node.getContext('edgeAuth:region'), 'ap-southeast-1');
    assert.equal(app.node.getContext('edgeAuth:destroyOnDelete'), true);
    assert.equal(app.node.getContext('edgeAuth:m2mClientIds'), '');
    assert.deepEqual(app.node.getContext('edgeAuth:crossAccountCallerPrincipals'), ['111122223333']);
    assert.equal(app.node.getContext('edgeAuth:stackName'), 'ActionBoardEdgeAuth', 'keys the file leaves out keep their cdk.json value');
  });

  test('a misspelt key is refused rather than silently falling back to a placeholder', () => {
    assert.throws(() => applySiteFile(appWith({ regoin: 'us-east-1' })), /unknown key "regoin"/);
  });

  test('review M1: a file that leaves out a key with a cdk.json placeholder is refused, naming it', () => {
    const { appsyncUrl: _drop, ...partial } = FULL;
    assert.throws(() => applySiteFile(appWith(partial)), /missing appsyncUrl/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, cognitoUserPoolId: '' })), /missing cognitoUserPoolId/);
    for (const k of REQUIRED_SITE_KEYS) {
      const { [k]: _gone, ...rest } = FULL as Record<string, unknown>;
      assert.throws(() => applySiteFile(appWith(rest)), new RegExp(`missing ${k}`), k);
    }
  });

  test('review M1: a value that is still a cdk.json placeholder is refused (publicBaseUrl may keep one for step 1)', () => {
    for (const [k, v] of [['account', '000000000000'], ['appsyncUrl', 'https://appsync.example.invalid/graphql'], ['cognitoUserPoolId', 'us-east-1_PLACEHOLDER'], ['cognitoClientId', 'placeholderclientid']]) {
      assert.throws(() => applySiteFile(appWith({ ...FULL, [k as string]: v })), /still a placeholder/, String(k));
    }
    assert.ok(applySiteFile(appWith(FULL)), 'the placeholder publicBaseUrl is accepted');
  });

  test('review L2: per-key types', () => {
    assert.throws(() => applySiteFile(appWith({ ...FULL, account: 111122223333 })), /12-digit string/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, account: '1234' })), /12-digit string/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, region: true })), /Region name/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, destroyOnDelete: 'false' })), /true or false/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, logRetentionDays: 'thirty' })), /positive whole number/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, linkTtlDays: 0 })), /positive whole number/);
    assert.throws(() => applySiteFile(appWith({ ...FULL, m2mClientIds: 5 })), /expected a string/);
  });

  test('objects, nulls and non-string lists are refused', () => {
    assert.throws(() => applySiteFile(appWith({ region: { a: 1 } })), /unsupported value type/);
    assert.throws(() => applySiteFile(appWith({ region: null })), /unsupported value type/);
    assert.throws(() => applySiteFile(appWith({ stsRegions: ['us-east-1'] })), /unsupported value type/);
    assert.throws(() => applySiteFile(appWith({ crossAccountCallerPrincipals: [1] })), /unsupported value type/);
  });

  test('a file that is missing, not JSON or not an object is refused', () => {
    assert.throws(() => applySiteFile(new App({ context: { 'edgeAuth:siteFile': path.join(dir, 'missing.json') } })), /cannot be read as JSON/);
    assert.throws(() => applySiteFile(appWith('{not json')), /cannot be read as JSON/);
    assert.throws(() => applySiteFile(appWith([1, 2])), /must hold a JSON object/);
  });

  test('every key the stack reads from context can be set by a site file', () => {
    const stackSource = fs.readFileSync(path.join(infraRoot, 'lib', 'edge-auth-stack.ts'), 'utf8');
    const read = new Set([...stackSource.matchAll(/ctx\('([A-Za-z0-9]+)'\)|edgeAuth:([A-Za-z0-9]+)/g)].map((m) => m[1] ?? m[2]));
    for (const key of Object.keys(cdkContext).map((k) => k.replace(/^edgeAuth:/, ''))) read.add(key);
    for (const key of read) assert.ok((SITE_KEYS as readonly string[]).includes(key!), `site files cannot set ${key}`);
  });

  test('the committed example uses only documentation placeholders and known keys', () => {
    const example = JSON.parse(fs.readFileSync(path.join(infraRoot, 'deploy', 'site.example.json'), 'utf8'));
    assert.equal(example.account, '111122223333');
    for (const key of Object.keys(example)) assert.ok(key.startsWith('$') || (SITE_KEYS as readonly string[]).includes(key), key);
    assert.ok(applySiteFile(appWith(example)));
  });

  test('Wave 4 deploy regression: fileAssetsBucketName points asset publishing at a custom bootstrap bucket', () => {
    assert.equal(synthesizerFor(new App({ context: cdkContext })), undefined, 'the default bootstrap bucket otherwise');
    const app = appWith({ ...FULL, fileAssetsBucketName: 'cdk-hnb659fds-assets-v2-${AWS::AccountId}-${AWS::Region}' }, { 'edgeAuth:account': '111122223333' });
    applySiteFile(app);
    const c = (k: string) => String(app.node.getContext(`edgeAuth:${k}`));
    new EdgeAuthStack(app, 'SiteSynth', { env: { account: c('account'), region: c('region') }, synthesizer: synthesizerFor(app) });
    const asm = app.synth();
    const assets = fs.readFileSync(path.join(asm.directory, 'SiteSynth.assets.json'), 'utf8');
    assert.ok(assets.includes('cdk-hnb659fds-assets-v2-111122223333-ap-southeast-1'));
    assert.ok(!/cdk-hnb659fds-assets-111122223333/.test(assets), 'the default bucket name is not used');
    assert.throws(() => applySiteFile(appWith({ ...FULL, fileAssetsBucketName: 7 })), /expected a string/);
  });
});
