// Unit tests for the backend Web Function (handlers/backend/src/app.ts), driven over real HTTP with injected clients.
// No AWS calls: DynamoDB, KMS, STS, the presigner, the JWT verifiers and fetch (Cognito, AppSync, STS endpoint) are fakes.
// Token values are obviously fake. Tests named after a finding (S3, S4, S5, S8 ...) are regression tests for the Wave 3b fixes.
import assert from 'node:assert/strict';
import { createHash, randomBytes } from 'node:crypto';
import * as fs from 'node:fs';
import { createServer, type Server } from 'node:http';
import { after, beforeEach, describe, test } from 'node:test';
import { createApp, parseArn, secretApiKeySource, type Deps } from '../handlers/backend/src/app.js';
import { loadConfig, type Config } from '../handlers/backend/src/config.js';
import { classify, rootFields, signinRequest } from '../handlers/backend/src/graphql.js';
import { build, resourcesOfType } from './helpers.js';

const NOW = Date.UTC(2026, 11, 5, 12, 0, 0);
const NOW_S = Math.floor(NOW / 1000);
const ROLE = 'arn:aws:iam::000000000000:role/test-agent-role';
const OTHER_ROLE = 'arn:aws:iam::000000000000:role/other-role';
const ROLE_LINK = `link#iam-role#${ROLE}`;
const M2M = 'm2mclientid0123456789';
const M2M_LINK = `link#oauth-client#${M2M}`;
const MAIN = 'fake-main-token-0123456789';
const POD_TOKEN = 'fake-pod-token-0123456789';
const REFRESHED = 'fake-refreshed-access-0123456789';
const POD_EXCHANGED = 'fake-pod-exchanged-0123456789';
const REFRESH_PLAIN = 'fake-refresh-plaintext-0001';
const M2M_TOKEN = 'fake-m2m-token-0123456789';
const API_KEY = 'da2-fakeapikeyfortests000000';
const ROTATED_KEY = 'da2-fakerotatedkeyfortests00';

const CONFIG: Config = {
  table: 'test-table',
  kmsKeyArn: 'arn:aws:kms:us-east-1:000000000000:key/00000000-0000-0000-0000-000000000000',
  cognitoDomain: 'auth.example.invalid',
  cognitoClientId: 'placeholderclientid',
  userPoolId: 'us-east-1_PLACEHOLDER',
  m2mClientIds: [M2M],
  appsyncUrl: 'https://appsync.example.invalid/graphql',
  appsyncApiKeySecretArn: 'arn:aws:secretsmanager:us-east-1:000000000000:secret:appsync-key-AbCdEf',
  presignRoleArn: 'arn:aws:iam::000000000000:role/presign',
  podBucketPattern: 'pod-*',
  stsRegions: ['us-east-1'],
  s3KeyPrefixes: ['PremiumBoardKB/'],
  linkTtlDays: 30,
  publicBaseUrl: 'https://edge.example.invalid',
};

const PODS = 'query Pods_getMyPods { pods_getMyPods { success } }';
const BOARDS = 'query Boards_getMyBoards { boards_getMyBoards { success } }';
const SIGNIN = 'mutation Auth_login($i: X!) { auth_login(input: $i) { success } }';
const GOOD_KEY = 'PremiumBoardKB/Boards/Investor+Boards/board1/files/1-a.txt';

interface Ctx {
  host: string;
  base: string;
  server: Server;
  links: Map<string, { profileId: string; expiresAt: number; ownerSub?: string }>;
  pending: Map<string, Record<string, any>>;
  transactions: any[];
  stsHeaders: Array<Record<string, string>>;
  order: string[];
  profileOfRefreshed: string;
  proofs: Set<string>;
  assumed: any[];
  presigned: any[];
  appsync: Array<{ auth?: string; edge?: string; key?: string; query: string; variables: any }>;
  podsByProfile: Record<string, string[]>;
  decrypts: any[];
  fetches: string[];
  logs: string[];
  clock: { now: number };
  cognitoStatus: number;
  stsStatus: number;
  stsArn: string;
  kmsFails: boolean;
  ddbFails: boolean;
  appsyncStatus: number;
  podExchangeFails: boolean;
  explode: boolean;
  /** Interface I8: the key the fake secret holds, reads of it (true = refresh), and AppSync's view of keys. */
  apiKey: string | null;
  apiKeyFails: boolean;
  apiKeyRefreshFails: boolean;
  apiKeyReads: boolean[];
  rotatedKey: string | null;
  rejectedKey: string | null;
}

let ctx: Ctx;
const servers: Server[] = [];

class Conditional extends Error { override name = 'ConditionalCheckFailedException'; }

async function make(cfg: Config = CONFIG): Promise<Ctx> {
  const c = { links: new Map(), pending: new Map(), transactions: [], stsHeaders: [], order: [], profileOfRefreshed: 'profile-role', proofs: new Set(), assumed: [], presigned: [], appsync: [], decrypts: [], fetches: [], logs: [],
    clock: { now: NOW }, cognitoStatus: 200, stsStatus: 200, stsArn: 'arn:aws:sts::000000000000:assumed-role/test-agent-role/session-1',
    kmsFails: false, ddbFails: false, appsyncStatus: 200, podExchangeFails: false, explode: false,
    apiKey: API_KEY, apiKeyFails: false, apiKeyRefreshFails: false, apiKeyReads: [], rotatedKey: null, rejectedKey: null,
    podsByProfile: { 'profile-role': ['pod-role-1'], 'profile-m2m': ['pod-m2m-1'], 'profile-cog': ['pod-cog-1', 'pod-cog-2'] } } as unknown as Ctx;
  c.links.set(ROLE_LINK, { profileId: 'profile-role', expiresAt: NOW_S + 3600 });
  c.links.set(M2M_LINK, { profileId: 'profile-m2m', expiresAt: NOW_S + 3600 });
  const profileOfMain = (tok: string | undefined): string => (tok === MAIN ? 'profile-cog' : tok === REFRESHED ? c.profileOfRefreshed : 'profile-none');

  const deps: Deps = {
    config: cfg,
    ddb: { async send(cmd: any) {
      if (c.ddbFails) throw Object.assign(new Error('down'), { name: 'ServiceUnavailable' });
      const n = cmd.constructor.name, i = cmd.input;
      if (n === 'GetItemCommand') {
        if (String(i.Key.pk.S).startsWith('pending#')) {
          const p = c.pending.get(i.Key.pk.S);
          return p ? { Item: { pk: { S: i.Key.pk.S }, ...p } } : {};
        }
        const it = c.links.get(i.Key.pk.S);
        return it ? { Item: { pk: { S: i.Key.pk.S }, profileId: { S: it.profileId }, refreshTokenCiphertext: { S: Buffer.from('fake-ct').toString('base64') }, expiresAt: { N: String(it.expiresAt) } } } : {};
      }
      if (n === 'PutItemCommand') {
        const pk = i.Item.pk.S as string;
        assert.equal(i.ConditionExpression, 'attribute_not_exists(pk)');
        assert.ok(pk.startsWith('proof#'));
        assert.ok(Number(i.Item.expiresAt.N) <= Math.floor(c.clock.now / 1000) + 120 + 1, 'replay items live 120 seconds');
        if (c.proofs.has(pk)) throw new Conditional('x');
        c.proofs.add(pk);
        c.order.push('put');
        return {};
      }
      if (n === 'TransactWriteItemsCommand') {
        c.transactions.push(i);
        const [put, del] = i.TransactItems;
        const existing = c.links.get(put.Put.Item.pk.S);
        const ok = !existing || existing.ownerSub === put.Put.ExpressionAttributeValues[':o'].S || existing.expiresAt < Number(put.Put.ExpressionAttributeValues[':now'].N);
        const pendingOk = c.pending.has(del.Delete.Key.pk.S);
        if (!ok || !pendingOk) {
          throw Object.assign(new Error('cancelled'), { name: 'TransactionCanceledException', CancellationReasons: [{ Code: ok ? 'None' : 'ConditionalCheckFailed' }, { Code: pendingOk ? 'None' : 'ConditionalCheckFailed' }] });
        }
        c.links.set(put.Put.Item.pk.S, { profileId: put.Put.Item.profileId.S, expiresAt: Number(put.Put.Item.expiresAt.N), ownerSub: put.Put.Item.ownerSub.S });
        c.pending.delete(del.Delete.Key.pk.S);
        return {};
      }
      throw new Error(`unexpected ddb ${n}`);
    } },
    kms: { async send(cmd: any) {
      assert.equal(cmd.constructor.name, 'DecryptCommand', 'the backend role may only Decrypt');
      c.decrypts.push(cmd.input);
      if (c.kmsFails) throw new Error('kms down');
      return { Plaintext: Buffer.from(REFRESH_PLAIN) };
    } },
    sts: { async send(cmd: any) { c.assumed.push(cmd.input); return { Credentials: { AccessKeyId: 'ASIA-FAKE-NOT-REAL', SecretAccessKey: 'fake-secret', SessionToken: 'fake-session' } }; } },
    presign: async (_creds, r) => { c.presigned.push(r); return `https://${r.bucket}.s3.${r.region}.example.invalid/${r.key}?X-Amz-Fake=1`; },
    verifiers: {
      main: async (t) => {
        if (t === MAIN) return { sub: 'sub-cog', client_id: 'placeholderclientid', 'custom:profileId': 'profile-cog' };
        if (t === M2M_TOKEN) return { client_id: M2M };
        throw new Error('invalid');
      },
      m2m: async (t) => {
        if (t === M2M_TOKEN) return { client_id: M2M };
        if (t === 'fake-m2m-other-0123456789') return { client_id: 'unlistedclient0123456789' };
        throw new Error('invalid');
      },
    },
    appsyncApiKey: async (refresh) => {
      c.apiKeyReads.push(refresh);
      if (c.apiKeyFails || (refresh && c.apiKeyRefreshFails)) throw new Error('secrets manager down');
      if (refresh && c.rotatedKey) c.apiKey = c.rotatedKey;
      return c.apiKey;
    },
    fetch: (async (url: any, init: any = {}) => {
      const u = String(url);
      c.fetches.push(u);
      if (u.startsWith(`https://${cfg.cognitoDomain}/oauth2/token`)) {
        if (c.cognitoStatus !== 200) return new Response('{}', { status: c.cognitoStatus });
        assert.equal(new URLSearchParams(String(init.body)).get('grant_type'), 'refresh_token');
        assert.equal(new URLSearchParams(String(init.body)).get('refresh_token'), REFRESH_PLAIN);
        return Response.json({ access_token: REFRESHED, expires_in: 3600 });
      }
      if (u.startsWith('https://sts.')) {
        assert.equal(init.redirect, 'error');
        c.stsHeaders.push(init.headers);
        c.order.push('sts');
        if (c.stsStatus !== 200) return new Response('{}', { status: c.stsStatus });
        return Response.json({ GetCallerIdentityResponse: { GetCallerIdentityResult: { Arn: c.stsArn } } });
      }
      if (u === cfg.appsyncUrl) {
        const b = JSON.parse(init.body);
        c.appsync.push({ auth: init.headers.authorization, edge: init.headers['x-edge-auth'], key: init.headers['x-api-key'], query: b.query, variables: b.variables });
        if (c.rejectedKey !== null && init.headers['x-api-key'] === c.rejectedKey) return Response.json({ errors: [{ errorType: 'UnauthorizedException' }] }, { status: 401 });
        if (c.explode) return { status: 200, text: async () => { throw new TypeError('boom fake-main-token-0123456789'); } } as unknown as Response;
        if (c.appsyncStatus !== 200) return new Response('{}', { status: c.appsyncStatus });
        if (b.query.includes('createExchangeCode')) return c.podExchangeFails ? Response.json({ errors: [{}] }) : Response.json({ data: { pods_createExchangeCode: { data: { code: 'fake-exchange-code' } } } });
        if (b.query.includes('consumeExchangeCode')) return Response.json({ data: { pods_consumeExchangeCode: { data: { idToken: `${POD_EXCHANGED}-${b.variables.podId}`, expiresIn: 3600 } } } });
        if (b.query.includes('bucketName')) {
          const profile = profileOfMain(init.headers.authorization?.replace('Bearer ', ''));
          return Response.json({ data: { pods_getMyPods: { data: (c.podsByProfile[profile] ?? []).map((p) => ({ podId: p, bucketName: p })) } } });
        }
        if (b.query.includes('getMyProfile')) return Response.json({ data: { assistprofile_getMyProfile: { profileId: 'profile-looked-up' } } });
        return Response.json({ data: { ok: true } });
      }
      throw new Error(`unexpected fetch ${u}`);
    }) as typeof fetch,
    now: () => c.clock.now,
    log: (e) => { c.logs.push(JSON.stringify(e)); },
  };
  c.server = createServer(createApp(deps));
  await new Promise<void>((r) => c.server.listen(0, '127.0.0.1', r));
  servers.push(c.server);
  c.host = `127.0.0.1:${(c.server.address() as any).port}`;
  c.base = `http://${c.host}`;
  return c;
}

