// Tests for the per-site deploy settings (lib/site.ts). Offline; the site files are temporary.
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { after, describe, test } from 'node:test';
import { App } from 'aws-cdk-lib';
import { applySiteFile, SITE_KEYS } from '../lib/site.js';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'edge-auth-site-'));
after(() => fs.rmSync(dir, { recursive: true, force: true }));
const infraRoot = path.resolve(import.meta.dirname, '..');
const cdkContext = JSON.parse(fs.readFileSync(path.join(infraRoot, 'cdk.json'), 'utf8')).context as Record<string, unknown>;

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
    const app = appWith({ $comment: 'notes are ignored', region: 'ap-southeast-1', destroyOnDelete: true, m2mClientIds: '', crossAccountCallerPrincipals: ['111122223333'] });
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
});