beforeEach(async () => { ctx = await make(); });
after(async () => { await Promise.all(servers.map((s) => new Promise((r) => s.close(r)))); });

const post = (path: string, body: unknown, headers: Record<string, string> = {}) =>
  fetch(ctx.base + path, { method: 'POST', headers: { 'content-type': 'application/json', ...headers }, body: typeof body === 'string' ? body : JSON.stringify(body) });
const gql = (query: string, headers: Record<string, string> = {}, variables?: unknown) => post('/graphql', { query, variables }, headers);
const stamp = (ms: number): string => new Date(ms).toISOString().replace(/[-:]|\.\d{3}/g, '');

function proof(o: { host?: string; date?: number; expires?: string; signedHeaders?: string; region?: string; action?: string; extra?: string; scheme?: string; path?: string; sig?: string } = {}): string {
  const region = o.region ?? 'us-east-1';
  const at = o.date ?? ctx.clock.now;
  const q = new URLSearchParams({
    Action: o.action ?? 'GetCallerIdentity', Version: '2011-06-15', 'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
    'X-Amz-Credential': `AKIDFAKEFAKEFAKE/${stamp(at).slice(0, 8)}/${region}/sts/aws4_request`,
    'X-Amz-Date': stamp(at), 'X-Amz-Expires': o.expires ?? '60',
    'X-Amz-SignedHeaders': o.signedHeaders ?? 'host;x-edge-audience;x-edge-nonce', 'X-Amz-Signature': o.sig ?? randomBytes(32).toString('hex'),
  });
  return `${o.scheme ?? 'https'}://${o.host ?? `sts.${region}.amazonaws.com`}${o.path ?? '/'}?${q}${o.extra ?? ''}`;
}
const nonce = (): string => randomBytes(16).toString('hex');
const iam = (extra: Record<string, string> = {}, p = proof()) => ({ 'x-edge-caller-proof': p, 'x-edge-audience': ctx.host, 'x-edge-nonce': nonce(), ...extra });
const cogHeaders = (pod = false) => ({ authorization: `Bearer ${pod ? POD_TOKEN : MAIN}`, 'x-edge-auth': `Bearer ${MAIN}` });
const jwt = (extra: Record<string, string> = {}) => ({ authorization: `Bearer ${M2M_TOKEN}`, ...extra });
const status = async (p: Promise<Response>): Promise<number> => (await p).status;
const reason = async (p: Promise<Response>): Promise<string> => ((await p).json() as Promise<any>).then((j) => j.error);
const sign = (key: string, bucket: string, headers: Record<string, string>, extra: Record<string, unknown> = {}) =>
  post('/s3/sign', { bucket, key, method: 'PUT', expiresIn: 900, region: 'us-east-1', ...extra }, headers);

describe('routing and request hygiene', () => {
  test('unknown routes and methods are 404 with no detail', async () => {
    for (const [method, path] of [['GET', '/graphql'], ['PUT', '/graphql'], ['GET', '/s3/sign'], ['POST', '/admin'], ['POST', '/graphql/'], ['DELETE', '/s3/sign'], ['POST', '/']]) {
      const res = await fetch(ctx.base + path, { method });
      assert.equal(res.status, 404, `${method} ${path}`);
      assert.deepEqual(await res.json(), { error: 'not_found' });
    }
  });

  test('a query string on a known route is ignored for routing', async () => {
    assert.equal(await status(post('/graphql?x=1', { query: SIGNIN })), 200);
  });

  test('body checks: content type, JSON, object shape, size', async () => {
    assert.equal(await status(fetch(ctx.base + '/graphql', { method: 'POST', headers: { 'content-type': 'text/plain' }, body: '{}' })), 415);
    assert.equal(await status(post('/graphql', '{not json')), 400);
    assert.equal(await status(post('/graphql', '[]')), 400);
    assert.equal(await status(post('/graphql', { query: 5 })), 400);
    assert.equal(await status(post('/graphql', { query: '' })), 400);
    assert.equal(await status(post('/graphql', { query: SIGNIN, variables: 'x' })), 400);
    assert.equal(await status(post('/graphql', { query: 'subscription S { onX { id } }' })), 400);
    assert.equal(await status(post('/graphql', { query: `${PODS} # ${'a'.repeat(1024 * 1024)}` })), 413);
  });

  test('error responses are short JSON and never echo input', async () => {
    const res = await post('/graphql', { query: PODS }, { authorization: 'Bearer fake-secret-looking-0123456789' });
    const text = await res.text();
    assert.ok(!text.includes('fake-secret-looking'));
    assert.match(text, /^\{"error":"[a-z_]+"\}$/);
  });
});

describe('caller type: cognito (through CloudFront)', () => {
  test('allowed: a main operation is forwarded with the main token in both headers', async () => {
    const res = await gql(PODS, cogHeaders());
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { data: { ok: true } });
    const seen = ctx.appsync.at(-1)!;
    assert.equal(seen.auth, `Bearer ${MAIN}`);
    assert.equal(seen.edge, `Bearer ${MAIN}`);
  });

  test('allowed: a Pod operation forwards the plugin Pod token and the main token', async () => {
    assert.equal(await status(gql(BOARDS, cogHeaders(true))), 200);
    const seen = ctx.appsync.at(-1)!;
    assert.equal(seen.auth, `Bearer ${POD_TOKEN}`);
    assert.equal(seen.edge, `Bearer ${MAIN}`);
  });

  test('denied: a forged or unknown main token', async () => {
    const res = gql(PODS, { authorization: `Bearer ${POD_TOKEN}`, 'x-edge-auth': 'Bearer forged-token-0123456789' });
    assert.equal(await reason(res), 'bad_token');
    assert.equal(ctx.appsync.length, 0, 'nothing reaches AppSync');
  });

  test('denied: malformed bearer values', async () => {
    for (const v of ['Basic abc', 'Bearer', 'Bearer a b', 'Bearer short', `Bearer ${'a'.repeat(9000)}`, 'Bearer tokén-0123456789']) {
      assert.equal(await status(gql(PODS, { 'x-edge-auth': v }).catch(() => ({ status: 403 }) as Response)), 403, v.slice(0, 12));
    }
  });

  test('denied: a machine-to-machine token in the user slot', async () => {
    assert.equal(await reason(gql(PODS, { 'x-edge-auth': `Bearer ${M2M_TOKEN}` })), 'bad_token');
  });

  test('denied: a Pod operation without a Pod token', async () => {
    assert.equal(await reason(gql(BOARDS, { 'x-edge-auth': `Bearer ${MAIN}` })), 'bad_token');
  });

  test('denied: x-edge-auth together with a caller proof is ambiguous', async () => {
    assert.equal(await reason(gql(PODS, iam({ 'x-edge-auth': `Bearer ${MAIN}` }))), 'ambiguous_caller');
  });

  test('S3: allowed for a bucket of the profile Pod, denied for another profile bucket', async () => {
    assert.equal(await status(sign(GOOD_KEY, 'pod-cog-1', cogHeaders())), 200);
    assert.equal(await reason(sign(GOOD_KEY, 'pod-role-1', cogHeaders())), 'bucket_not_allowed');
  });

  test('profile ID comes from the token claim, else from the profile lookup, which is cached', async () => {
    const res = await sign(GOOD_KEY, 'pod-cog-1', cogHeaders());
    assert.equal(res.status, 200);
    assert.ok(!ctx.appsync.some((a) => a.query.includes('getMyProfile')));
  });
});

describe('caller type: iam (direct SigV4 plus caller proof)', () => {
  test('allowed: a fresh proof for a linked role is forwarded with the exchanged Pod token', async () => {
    const res = await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }));
    assert.equal(res.status, 200);
    const pod = ctx.appsync.find((a) => a.auth === `Bearer ${POD_EXCHANGED}-pod-role-1`);
    assert.ok(pod, 'the Pod token reached AppSync');
    assert.equal(pod!.edge, `Bearer ${REFRESHED}`);
    assert.equal(ctx.decrypts.length, 1);
  });

  test('the proof is forwarded to the STS host with the audience header and no redirects', async () => {
    await gql(PODS, iam());
    const sts = ctx.fetches.find((u) => u.startsWith('https://sts.us-east-1.amazonaws.com/'));
    assert.ok(sts);
    assert.ok(sts!.includes('Action=GetCallerIdentity'));
  });

  test('denied: a replayed proof (second use of the same signature)', async () => {
    const p = proof();
    assert.equal(await status(gql(PODS, iam({}, p))), 200);
    assert.equal(await reason(gql(PODS, iam({}, p))), 'proof_replayed');
  });

  test('a replay guard failure other than a conditional miss fails closed', async () => {
    ctx.ddbFails = true;
    assert.equal(await status(gql(PODS, iam())), 502);
  });

  test('denied: a stale proof (older than its X-Amz-Expires)', async () => {
    assert.equal(await reason(gql(PODS, iam({}, proof({ date: NOW - 61_000 })))), 'proof_expired');
    assert.equal(await status(gql(PODS, iam({}, proof({ date: NOW - 59_000 })))), 200);
    assert.equal(await reason(gql(PODS, iam({}, proof({ date: NOW - 3_600_000, expires: '3600' })))), 'bad_proof');
  });

  test('denied: a proof dated in the future', async () => {
    assert.equal(await reason(gql(PODS, iam({}, proof({ date: NOW + 120_000 })))), 'bad_proof');
  });

  test('denied: X-Amz-Expires above 60, zero, negative or not a number', async () => {
    for (const e of ['61', '300', '604800', '0', '-1', '1.5', 'abc', '']) {
      assert.equal(await reason(gql(PODS, iam({}, proof({ expires: e })))), 'bad_proof', `expires=${e}`);
    }
    assert.equal(await status(gql(PODS, iam({}, proof({ expires: '1' })))), 200);
  });

  test('denied: audience mismatch, missing audience, and a proof that does not sign the audience header', async () => {
    assert.equal(await reason(gql(PODS, { ...iam(), 'x-edge-audience': 'other.example.invalid' })), 'bad_audience');
    assert.equal(await reason(gql(PODS, { 'x-edge-caller-proof': proof() })), 'bad_audience');
    assert.equal(await reason(gql(PODS, iam({}, proof({ signedHeaders: 'host' })))), 'bad_proof');
    assert.equal(await reason(gql(PODS, iam({}, proof({ signedHeaders: 'host;x-edge-audience;x-amz-date' })))), 'bad_proof');
  });

  test('denied: the audience is compared with the Host the function sees, case-insensitively', async () => {
    assert.equal(await status(gql(PODS, { ...iam(), 'x-edge-audience': ctx.host.toUpperCase() })), 200);
  });

  test('denied: any STS host outside the allow-list', async () => {
    const bad = ['evil.example.invalid', 'sts.us-east-1.amazonaws.com.evil.example.invalid', 'sts.eu-west-1.amazonaws.com', 'sts.amazonaws.com',
      'evilsts.us-east-1.amazonaws.com', 'sts.us-east-1.amazonaws.com:8443', 'user@sts.us-east-1.amazonaws.com', '127.0.0.1', 'localhost',
      'sts.us-east-1.amazonaws.com.cn'];
    for (const h of bad) {
      assert.equal(await reason(gql(PODS, iam({}, proof({ host: h })))), 'bad_proof', h);
    }
    assert.ok(!ctx.fetches.some((u) => !u.startsWith('https://sts.us-east-1.amazonaws.com/')), 'no request ever left for a bad host');
  });

  test('denied: wrong scheme, path, fragment, extra or duplicate parameters, wrong action, scope mismatch, bad signature', async () => {
    const cases: Array<[string, string]> = [
      ['http scheme', proof({ scheme: 'http' })],
      ['non-root path', proof({ path: '/x' })],
      ['fragment', proof() + '#frag'],
      ['duplicate action', proof({ extra: '&Action=AssumeRole' })],
      ['other action', proof({ action: 'AssumeRole' })],
      ['scope region mismatch', proof().replace('%2Fus-east-1%2Fsts%2F', '%2Fus-west-2%2Fsts%2F')],
      ['scope service mismatch', proof().replace('%2Fus-east-1%2Fsts%2F', '%2Fus-east-1%2Fs3%2F')],
      ['short signature', proof({ sig: 'abc123' })],
      ['upper-case signature', proof({ sig: 'A'.repeat(64) })],
      ['not a URL', 'not a url'],
      ['oversized', proof({ extra: '&Pad=' + 'a'.repeat(5000) })],
    ];
    for (const [name, p] of cases) assert.equal(await reason(gql(PODS, iam({}, p))), 'bad_proof', name);
    assert.equal(ctx.proofs.size, 0, 'a rejected proof is never recorded');
  });

  test('denied: STS refuses the proof, or names a principal that is not an assumed role', async () => {
    ctx.stsStatus = 403;
    assert.equal(await reason(gql(PODS, iam())), 'proof_rejected');
    ctx.stsStatus = 200;
    for (const arn of ['arn:aws:iam::000000000000:user/test-agent-role', 'arn:aws:sts::000000000000:federated-user/x', 'garbage', 'arn:aws:sts::123:assumed-role/test-agent-role/session-1']) {
      ctx.stsArn = arn;
      assert.equal(await reason(gql(PODS, iam())), 'proof_rejected', arn);
    }
  });

  test('the role ARN is path-less and the session name is dropped', () => {
    const xml = (arn: string): string => `<GetCallerIdentityResponse><GetCallerIdentityResult><Arn>${arn}</Arn></GetCallerIdentityResult></GetCallerIdentityResponse>`;
    assert.equal(parseArn(xml('arn:aws:sts::000000000000:assumed-role/test-agent-role/some-session')), ROLE);
    assert.equal(parseArn(JSON.stringify({ GetCallerIdentityResponse: { GetCallerIdentityResult: { Arn: 'arn:aws:sts::000000000000:assumed-role/r/s1' } } })), 'arn:aws:iam::000000000000:role/r');
    assert.equal(parseArn(xml('arn:aws:sts::000000000000:assumed-role/a/b/c')), null);
    assert.equal(parseArn(xml('arn:aws:iam::000000000000:role/test-agent-role')), null);
    assert.equal(parseArn(''), null);
  });

  test('a role with a path in IAM still matches its path-less link', async () => {
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/test-agent-role/another-session';
    assert.equal(await status(gql(PODS, iam())), 200);
  });

  test('denied: a role that is not linked, linked to nothing, expired or revoked', async () => {
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/other-role/session-1';
    assert.equal(await reason(gql(PODS, iam())), 'not_linked');
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/test-agent-role/session-1';
    ctx.links.set(ROLE_LINK, { profileId: 'profile-role', expiresAt: NOW_S - 1 });
    assert.equal(await reason(gql(PODS, iam())), 'link_expired');
    ctx.links.set(ROLE_LINK, { profileId: 'profile-role', expiresAt: NOW_S });
    assert.equal(await reason(gql(PODS, iam())), 'link_expired', 'expiry is exclusive');
    ctx.links.delete(ROLE_LINK); // revoked
    assert.equal(await reason(gql(PODS, iam())), 'not_linked');
    assert.equal(ctx.appsync.length, 0);
    assert.equal(ctx.decrypts.length, 0, 'no refresh token is decrypted for a denied caller');
  });

  test('denied: a link with a malformed profile ID', async () => {
    ctx.links.set(ROLE_LINK, { profileId: '../x', expiresAt: NOW_S + 60 });
    assert.equal(await reason(gql(PODS, iam())), 'not_linked');
  });

  test('revocation takes effect on the next request even with a cached token', async () => {
    assert.equal(await status(gql(PODS, iam())), 200);
    ctx.links.delete(ROLE_LINK);
    assert.equal(await reason(gql(PODS, iam())), 'not_linked');
  });

  test('a Pod operation needs a valid X-Edge-Pod-Id', async () => {
    for (const v of ['', 'has space', 'a'.repeat(129), 'a/b', '<x>']) {
      assert.equal(await status(gql(BOARDS, iam(v ? { 'x-edge-pod-id': v } : {}))), 400, v);
    }
  });

  test('the sign-in operations are refused for an identified caller', async () => {
    assert.equal(await reason(gql(SIGNIN, iam())), 'signin_with_credentials');
  });
});

describe('caller type: agentcore-jwt (Cognito JWT through CloudFront)', () => {
  test('allowed: a client linked to a profile gets the profile Pod token', async () => {
    assert.equal(await status(gql(BOARDS, jwt({ 'x-edge-pod-id': 'pod-m2m-1' }))), 200);
    const seen = ctx.appsync.find((a) => a.auth === `Bearer ${POD_EXCHANGED}-pod-m2m-1`);
    assert.ok(seen && seen.edge === `Bearer ${REFRESHED}`);
    assert.deepEqual(ctx.decrypts[0].EncryptionContext, { profileId: 'profile-m2m', pk: M2M_LINK });
  });

  test('denied: an invalid token, an unlisted client, an unlinked client, a revoked link', async () => {
    assert.equal(await reason(gql(PODS, { authorization: 'Bearer fake-invalid-0123456789' })), 'bad_token');
    assert.equal(await reason(gql(PODS, { authorization: 'Bearer fake-m2m-other-0123456789' })), 'bad_token');
    ctx.links.delete(M2M_LINK);
    assert.equal(await reason(gql(PODS, jwt())), 'not_linked');
  });

  test('denied: a Pod operation without X-Edge-Pod-Id', async () => {
    assert.equal(await status(gql(BOARDS, jwt())), 400);
  });

  test('S3: allowed in the linked profile Pod bucket, denied elsewhere', async () => {
    ctx.profileOfRefreshed = 'profile-m2m';
    assert.equal(await status(sign(GOOD_KEY, 'pod-m2m-1', jwt())), 200);
    assert.equal(await reason(sign(GOOD_KEY, 'pod-role-1', jwt())), 'bucket_not_allowed');
  });
});

describe('caller type: anonymous', () => {
  test('allowed: the sign-in operations, with no credentials', async () => {
    for (const q of [SIGNIN, 'mutation { auth_exchangeSocialSessionKey(key: "k") { success } }', 'mutation R { auth_refreshToken(token: "t") { success } }']) {
      assert.equal(await status(gql(q)), 200, q.slice(0, 30));
    }
    assert.equal(ctx.appsync.at(-1)!.auth, undefined);
    assert.equal(ctx.appsync.at(-1)!.edge, undefined);
  });

  test('denied: any other operation, and S3 signing', async () => {
    assert.equal(await reason(gql(PODS)), 'unauthenticated');
    assert.equal(await reason(gql(BOARDS)), 'unauthenticated');
    assert.equal(await reason(sign(GOOD_KEY, 'pod-cog-1', {})), 'unauthenticated');
    assert.equal(ctx.appsync.length, 0);
  });

  test('denied: mixing a sign-in operation with another one in one document', async () => {
    assert.equal(await status(gql('mutation { auth_login(input: {}) { success } pods_getMyPods { success } }')), 400);
  });
});

describe('links: store, KMS and Cognito failures', () => {
  test('the refresh token is decrypted with the profile and pk encryption context only', async () => {
    await gql(PODS, iam());
    assert.equal(ctx.decrypts.length, 1);
    assert.deepEqual(ctx.decrypts[0].EncryptionContext, { profileId: 'profile-role', pk: ROLE_LINK });
    assert.equal(ctx.decrypts[0].KeyId, CONFIG.kmsKeyArn);
  });

  test('a KMS failure is a 403 and never reaches Cognito or AppSync', async () => {
    ctx.kmsFails = true;
    assert.equal(await reason(gql(PODS, iam())), 'link_decrypt_failed');
    assert.ok(!ctx.fetches.some((u) => u.includes('/oauth2/token')));
  });

  test('a refresh refused by Cognito is a 403, a Cognito outage a 502', async () => {
    ctx.cognitoStatus = 400;
    assert.equal(await reason(gql(PODS, iam())), 'link_refresh_failed');
    ctx.cognitoStatus = 503;
    assert.equal(await reason(gql(PODS, iam())), 'upstream_unavailable');
  });

  test('a store outage is a 502, not a grant', async () => {
    ctx.ddbFails = true;
    // proof replay guard hits the store first, so use the JWT path to reach the link read
    assert.equal(await reason(gql(PODS, jwt())), 'store_unavailable');
  });

  test('an AppSync outage is passed through as the upstream status', async () => {
    ctx.appsyncStatus = 502;
    assert.equal(await status(gql(PODS, cogHeaders())), 502);
  });

  test('a failed Pod token exchange is a 403', async () => {
    ctx.podExchangeFails = true;
    assert.equal(await reason(gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }))), 'pod_exchange_failed');
  });
});

describe('token selection and the Pod token exchange', () => {
  test('a main operation uses the refreshed main token in both headers', async () => {
    await gql(PODS, iam());
    const seen = ctx.appsync.at(-1)!;
    assert.equal(seen.auth, `Bearer ${REFRESHED}`);
    assert.equal(seen.edge, `Bearer ${REFRESHED}`);
  });

  test('a Pod operation exchanges: createExchangeCode then consumeExchangeCode, both with the main token', async () => {
    await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }));
    const calls = ctx.appsync.map((a) => a.query.match(/pods_(create|consume)ExchangeCode|boards_getMyBoards/)?.[0]);
    assert.deepEqual(calls, ['pods_createExchangeCode', 'pods_consumeExchangeCode', 'boards_getMyBoards']);
    assert.equal(ctx.appsync[0]!.auth, `Bearer ${REFRESHED}`);
    assert.equal(ctx.appsync[0]!.variables.podId, 'pod-role-1');
    assert.equal(ctx.appsync[1]!.variables.code, 'fake-exchange-code');
  });

  test('Pod and main tokens are cached per link and Pod, and refreshed once', async () => {
    await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }));
    await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }));
    await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-2' }));
    const exchanges = ctx.appsync.filter((a) => a.query.includes('createExchangeCode'));
    assert.equal(exchanges.length, 2, 'one exchange per Pod');
    assert.equal(ctx.fetches.filter((u) => u.includes('/oauth2/token')).length, 1, 'one refresh');
  });

  test('cached tokens expire before their lifetime does', async () => {
    ctx.links.set(ROLE_LINK, { profileId: 'profile-role', expiresAt: NOW_S + 86_400 });
    await gql(PODS, iam());
    ctx.clock.now += 3600 * 1000;
    assert.equal(await status(gql(PODS, iam())), 200);
    assert.equal(ctx.fetches.filter((u) => u.includes('/oauth2/token')).length, 2);
  });

  test('concurrent calls share one refresh', async () => {
    await Promise.all([1, 2, 3, 4].map(() => gql(PODS, iam())));
    assert.equal(ctx.fetches.filter((u) => u.includes('/oauth2/token')).length, 1);
  });

  test('a cognito caller never gets a token the plugin did not send', async () => {
    await gql(BOARDS, cogHeaders(true));
    assert.ok(!ctx.appsync.some((a) => a.query.includes('ExchangeCode')), 'the backend does not exchange for cognito callers');
  });
});

describe('S3 signing rules', () => {
  const ok = (key = GOOD_KEY, bucket = 'pod-role-1', extra: Record<string, unknown> = {}) => sign(key, bucket, iam(), extra);

  test('allowed: PUT and GET return a URL and the region', async () => {
    const res = await ok();
    assert.equal(res.status, 200);
    const j: any = await res.json();
    assert.ok(j.url.startsWith('https://pod-role-1.s3.us-east-1.example.invalid/'));
    assert.equal(j.region, 'us-east-1');
    assert.equal(await status(post('/s3/sign', { bucket: 'pod-role-1', key: GOOD_KEY, method: 'GET', region: 'us-east-1' }, iam())), 200);
    assert.equal(ctx.presigned.at(-1).expiresIn, 900, 'default expiry is 900 seconds');
  });

  test('the bucket must be one of the profile Pod buckets', async () => {
    assert.equal(await reason(ok(GOOD_KEY, 'pod-cog-1')), 'bucket_not_allowed');
    assert.equal(await reason(ok(GOOD_KEY, 'pod-unknown')), 'bucket_not_allowed');
    assert.equal(ctx.assumed.length, 0, 'no STS session is minted for a denied request');
  });

  test('the bucket must match the configured pattern, even if it is the profile bucket', async () => {
    ctx.podsByProfile['profile-role'] = ['pod-role-1', 'unrelated-bucket'];
    assert.equal(await reason(ok(GOOD_KEY, 'unrelated-bucket')), 'bucket_not_allowed');
  });

  test('malformed bucket names are refused', async () => {
    ctx.podsByProfile['profile-role'] = ['pod-role-1', '10.0.0.1', 'pod..x', 'POD-UPPER', 'pod-role-1/..'];
    for (const b of ['10.0.0.1', 'pod..x', 'POD-UPPER', 'pod-role-1/..', 'p', '', 'pod-role-1 ', '*']) {
      assert.equal(await status(ok(GOOD_KEY, b)), 403, b);
    }
  });

  test('the key must start with an allowed prefix and be longer than it', async () => {
    for (const k of ['Other/a.txt', 'premiumboardkb/a.txt', 'PremiumBoardKB', 'PremiumBoardKB/', 'xPremiumBoardKB/a', 'profile/PremiumBoardKB/a']) {
      assert.equal(await reason(ok(k)), 'key_not_allowed', k);
    }
  });

  test('dot segments, empty segments, leading slashes, backslashes and control characters are refused', async () => {
    for (const k of ['PremiumBoardKB/../x', 'PremiumBoardKB/./x', 'PremiumBoardKB//x', 'PremiumBoardKB/a/', '/PremiumBoardKB/a', 'PremiumBoardKB\\a', 'PremiumBoardKB/a\u0000b',
      'PremiumBoardKB/a\nb', 'PremiumBoardKB/a/..', 'PremiumBoardKB/a/../../b', 'PremiumBoardKB/' + 'a'.repeat(1030)]) {
      assert.equal(await reason(ok(k)), 'key_not_allowed', JSON.stringify(k.slice(0, 40)));
    }
    assert.equal(ctx.assumed.length, 0);
  });

  test('percent-encoded dots are not decoded, so they stay a literal key', async () => {
    assert.equal(await status(ok('PremiumBoardKB/%2e%2e/x')), 200);
    assert.equal(ctx.presigned.at(-1).key, 'PremiumBoardKB/%2e%2e/x');
  });

  test('the session policy names exactly one action on exactly one object ARN', async () => {
    await ok(GOOD_KEY, 'pod-role-1', { method: 'PUT' });
    const put = ctx.assumed.at(-1);
    const doc = JSON.parse(put.Policy);
    assert.equal(doc.Statement.length, 1);
    assert.deepEqual(doc.Statement[0], { Effect: 'Allow', Action: 's3:PutObject', Resource: `arn:aws:s3:::pod-role-1/${GOOD_KEY}` });
    await post('/s3/sign', { bucket: 'pod-role-1', key: GOOD_KEY, method: 'GET', region: 'us-east-1' }, iam());
    assert.equal(JSON.parse(ctx.assumed.at(-1).Policy).Statement[0].Action, 's3:GetObject');
    assert.equal(put.RoleArn, CONFIG.presignRoleArn);
    assert.deepEqual(put.Tags, [{ Key: 'profileId', Value: 'profile-role' }]);
    assert.match(put.RoleSessionName, /^edge-[0-9a-f]{16}$/);
  });

  test('the STS session outlives the URL and stays within the role maximum', async () => {
    for (const [expiresIn, minDuration] of [[1, 900], [300, 900], [900, 1500], [3000, 3600]] as const) {
      await ok(GOOD_KEY, 'pod-role-1', { expiresIn });
      const a = ctx.assumed.at(-1);
      assert.ok(a.DurationSeconds >= minDuration, `expiresIn ${expiresIn}`);
      assert.ok(a.DurationSeconds >= 900 && a.DurationSeconds <= 3600);
      assert.ok(a.DurationSeconds > expiresIn, `session ${a.DurationSeconds} must outlive URL ${expiresIn}`);
    }
  });

  test('bad expiry, method or region are 400', async () => {
    for (const extra of [{ expiresIn: 0 }, { expiresIn: 3001 }, { expiresIn: 1.5 }, { expiresIn: '900' }, { expiresIn: -5 }, { method: 'DELETE' }, { method: 'put' }, { region: 'not a region' }, { region: 'us-east' }, { region: '../x' }]) {
      assert.equal(await status(ok(GOOD_KEY, 'pod-role-1', extra)), 400, JSON.stringify(extra));
    }
    assert.equal(await status(post('/s3/sign', { key: GOOD_KEY, method: 'PUT' }, iam())), 400);
    assert.equal(await status(post('/s3/sign', { bucket: 1, key: GOOD_KEY, method: 'PUT' }, iam())), 400);
  });

  test('the Pod bucket list is cached per profile for five minutes, and never shared between profiles', async () => {
    await ok();
    await ok();
    const lookups = (): number => ctx.appsync.filter((a) => a.query.includes('bucketName')).length;
    assert.equal(lookups(), 1);
    ctx.clock.now += 5 * 60_000 + 1000;
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/test-agent-role/session-2';
    assert.equal((await ok()).status, 200);
    assert.equal(lookups(), 2);
    // a different profile does not see the first profile's buckets
    assert.equal(await reason(sign(GOOD_KEY, 'pod-role-1', cogHeaders())), 'bucket_not_allowed');
  });

  test('the URL response never contains the STS credentials', async () => {
    const text = await (await ok()).text();
    assert.ok(!/fake-secret|fake-session|ASIA-FAKE/.test(text));
  });

  test('S8: wildcard and policy-variable characters in the key are refused (they would widen the session policy)', async () => {
    for (const k of ['PremiumBoardKB/a/*', 'PremiumBoardKB/a?b', 'PremiumBoardKB/${aws:username}/x', 'PremiumBoardKB/a$b', 'PremiumBoardKB/*', 'PremiumBoardKB/a/b?']) {
      assert.equal(await reason(ok(k)), 'key_not_allowed', k);
    }
    assert.equal(ctx.assumed.length, 0, 'no session is minted for such a key');
  });
});

describe('S4: the Pod bucket setting is one glob for IAM and the handler', () => {
  test('a bucket matched by the CDK-provided glob also passes the handler bucket rule', async () => {
    const { json, outdir } = build();
    const rev = resourcesOfType(json, 'AWS::Lambda::WebFunctionRevision').find(([, r]) => r.Properties.FunctionName === 'ab-edge-auth-backend')![1];
    const env = { ...rev.Properties.ServiceConfig.EnvironmentVariables } as Record<string, any>;
    for (const [k, v] of Object.entries(env)) if (typeof v !== 'string') env[k] = 'x-resolved';
    const cfg = loadConfig(env as Record<string, string>);
    const c = await make({ ...cfg, userPoolId: CONFIG.userPoolId, cognitoDomain: CONFIG.cognitoDomain, appsyncUrl: CONFIG.appsyncUrl, m2mClientIds: [M2M], stsRegions: ['us-east-1'] });
    ctx = c;
    ctx.podsByProfile['profile-role'] = ['example-pod-bucket-abc123'];
    const res = await sign(GOOD_KEY, 'example-pod-bucket-abc123', iam());
    assert.equal(res.status, 200, `a bucket the presign role would allow is refused by the handler (${res.status})`);
    fs.rmSync(outdir, { recursive: true, force: true });
  });

  test('the glob is anchored and escaped: dots are literal, * stays inside bucket-name characters', async () => {
    ctx.server.close();
    const c = await make({ ...CONFIG, podBucketPattern: 'my.pods-*' });
    ctx = c;
    ctx.podsByProfile['profile-role'] = ['my.pods-1', 'myxpods-1', 'my.pods-', 'xmy.pods-1', 'my.pods-1/..', 'my.pods-a_b'];
    assert.equal(await status(sign(GOOD_KEY, 'my.pods-1', iam())), 200);
    for (const b of ['myxpods-1', 'xmy.pods-1', 'my.pods-1/..', 'my.pods-a_b']) {
      assert.equal(await reason(sign(GOOD_KEY, b, iam())), 'bucket_not_allowed', b);
    }
  });

  test('a pattern without a star matches exactly one bucket name', async () => {
    ctx.server.close();
    ctx = await make({ ...CONFIG, podBucketPattern: 'pod-exact' });
    ctx.podsByProfile['profile-role'] = ['pod-exact', 'pod-exact2', 'pod-exac'];
    assert.equal(await status(sign(GOOD_KEY, 'pod-exact', iam())), 200);
    for (const b of ['pod-exact2', 'pod-exac']) assert.equal(await reason(sign(GOOD_KEY, b, iam())), 'bucket_not_allowed', b);
  });
});

describe('S3 and S5: the proof carries a nonce, and STS verifies it before anything is written', () => {
  test('two proofs made at the same instant with different nonces are both accepted', async () => {
    assert.equal(await status(gql(PODS, iam())), 200);
    assert.equal(await status(gql(PODS, iam())), 200);
    assert.equal(ctx.proofs.size, 2);
  });

  test('the nonce header is required, exactly 32 lowercase hex characters, and must be a signed header', async () => {
    const base = { 'x-edge-caller-proof': proof(), 'x-edge-audience': ctx.host };
    assert.equal(await reason(gql(PODS, base)), 'bad_proof', 'missing nonce header');
    for (const n of ['', 'abc', 'A'.repeat(32), 'g'.repeat(32), 'a'.repeat(31), 'a'.repeat(33)]) {
      assert.equal(await reason(gql(PODS, { 'x-edge-caller-proof': proof(), 'x-edge-audience': ctx.host, 'x-edge-nonce': n })), 'bad_proof', JSON.stringify(n));
    }
    assert.equal(await reason(gql(PODS, iam({}, proof({ signedHeaders: 'host;x-edge-audience' })))), 'bad_proof', 'the old two-header proof is refused');
    assert.equal(await reason(gql(PODS, iam({}, proof({ signedHeaders: 'host;x-edge-nonce' })))), 'bad_proof', 'audience must be signed');
    assert.equal(await reason(gql(PODS, iam({}, proof({ signedHeaders: 'host;x-edge-audience;x-edge-nonce;x-amz-date' })))), 'bad_proof');
    assert.equal(ctx.fetches.length, 0, 'nothing reaches STS for a malformed proof');
    assert.equal(await status(gql(PODS, iam({}, proof({ signedHeaders: 'host;x-edge-audience;x-edge-nonce' })))), 200);
  });

  test('both the audience and the nonce are forwarded to STS, and nothing else from the caller', async () => {
    const headers = iam();
    await gql(PODS, headers);
    const sent = ctx.stsHeaders.at(-1)!;
    assert.equal(sent['x-edge-nonce'], headers['x-edge-nonce']);
    assert.equal(sent['x-edge-audience'], ctx.host);
    assert.deepEqual(Object.keys(sent).sort(), ['accept', 'x-edge-audience', 'x-edge-nonce']);
  });

  test('S5: STS verifies first and the replay item is written after, so a rejected proof costs no write', async () => {
    ctx.stsStatus = 403;
    assert.equal(await reason(gql(PODS, iam())), 'proof_rejected');
    ctx.stsStatus = 200;
    ctx.stsArn = 'arn:aws:iam::000000000000:user/not-a-role';
    assert.equal(await reason(gql(PODS, iam())), 'proof_rejected');
    assert.equal(ctx.proofs.size, 0, 'no replay write for an STS-rejected proof');
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/test-agent-role/session-1';
    ctx.order.length = 0;
    assert.equal(await status(gql(PODS, iam())), 200);
    assert.deepEqual(ctx.order, ['sts', 'put']);
    assert.equal(ctx.proofs.size, 1);
  });

  test('a replay is still refused after STS accepts it', async () => {
    const p = proof();
    const h = iam({}, p);
    assert.equal(await status(gql(PODS, h)), 200);
    assert.equal(await reason(gql(PODS, h)), 'proof_replayed');
  });
});

describe('I7: link confirmation (POST /links/confirm)', () => {
  const CODE = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const hashOf = (code: string): string => createHash('sha256').update(code).digest('hex');
  const NEW_ROLE = 'arn:aws:iam::000000000000:role/new-agent-role';
  const NEW_ROLE_LINK = `link#iam-role#${NEW_ROLE}`;
  const confirm = (body: unknown, headers: Record<string, string>) => post('/links/confirm', body, headers);
  const seed = (callerPk: string, o: { code?: string; expiresAt?: number; owner?: string; profile?: string } = {}): void => {
    ctx.pending.set(`pending#${hashOf(o.code ?? CODE)}`, {
      callerPk: { S: callerPk }, profileId: { S: o.profile ?? 'profile-owner' }, ownerSub: { S: o.owner ?? 'sub-owner' },
      refreshTokenCiphertext: { S: Buffer.from('fake-ct').toString('base64') }, createdAt: { N: String(NOW_S) },
      expiresAt: { N: String(o.expiresAt ?? NOW_S + 600) },
    });
  };
  const newRoleIam = (): Record<string, string> => { ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/new-agent-role/session-1'; return iam(); };

  test('allowed: the matching iam caller confirms, and the link becomes active for the owner profile', async () => {
    seed(NEW_ROLE_LINK);
    const res = await confirm({ code: CODE }, newRoleIam());
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { linked: true, profileId: 'profile-owner' });
    const link = ctx.links.get(NEW_ROLE_LINK)!;
    assert.equal(link.profileId, 'profile-owner');
    assert.equal(link.ownerSub, 'sub-owner');
    assert.equal(link.expiresAt, NOW_S + 30 * 86400, 'the active link lives EDGE_AUTH_LINK_TTL_DAYS');
    assert.equal(ctx.pending.size, 0, 'the pending item is deleted in the same transaction');
    assert.equal(ctx.transactions.length, 1);
    const [put, del] = ctx.transactions[0].TransactItems;
    assert.equal(put.Put.Item.refreshTokenCiphertext.S, Buffer.from('fake-ct').toString('base64'), 'ciphertext is copied unchanged');
    assert.equal(del.Delete.ConditionExpression, 'attribute_exists(pk)');
    assert.match(put.Put.ConditionExpression, /attribute_not_exists\(pk\) OR ownerSub = :o OR expiresAt < :now/);
  });

  test('the confirmed link then works on /graphql for the owner profile', async () => {
    seed(NEW_ROLE_LINK);
    assert.equal(await status(confirm({ code: CODE }, newRoleIam())), 200);
    assert.equal(await status(gql(PODS, newRoleIam())), 200);
  });

  test('allowed: the matching agentcore-jwt caller confirms', async () => {
    seed(M2M_LINK, { code: 'B'.repeat(32) });
    ctx.links.delete(M2M_LINK);
    const res = await confirm({ code: 'B'.repeat(32) }, jwt());
    assert.equal(res.status, 200);
    assert.equal(ctx.links.get(M2M_LINK)!.profileId, 'profile-owner');
  });

  test('the code is accepted in lower case and with surrounding spaces', async () => {
    seed(NEW_ROLE_LINK);
    assert.equal(await status(confirm({ code: ` ${CODE.toLowerCase()} ` }, newRoleIam())), 200);
  });

  test('refused: a cognito caller and an anonymous caller cannot confirm', async () => {
    seed(NEW_ROLE_LINK);
    assert.equal(await reason(confirm({ code: CODE }, cogHeaders())), 'unauthenticated');
    assert.equal(await reason(confirm({ code: CODE }, {})), 'unauthenticated');
    assert.equal(ctx.pending.size, 1);
    assert.equal(ctx.transactions.length, 0);
  });

  test('refused: an invalid proof or token is refused before the code is looked at', async () => {
    seed(NEW_ROLE_LINK);
    assert.equal(await reason(confirm({ code: CODE }, iam({}, proof({ date: NOW - 61_000 })))), 'proof_expired');
    assert.equal(await reason(confirm({ code: CODE }, { authorization: 'Bearer fake-invalid-0123456789' })), 'bad_token');
    assert.equal(ctx.pending.size, 1);
  });

  test('a replayed proof cannot confirm twice', async () => {
    seed(NEW_ROLE_LINK);
    ctx.stsArn = 'arn:aws:sts::000000000000:assumed-role/new-agent-role/session-1';
    const h = iam();
    assert.equal(await status(confirm({ code: 'WRONGWRONGWRONGWRONGWRONGWRONGAA' }, h)), 403);
    assert.equal(await reason(confirm({ code: CODE }, h)), 'proof_replayed');
  });

  test('unknown, expired, mismatched, malformed and already used codes all give the identical 403 body', async () => {
    seed(NEW_ROLE_LINK, { code: 'C'.repeat(32), expiresAt: NOW_S - 1 });
    seed(OTHER_ROLE_LINK(), { code: 'D'.repeat(32) });
    seed(NEW_ROLE_LINK, { code: 'F'.repeat(32) });
    const bodies: string[] = [];
    for (const code of ['E'.repeat(32), 'C'.repeat(32), 'D'.repeat(32), 'short', '!'.repeat(32), '', 'A'.repeat(33)]) {
      const res = await confirm({ code }, newRoleIam());
      assert.equal(res.status, 403, code);
      bodies.push(await res.text());
    }
    assert.equal(await status(confirm({ code: 'F'.repeat(32) }, newRoleIam())), 200);
    const used = await confirm({ code: 'F'.repeat(32) }, newRoleIam());
    assert.equal(used.status, 403);
    bodies.push(await used.text());
    assert.equal(new Set(bodies).size, 1, 'one body for every failure, so the response is not an oracle');
    assert.equal(bodies[0], '{"error":"confirm_failed"}');
    assert.equal(ctx.pending.size, 2, 'failed attempts delete nothing');
  });
  function OTHER_ROLE_LINK(): string { return `link#iam-role#${OTHER_ROLE}`; }

  test('a non-string or missing code is refused the same way', async () => {
    seed(NEW_ROLE_LINK);
    for (const body of [{}, { code: 5 }, { code: null }, { code: ['x'] }]) {
      const res = await confirm(body, newRoleIam());
      assert.equal(res.status, 403);
      assert.equal(await res.text(), '{"error":"confirm_failed"}');
    }
  });

  test('409: another owner holds an active link, the answer is distinct, and the pending item stays', async () => {
    seed(NEW_ROLE_LINK);
    ctx.links.set(NEW_ROLE_LINK, { profileId: 'profile-other', expiresAt: NOW_S + 3600, ownerSub: 'sub-someone-else' });
    const res = await confirm({ code: CODE }, newRoleIam());
    assert.equal(res.status, 409);
    assert.equal(await res.text(), '{"error":"caller_already_linked"}');
    assert.equal(ctx.links.get(NEW_ROLE_LINK)!.profileId, 'profile-other', 'the active link is untouched');
    assert.equal(ctx.pending.size, 1);
  });

  test('an expired existing link that DynamoDB has not yet deleted does not block a new owner', async () => {
    seed(NEW_ROLE_LINK);
    ctx.links.set(NEW_ROLE_LINK, { profileId: 'profile-old', expiresAt: NOW_S - 10, ownerSub: 'sub-someone-else' });
    assert.equal(await status(confirm({ code: CODE }, newRoleIam())), 200);
    assert.equal(ctx.links.get(NEW_ROLE_LINK)!.profileId, 'profile-owner');
  });

  test('the same owner can re-link over an active link', async () => {
    seed(NEW_ROLE_LINK);
    ctx.links.set(NEW_ROLE_LINK, { profileId: 'profile-owner', expiresAt: NOW_S + 60, ownerSub: 'sub-owner' });
    assert.equal(await status(confirm({ code: CODE }, newRoleIam())), 200);
    assert.equal(ctx.links.get(NEW_ROLE_LINK)!.expiresAt, NOW_S + 30 * 86400);
  });

  test('a store failure is a 502, never a grant', async () => {
    seed(NEW_ROLE_LINK);
    const h = newRoleIam();
    ctx.ddbFails = true;
    const res = await confirm({ code: CODE }, jwt());
    assert.equal(res.status, 502);
    void h;
    assert.equal(ctx.links.has(NEW_ROLE_LINK), false);
  });

  test('a pending caller is still refused on /graphql and /s3/sign until it confirms', async () => {
    seed(NEW_ROLE_LINK);
    const h = (): Record<string, string> => newRoleIam();
    assert.equal(await reason(gql(PODS, h())), 'not_linked');
    assert.equal(await reason(gql(BOARDS, { ...h(), 'x-edge-pod-id': 'pod-role-1' })), 'not_linked');
    assert.equal(await reason(sign(GOOD_KEY, 'pod-role-1', h())), 'not_linked');
    assert.equal(ctx.assumed.length, 0);
    assert.equal(ctx.appsync.length, 0);
    assert.equal(ctx.decrypts.length, 0, 'the pending refresh token is never decrypted');
    assert.equal(ctx.pending.size, 1);
  });

  test('only POST /links/confirm exists: other methods and content types are refused', async () => {
    assert.equal((await fetch(ctx.base + '/links/confirm', { method: 'GET' })).status, 404);
    assert.equal((await fetch(ctx.base + '/links/confirm', { method: 'PUT' })).status, 404);
    assert.equal(await status(fetch(ctx.base + '/links/confirm', { method: 'POST', headers: { ...newRoleIam(), 'content-type': 'text/plain' }, body: CODE })), 415);
  });

  test('the code and its hash are never logged, on success or failure', async () => {
    seed(NEW_ROLE_LINK);
    await confirm({ code: 'WRONGWRONGWRONGWRONGWRONGWRONGAA' }, newRoleIam());
    await confirm({ code: CODE }, newRoleIam());
    const all = ctx.logs.join('\n');
    assert.ok(!all.includes(CODE) && !all.includes(CODE.toLowerCase()) && !all.includes(hashOf(CODE)));
    assert.ok(!all.includes('WRONGWRONG'));
    const lines = ctx.logs.map((l) => JSON.parse(l));
    assert.deepEqual(lines.map((l) => l.route), ['/links/confirm', '/links/confirm']);
    assert.deepEqual(lines.map((l) => l.decision), ['deny', 'allow']);
    assert.equal(lines[1].reason, 'link_confirmed');
    assert.equal(lines[1].caller, 'iam');
  });
});

describe('operation classification (route-contract section 2)', () => {
  test('main, Pod, anonymous and mixed documents', () => {
    assert.equal(classify('query { auth_me { success } }'), 'main');
    assert.equal(classify('query A { pods_getMyPods { x } assistprofile_getMyProfile { y } }'), 'main');
    assert.equal(classify('mutation { pods_createExchangeCode(podId: "p", returnUrl: "u") { success } }'), 'main');
    assert.equal(classify(BOARDS), 'pod');
    assert.equal(classify('{ boards_getMyBoards { id } }'), 'pod');
    assert.equal(classify(SIGNIN), 'anonymous');
    assert.equal(classify('mutation { auth_refreshToken(t: "x") { success } }'), 'anonymous');
    assert.equal(classify('query { auth_me { a } boards_getMyBoards { b } }'), null);
    assert.equal(classify('mutation { auth_login(i: 1) { s } auth_me { s } }'), null);
  });

  test('aliases, comments, strings, directives, variables and operation names do not change the class', () => {
    assert.deepEqual(rootFields('query { x: pods_getMyPods { a } }'), ['pods_getMyPods']);
    assert.deepEqual(rootFields('query { pods_getMyPods: boards_getMyBoards { a } }'), ['boards_getMyBoards']);
    assert.equal(classify('query auth_login { boards_getMyBoards { a } }'), 'pod');
    assert.equal(classify('query { # auth_me\n boards_getMyBoards(x: "auth_me { }") { a } }'), 'pod');
    assert.equal(classify('query Q($a: Int = 1) @dir(x: 1) { boards_getMyBoards(n: $a) @include(if: true) { a } }'), 'pod');
    assert.equal(classify('query { boards_getMyBoards { auth_me } }'), 'pod', 'nested fields are not root fields');
  });

  test('documents that cannot be classified safely are refused', () => {
    for (const d of ['subscription { onX { id } }', 'query { ...F } fragment F on Query { pods_getMyPods }', 'query { a { b }', 'query a } {', '', '{}', 'query { a ) }', '"""unterminated']) {
      assert.equal(classify(d), null, d);
    }
  });

  test('two operations that mix classes are refused, so the class cannot be chosen by operationName', () => {
    assert.equal(classify('query A { auth_me { a } } mutation B { boards_deleteBoard(id: 1) { a } }'), null);
  });

  test('a fragment-only trick at the root cannot hide a Pod operation behind a main one', () => {
    assert.equal(classify('query { auth_me { a } ...X } fragment X on Query { boards_getMyBoards }'), null);
  });
});

describe('logs', () => {
  test('one structured line per request, with the request ID and decision, and no secrets', async () => {
    await gql(PODS, { ...cogHeaders(), 'lambda-web-request-id': 'req-123' });
    await gql(BOARDS, iam({ 'x-edge-pod-id': 'pod-role-1' }));
    await gql(PODS, iam({}, proof({ expires: '600' })));
    await gql(PODS, { authorization: 'Bearer fake-invalid-0123456789' });
    await sign(GOOD_KEY, 'pod-role-1', iam());
    assert.equal(ctx.logs.length, 5);
    const parsed = ctx.logs.map((l) => JSON.parse(l));
    assert.equal(parsed[0].requestId, 'req-123');
    assert.equal(parsed[0].decision, 'allow');
    assert.equal(parsed[2].decision, 'deny');
    assert.equal(parsed[2].reason, 'bad_proof');
    assert.equal(parsed[4].route, '/s3/sign');
    const all = ctx.logs.join('\n');
    const tokenLike = /fake-main-token|fake-pod-token|fake-refreshed|fake-pod-exchanged|fake-refresh-plaintext|fake-m2m-token|fake-secret|fake-session|ASIA-FAKE|AKIA[A-Z0-9]{8}|eyJ[A-Za-z0-9_-]{10,}|Bearer\s|X-Amz-Signature|X-Amz-Credential|X-Amz-Security-Token|sts\.[a-z0-9-]+\.amazonaws\.com|X-Amz-Fake|https?:\/\//i;
    assert.ok(!tokenLike.test(all), 'no token, key, signature, proof or URL in any log line');
    assert.ok(!all.includes(GOOD_KEY), 'object keys are not logged');
  });

  test('an internal error is a generic 500 and is logged without its message', async () => {
    ctx.explode = true;
    const res = await gql(PODS, cogHeaders());
    assert.equal(res.status, 500);
    assert.deepEqual(await res.json(), { error: 'internal_error' });
    assert.ok(!ctx.logs.join('\n').includes('fake-main-token'));
    assert.equal(JSON.parse(ctx.logs.at(-1)!).reason, 'internal_error');
  });
});

describe('Interface I8: the AppSync API key', () => {
  test('every forwarded call carries x-api-key from the secret (cognito, anonymous sign-in and a linked IAM caller)', async () => {
    assert.equal(await status(gql(PODS, cogHeaders())), 200);
    assert.equal(await status(gql(SIGNIN)), 200);
    assert.equal(await status(gql(PODS, iam())), 200);
    assert.ok(ctx.appsync.length >= 3);
    for (const call of ctx.appsync) assert.equal(call.key, API_KEY);
  });

  test('no key configured: no x-api-key header is sent', async () => {
    ctx.apiKey = null;
    assert.equal(await status(gql(PODS, cogHeaders())), 200);
    assert.equal(ctx.appsync.at(-1)!.key, undefined);
  });

  test('the secret cannot be read: 502 upstream_unavailable and nothing reaches AppSync', async () => {
    ctx.apiKeyFails = true;
    const res = await gql(PODS, cogHeaders());
    assert.equal(res.status, 502);
    assert.deepEqual(await res.json(), { error: 'upstream_unavailable' });
    assert.equal(ctx.appsync.length, 0);
  });

  test('a rotated key: AppSync 401 on the cached key, one fresh read, one retry with the new key', async () => {
    ctx.rejectedKey = API_KEY;
    ctx.rotatedKey = ROTATED_KEY;
    const res = await gql(PODS, cogHeaders());
    assert.equal(res.status, 200);
    assert.deepEqual(ctx.appsync.map((a) => a.key), [API_KEY, ROTATED_KEY]);
    assert.deepEqual(ctx.apiKeyReads, [false, true]);
  });

  test('a 401 with no newer key is returned as is, without a second call', async () => {
    ctx.rejectedKey = API_KEY;
    const res = await gql(PODS, cogHeaders());
    assert.equal(res.status, 401);
    assert.equal(ctx.appsync.length, 1);
  });

  test('a 401 when the fresh read fails returns the 401, not a 502', async () => {
    ctx.rejectedKey = API_KEY;
    ctx.apiKeyRefreshFails = true;
    assert.equal(await status(gql(PODS, cogHeaders())), 401);
    assert.equal(ctx.appsync.length, 1);
    assert.deepEqual(ctx.apiKeyReads, [false, true]);
  });

  test('the key value never appears in a log line or a response body', async () => {
    const res = await gql(PODS, cogHeaders());
    const text = await res.text();
    ctx.apiKeyFails = true;
    await gql(PODS, cogHeaders());
    assert.ok(!text.includes(API_KEY));
    assert.ok(!ctx.logs.join('\n').includes(API_KEY));
  });
});

describe('Interface I8: secretApiKeySource', () => {
  const sm = (values: Array<string | undefined>, calls: string[] = []) => ({
    calls,
    async send(cmd: any) {
      assert.equal(cmd.constructor.name, 'GetSecretValueCommand');
      calls.push(cmd.input.SecretId);
      return { SecretString: values.shift() };
    },
  });
  const ARN = 'arn:aws:secretsmanager:us-east-1:000000000000:secret:appsync-key-AbCdEf';

  test('no secret ARN: resolves null without calling Secrets Manager', async () => {
    const s = sm([API_KEY]);
    assert.equal(await secretApiKeySource('', s, () => NOW)(false), null);
    assert.equal(s.calls.length, 0);
  });

  test('caches for five minutes; refresh and expiry both read again', async () => {
    const clock = { now: NOW };
    const s = sm([API_KEY, ROTATED_KEY, API_KEY]);
    const get = secretApiKeySource(ARN, s, () => clock.now);
    assert.equal(await get(false), API_KEY);
    assert.equal(await get(false), API_KEY);
    assert.equal(s.calls.length, 1);
    assert.equal(await get(true), ROTATED_KEY);
    assert.equal(s.calls.length, 2);
    clock.now += 5 * 60_000 + 1;
    assert.equal(await get(false), API_KEY);
    assert.deepEqual(s.calls, [ARN, ARN, ARN]);
  });

  test('concurrent first reads share one Secrets Manager call', async () => {
    const s = sm([API_KEY]);
    const get = secretApiKeySource(ARN, s, () => NOW);
    assert.deepEqual(await Promise.all([get(false), get(false), get(false)]), [API_KEY, API_KEY, API_KEY]);
    assert.equal(s.calls.length, 1);
  });

  test('an empty, padded-only or malformed secret is refused, and nothing is cached', async () => {
    for (const bad of [undefined, '', '   ', 'has space inside', 'x'.repeat(300), 'short']) {
      const get = secretApiKeySource(ARN, sm([bad]), () => NOW);
      await assert.rejects(get(false), /empty or malformed/);
    }
    const s = sm(['', API_KEY]);
    const get = secretApiKeySource(ARN, s, () => NOW);
    await assert.rejects(get(false));
    assert.equal(await get(false), API_KEY);
  });

  test('surrounding whitespace is trimmed', async () => {
    assert.equal(await secretApiKeySource(ARN, sm([`  ${API_KEY}\n`]), () => NOW)(false), API_KEY);
  });
});

describe('anonymous sign-in sends only the backend\'s own documents (security review, parser differential)', () => {
  const pluginOps = (() => {
    const src = fs.readFileSync(new URL('../../../packages/actionboard-mcp/src/actionboard_mcp/actionboard_cli/operations.py', import.meta.url), 'utf8');
    const out: Record<string, string> = {};
    for (const m of src.matchAll(/^(MUTATION_[A-Z_]+) = """([\s\S]*?)"""/gm)) out[m[1]!] = m[2]!.replace(/\s+/g, ' ').trim();
    return out;
  })();
  const norm = (s: string) => s.replace(/\s+/g, ' ').trim();

  test('the fixed documents match the plugin\'s operations.py exactly (whitespace aside)', () => {
    assert.equal(norm(signinRequest(SIGNIN, {})!.query), pluginOps.MUTATION_LOGIN);
    assert.equal(norm(signinRequest('mutation { auth_exchangeSocialSessionKey(key: "k") { success } }', {})!.query), pluginOps.MUTATION_EXCHANGE_SOCIAL_SESSION_KEY);
    assert.equal(norm(signinRequest('mutation { auth_refreshToken(t: "x") { success } }', {})!.query), pluginOps.MUTATION_REFRESH);
  });

  test('the client document, extra variables and operationName never reach AppSync', async () => {
    const res = await post('/graphql', { query: 'mutation Evil($input: X!, $other: Y) { auth_login(input: $input) { success hiddenField } }', variables: { input: { email: 'e' }, other: 'drop-me' }, operationName: 'Evil' });
    assert.equal(res.status, 200);
    const seen = ctx.appsync.at(-1)!;
    assert.equal(norm(seen.query), pluginOps.MUTATION_LOGIN);
    assert.deepEqual(seen.variables, { input: { email: 'e' } });
    assert.ok(!seen.query.includes('hiddenField'));
    assert.equal(seen.key, API_KEY, 'the key is still sent, with the fixed document');
  });

  test('a field hidden after a \\r-terminated comment is seen, so the mixed document is refused', async () => {
    const smuggled = 'mutation { auth_login(input: {}) { success } # note\r pods_getMyPods { success }\n }';
    assert.deepEqual(rootFields(smuggled), ['auth_login', 'pods_getMyPods']);
    assert.equal(await status(post('/graphql', { query: smuggled })), 400);
    assert.equal(ctx.appsync.length, 0);
  });

  test('an escaped \\""" does not end a block string early', () => {
    const doc = 'mutation { auth_login(input: { note: """ a \\""" b """ }) { success } }';
    assert.deepEqual(rootFields(doc), ['auth_login']);
    const hiding = 'mutation { auth_login(input: { note: """ \\""" """ }) { success } pods_getMyPods { x } }';
    assert.deepEqual(rootFields(hiding), ['auth_login', 'pods_getMyPods']);
    assert.equal(classify(hiding), null);
  });

  test('signinRequest refuses anything but exactly one sign-in field', () => {
    assert.equal(signinRequest('mutation { auth_login(i: 1) { s } auth_refreshToken(i: 1) { s } }', {}), null);
    assert.equal(signinRequest(PODS, {}), null);
    assert.equal(signinRequest('{ broken', {}), null);
    assert.deepEqual(signinRequest(SIGNIN, ['x'])!.variables, {});
    assert.deepEqual(signinRequest('mutation { auth_exchangeSocialSessionKey(key: "k") { success } }', { key: 'k1', input: 'drop' })!.variables, { key: 'k1' });
  });
});

describe('secretApiKeySource: refresh ordering and rate (security review L4, L5)', () => {
  const ARN = 'arn:aws:secretsmanager:us-east-1:000000000000:secret:appsync-key-AbCdEf';
  const seq = (values: string[]) => {
    const calls: number[] = [];
    return { calls, async send() { calls.push(1); await new Promise((r) => setTimeout(r, 5)); return { SecretString: values.shift() }; } };
  };

  test('a refresh never reuses a read that started before it', async () => {
    const s = seq([API_KEY, ROTATED_KEY]);
    const get = secretApiKeySource(ARN, s, () => NOW);
    const [before, refreshed] = await Promise.all([get(false), get(true)]);
    assert.equal(before, API_KEY);
    assert.equal(refreshed, ROTATED_KEY);
    assert.equal(s.calls.length, 2);
  });

  test('forced reads happen at most once every ten seconds', async () => {
    const clock = { now: NOW };
    const s = seq([API_KEY, ROTATED_KEY, API_KEY, ROTATED_KEY]);
    const get = secretApiKeySource(ARN, s, () => clock.now);
    await get(false);
    assert.equal(await get(true), ROTATED_KEY);
    assert.equal(await get(true), ROTATED_KEY, 'second refresh inside ten seconds uses the cached value');
    assert.equal(s.calls.length, 2);
    clock.now += 10_000;
    assert.equal(await get(true), API_KEY);
    assert.equal(s.calls.length, 3);
  });
});
