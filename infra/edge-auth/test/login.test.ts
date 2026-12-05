// Unit tests for the login Web Function (handlers/login/src/app.ts), driven over real HTTP with injected clients.
// No AWS calls: DynamoDB and KMS are in-memory fakes, Cognito is an injected fetch. Token values are obviously fake.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createServer, type Server } from 'node:http';
import { after, beforeEach, describe, test } from 'node:test';
import { createApp, normalizeCaller, redirectBase, validCaller } from '../handlers/login/src/app.js';

const BASE = 'https://edge.example.invalid';
const ROLE = 'arn:aws:iam::000000000000:role/test-caller-role';
const PATHED_ROLE = 'arn:aws:iam::000000000000:role/service-role/test-caller-role';
const CLIENT = 'abcdefghij0123456789klmn';
const b64u = (b: Buffer): string => b.toString('base64url');
const sha = (s: string): Buffer => createHash('sha256').update(s).digest();
const VERIFIER = 'v'.repeat(43);
const CHALLENGE = b64u(sha(VERIFIER));
const STATE = 'plugin-state-0123456789';

type Item = Record<string, any>;

class ConditionalCheckFailedException extends Error {
  override name = 'ConditionalCheckFailedException';
}

/** In-memory DynamoDB: only the commands and condition expressions the login handler issues. */
class FakeDdb {
  items = new Map<string, Item>();
  nowS = 1_800_000_000;
  async send(cmd: any): Promise<any> {
    const i = cmd.input;
    switch (cmd.constructor.name) {
      case 'PutItemCommand': {
        const pk = i.Item.pk.S as string;
        const old = this.items.get(pk);
        if (i.ConditionExpression === 'attribute_not_exists(pk)' && old) throw new ConditionalCheckFailedException('x');
        if (i.ConditionExpression?.startsWith('attribute_not_exists(pk) OR ownerSub')) {
          if (old && old.ownerSub?.S !== i.ExpressionAttributeValues[':sub'].S) throw new ConditionalCheckFailedException('x');
        }
        this.items.set(pk, structuredClone(i.Item));
        return {};
      }
      case 'GetItemCommand':
        return { Item: this.items.get(i.Key.pk.S) };
      case 'DeleteItemCommand': {
        const pk = i.Key.pk.S as string;
        const old = this.items.get(pk);
        const c: string = i.ConditionExpression ?? '';
        if (c.includes('attribute_exists(pk)')) {
          const ok = old && old.kind?.S === i.ExpressionAttributeValues[':kind'].S && Number(old.expiresAt.N) > Number(i.ExpressionAttributeValues[':now'].N);
          if (!ok) throw new ConditionalCheckFailedException('x');
        } else if (c.startsWith('ownerSub')) {
          if (!old || old.ownerSub?.S !== i.ExpressionAttributeValues[':s'].S) throw new ConditionalCheckFailedException('x');
        }
        this.items.delete(pk);
        return i.ReturnValues === 'ALL_OLD' ? { Attributes: old } : {};
      }
      case 'QueryCommand': {
        const sub = i.ExpressionAttributeValues[':s'].S;
        const prefixes = [i.ExpressionAttributeValues[':p'].S, i.ExpressionAttributeValues[':q']?.S].filter(Boolean) as string[];
        assert.equal(i.IndexName, 'byOwner', 'Query only on the index');
        return { Items: [...this.items.values()].filter((v) => v.ownerSub?.S === sub && prefixes.some((pre) => v.pk.S.startsWith(pre))) };
      }
      default:
        throw new Error(`unexpected DynamoDB command ${cmd.constructor.name}`);
    }
  }
}

class FakeKms {
  calls: Array<{ context: Record<string, string>; keyId: string }> = [];
  async send(cmd: any): Promise<any> {
    assert.equal(cmd.constructor.name, 'EncryptCommand', 'the login role may only Encrypt');
    this.calls.push({ context: cmd.input.EncryptionContext, keyId: cmd.input.KeyId });
    return { CiphertextBlob: Buffer.from('fake-ciphertext-not-a-token') };
  }
}

const unsignedJwt = (claims: Record<string, unknown>): string =>
  `${b64u(Buffer.from('{"alg":"none"}'))}.${b64u(Buffer.from(JSON.stringify(claims)))}.fakesig`;

interface World {
  ddb: FakeDdb;
  kms: FakeKms;
  cognito: { claims: Record<string, unknown>; refresh: string | undefined; status: number; calls: URLSearchParams[] };
  logs: string[];
  server: Server;
  base: string;
}

let world: World;
const servers: Server[] = [];
const origLog = console.log;

async function makeWorld(): Promise<World> {
  const ddb = new FakeDdb();
  const kms = new FakeKms();
  const cognito: World['cognito'] = {
    claims: { sub: 'sub-alice', 'custom:profileId': 'profile-alice', email: 'alice@example.invalid', name: 'Alice' },
    refresh: 'fake-refresh-token-0001',
    status: 200,
    calls: [],
  };
  const fakeFetch = (async (url: any, init: any) => {
    assert.ok(String(url).startsWith('https://auth.example.invalid/oauth2/token'), `unexpected fetch ${url}`);
    cognito.calls.push(new URLSearchParams(String(init.body)));
    if (cognito.status !== 200) return new Response('{}', { status: cognito.status });
    return Response.json({
      access_token: 'fake-access-token-0001',
      id_token: unsignedJwt(cognito.claims),
      ...(cognito.refresh ? { refresh_token: cognito.refresh } : {}),
      expires_in: 3600,
    });
  }) as typeof fetch;
  let counter = 0;
  const app = createApp({
    config: {
      table: 'test-table',
      kmsKeyArn: 'arn:aws:kms:us-east-1:000000000000:key/00000000-0000-0000-0000-000000000000',
      cognitoDomain: 'https://auth.example.invalid',
      cognitoClientId: 'placeholderclientid',
      publicBaseUrl: BASE,
      linkTtlDays: 30,
      m2mClientIds: [CLIENT],
    },
    ddb,
    kms,
    fetch: fakeFetch,
    now: () => ddb.nowS * 1000,
    random: (n) => Buffer.alloc(n, ++counter),
  });
  const server = createServer(app);
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  servers.push(server);
  const logs: string[] = [];
  console.log = (...a: unknown[]) => { logs.push(a.map(String).join(' ')); };
  return { ddb, kms, cognito, logs, server, base: `http://127.0.0.1:${(server.address() as any).port}` };
}

beforeEach(async () => { console.log = origLog; world = await makeWorld(); });
after(async () => {
  console.log = origLog;
  await Promise.all(servers.map((s) => new Promise((r) => s.close(r))));
});

const get = (path: string, headers: Record<string, string> = {}) => fetch(world.base + path, { redirect: 'manual', headers });
const post = (path: string, body: string, headers: Record<string, string> = {}) =>
  fetch(world.base + path, { method: 'POST', redirect: 'manual', body, headers: { 'content-type': 'application/x-www-form-urlencoded', ...headers } });
const cookieOf = (res: Response, name: string): string => {
  const hit = res.headers.getSetCookie().map((c) => c.split(';')[0]!).find((c) => c.startsWith(`${name}=`));
  return hit ?? '';
};
const q = (loc: string | null): URLSearchParams => new URL(loc ?? '', 'http://x.invalid').searchParams;

async function startSignin(extra: Record<string, string> = {}) {
  const params = new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: '3000', intent: 'signin', ...extra });
  const res = await get(`/auth/login?${params}`);
  return { res, tx: q(res.headers.get('location')).get('state') ?? '', cookie: cookieOf(res, '__Host-edge_tx') };
}
async function finishSignin(code = 'fake-cognito-code') {
  const { tx, cookie } = await startSignin();
  const cb = await get(`/auth/callback?state=${tx}&code=${code}`, { cookie });
  return { cb, cliCode: q(cb.headers.get('location')).get('cli-code') ?? '' };
}
async function webSession(): Promise<{ cookie: string; csrf: string }> {
  const res = await get('/auth/login?intent=manage');
  const tx = q(res.headers.get('location')).get('state')!;
  const cb = await get(`/auth/callback?state=${tx}&code=fake-code`, { cookie: cookieOf(res, '__Host-edge_tx') });
  assert.equal(cb.status, 302);
  const cookie = cookieOf(cb, '__Host-edge_sess');
  assert.ok(cookie);
  const page = await (await get('/auth/links', { cookie })).text();
  const csrf = /name="csrf" value="([^"]+)"/.exec(page)?.[1];
  assert.ok(csrf, 'the links page carries a CSRF token');
  return { cookie, csrf: csrf! };
}
const sessionItems = (kind: string): Item[] => [...world.ddb.items.values()].filter((v) => v.kind?.S === kind);
const linkItems = (): Item[] => [...world.ddb.items.values()].filter((v) => v.pk.S.startsWith('link#'));
const pendingItems = (): Item[] => [...world.ddb.items.values()].filter((v) => v.pk.S.startsWith('pending#'));

describe('login: sign-in start', () => {
  test('only localhost ports 3000 and 3001 are accepted', async () => {
    assert.equal(redirectBase('3000'), 'http://localhost:3000/actionboard-cli/callback');
    assert.equal(redirectBase('3001'), 'http://localhost:3001/actionboard-cli/callback');
    for (const p of ['80', '3002', '0', '3000.1', '03000', ' 3000', '3000/x', '']) assert.equal(redirectBase(p), undefined, p);
    for (const p of ['3002', '8080', 'evil.example.invalid', '']) {
      const res = await get(`/auth/login?${new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: p, intent: 'signin' })}`);
      assert.equal(res.status, 400, `port ${p}`);
      assert.equal(res.headers.get('location'), null);
    }
  });

  test('the PKCE challenge and plugin state are validated', async () => {
    for (const [c, s] of [['short', STATE], [CHALLENGE, 'x'], ['', STATE], [CHALLENGE + 'A', STATE], [CHALLENGE, 'bad state with spaces']] as const) {
      const res = await get(`/auth/login?${new URLSearchParams({ code_challenge: c, state: s, port: '3000', intent: 'signin' })}`);
      assert.equal(res.status, 400);
    }
    const res = await get(`/auth/login?${new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: '3000', intent: 'nope' })}`);
    assert.equal(res.status, 400);
  });

  test('a valid start redirects to Cognito with PKCE S256 and an opaque state, and sets a Host-prefixed nonce cookie', async () => {
    const { res, tx } = await startSignin();
    assert.equal(res.status, 302);
    const loc = new URL(res.headers.get('location')!);
    assert.equal(loc.origin, 'https://auth.example.invalid');
    assert.equal(loc.pathname, '/oauth2/authorize');
    assert.equal(loc.searchParams.get('code_challenge_method'), 'S256');
    assert.equal(loc.searchParams.get('redirect_uri'), `${BASE}/auth/callback`);
    assert.match(tx, /^[A-Za-z0-9_-]{43}$/);
    assert.notEqual(loc.searchParams.get('code_challenge'), CHALLENGE, 'Cognito gets the page verifier challenge, not the plugin one');
    const cookie = res.headers.getSetCookie()[0]!;
    assert.match(cookie, /^__Host-edge_tx=/);
    assert.match(cookie, /Secure/);
    assert.match(cookie, /HttpOnly/);
    assert.match(cookie, /SameSite=Lax/);
    assert.match(cookie, /Path=\//);
    assert.ok(!/Domain=/i.test(cookie));
  });

  test('responses carry no-store and a restrictive content security policy', async () => {
    const res = await get('/auth/nope');
    assert.equal(res.status, 404);
    assert.equal(res.headers.get('cache-control'), 'no-store');
    assert.match(res.headers.get('content-security-policy') ?? '', /default-src 'none'/);
    assert.match(res.headers.get('content-security-policy') ?? '', /frame-ancestors 'none'/);
    assert.equal(res.headers.get('x-content-type-options'), 'nosniff');
  });
});

describe('login: callback and exchange', () => {
  test('the callback redirects to the plugin with a single-use code, never with a token', async () => {
    const { cb, cliCode } = await finishSignin();
    assert.equal(cb.status, 302);
    const loc = new URL(cb.headers.get('location')!);
    assert.equal(loc.origin + loc.pathname, 'http://localhost:3000/actionboard-cli/callback');
    assert.equal(loc.searchParams.get('state'), STATE);
    assert.equal(loc.searchParams.get('nonce'), STATE);
    assert.match(cliCode, /^[A-Za-z0-9_-]{43}$/);
    const url = cb.headers.get('location')!;
    assert.ok(!/fake-access|fake-refresh|eyJ|id_token|access_token/.test(url), 'no token in the redirect URL');
    assert.equal(world.cognito.calls.length, 0, 'sign-in does not hit Cognito until the plugin redeems the code');
    assert.ok(cb.headers.getSetCookie().every((c) => !/fake-access|fake-refresh|eyJ/.test(c)));
  });

  test('a callback without the nonce cookie, or with the wrong one, is refused', async () => {
    const a = await startSignin();
    assert.equal((await get(`/auth/callback?state=${a.tx}&code=c`)).status, 400);
    const b = await startSignin();
    assert.equal((await get(`/auth/callback?state=${b.tx}&code=c`, { cookie: '__Host-edge_tx=wrong' })).status, 400);
  });

  test('the transaction is single use', async () => {
    const { tx, cookie } = await startSignin();
    assert.equal((await get(`/auth/callback?state=${tx}&code=c`, { cookie })).status, 302);
    assert.equal((await get(`/auth/callback?state=${tx}&code=c`, { cookie })).status, 400);
  });

  test('an unknown or malformed state is refused', async () => {
    assert.equal((await get('/auth/callback?state=nope&code=c')).status, 400);
    assert.equal((await get(`/auth/callback?state=${'A'.repeat(43)}&code=c`)).status, 400);
  });

  test('a Cognito error on the callback goes back to the plugin as error=login_failed', async () => {
    const { tx, cookie } = await startSignin();
    const cb = await get(`/auth/callback?state=${tx}&error=access_denied`, { cookie });
    assert.equal(cb.status, 302);
    const l = new URL(cb.headers.get('location')!);
    assert.equal(l.origin + l.pathname, 'http://localhost:3000/actionboard-cli/callback');
    assert.equal(l.searchParams.get('error'), 'login_failed');
    assert.equal(l.searchParams.get('cli-code'), null);
  });

  test('/auth/exchange redeems the code with the right verifier and returns the plugin shape', async () => {
    const { cliCode } = await finishSignin();
    const res = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), { 'content-type': 'application/json' });
    assert.equal(res.status, 200);
    const body: any = await res.json();
    assert.equal(body.success, true);
    assert.deepEqual(Object.keys(body.data.tokens).sort(), ['accessToken', 'expiresIn', 'idToken', 'refreshToken']);
    assert.equal(body.data.tokens.accessToken, 'fake-access-token-0001');
    assert.equal(body.data.tokens.refreshToken, 'fake-refresh-token-0001');
    assert.equal(body.data.tokens.expiresIn, 3600);
    assert.equal(body.data.user.profileId, 'profile-alice');
    assert.equal(body.data.user.userId, 'sub-alice');
    assert.equal(world.cognito.calls.length, 1);
    const call = world.cognito.calls[0]!;
    assert.equal(call.get('grant_type'), 'authorization_code');
    assert.equal(call.get('code'), 'fake-cognito-code');
    assert.equal(call.get('redirect_uri'), `${BASE}/auth/callback`);
    assert.match(call.get('code_verifier')!, /^[A-Za-z0-9_-]{43,}$/);
    assert.equal(res.headers.get('cache-control'), 'no-store');
  });

  test('the code is single use', async () => {
    const { cliCode } = await finishSignin();
    const body = JSON.stringify({ code: cliCode, verifier: VERIFIER });
    const h = { 'content-type': 'application/json' };
    assert.equal((await post('/auth/exchange', body, h)).status, 200);
    assert.equal((await post('/auth/exchange', body, h)).status, 400);
  });

  test('a wrong verifier is refused and still consumes the code', async () => {
    const { cliCode } = await finishSignin();
    const h = { 'content-type': 'application/json' };
    const wrong = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: 'w'.repeat(43) }), h);
    assert.equal(wrong.status, 400);
    assert.equal(world.cognito.calls.length, 0, 'Cognito is never called for a wrong verifier');
    const right = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), h);
    assert.equal(right.status, 400, 'the code was burned by the wrong attempt');
    assert.equal(sessionItems('code').length, 0);
  });

  test('an expired code is refused', async () => {
    const { cliCode } = await finishSignin();
    world.ddb.nowS += 121;
    const res = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), { 'content-type': 'application/json' });
    assert.equal(res.status, 400);
  });

  test('malformed exchange bodies are refused', async () => {
    const h = { 'content-type': 'application/json' };
    for (const b of ['not json', '{}', JSON.stringify({ code: 1, verifier: VERIFIER }), JSON.stringify({ code: 'x'.repeat(43), verifier: 'short' }), JSON.stringify([])]) {
      const res = await post('/auth/exchange', b, h);
      assert.ok([400, 413].includes(res.status), b);
      const j: any = await res.json();
      assert.equal(j.success, false);
    }
    assert.equal((await post('/auth/exchange', 'x'.repeat(10_000), h)).status, 413);
  });

  test('an account with no profile gets 403 and no tokens', async () => {
    world.cognito.claims = { sub: 'sub-x', email: 'x@example.invalid' };
    const { cliCode } = await finishSignin();
    const res = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), { 'content-type': 'application/json' });
    assert.equal(res.status, 403);
    assert.ok(!(await res.text()).includes('fake-access'));
  });

  test('a rejected Cognito code gives 401 and no tokens', async () => {
    const { cliCode } = await finishSignin();
    world.cognito.status = 400;
    const res = await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), { 'content-type': 'application/json' });
    assert.equal(res.status, 401);
  });

  test('GET on /auth/exchange and unknown routes are 404', async () => {
    assert.equal((await get('/auth/exchange')).status, 404);
    assert.equal((await get('/auth/other')).status, 404);
    assert.equal((await post('/auth/login', '')).status, 404);
  });
});

describe('login: links', () => {
  test('the links page needs a session', async () => {
    const res = await get('/auth/links');
    assert.equal(res.status, 302);
    assert.equal(res.headers.get('location'), '/auth/login?intent=manage');
    assert.equal((await post('/auth/links/add', `csrf=x&caller=${ROLE}`)).status, 401);
    assert.equal((await post('/auth/links/revoke', 'csrf=x&pk=link#x')).status, 401);
  });

  test('the web session lasts 15 minutes or less', async () => {
    const { cookie } = await webSession();
    assert.equal(sessionItems('web').length, 1);
    const item = sessionItems('web')[0]!;
    assert.ok(Number(item.expiresAt.N) - world.ddb.nowS <= 900);
    world.ddb.nowS += 901;
    const res = await get('/auth/links', { cookie });
    assert.equal(res.status, 302, 'an expired session is sent to sign in again');
  });

  test('the session cookie is HttpOnly, Secure, SameSite and Host-prefixed', async () => {
    const res = await get('/auth/login?intent=manage');
    const tx = q(res.headers.get('location')).get('state')!;
    const cb = await get(`/auth/callback?state=${tx}&code=c`, { cookie: cookieOf(res, '__Host-edge_tx') });
    const sess = cb.headers.getSetCookie().find((c) => c.startsWith('__Host-edge_sess='))!;
    assert.match(sess, /HttpOnly/);
    assert.match(sess, /Secure/);
    assert.match(sess, /SameSite=Lax/);
    assert.match(sess, /Max-Age=900/);
  });

  test('POST /auth/links/add needs the CSRF token', async () => {
    const { cookie } = await webSession();
    const none = await post('/auth/links/add', `caller=${encodeURIComponent(ROLE)}`, { cookie });
    assert.equal(none.status, 403);
    const wrong = await post('/auth/links/add', `csrf=nope&caller=${encodeURIComponent(ROLE)}`, { cookie });
    assert.equal(wrong.status, 403);
    assert.equal(linkItems().length, 0);
  });

  test('POST /auth/links/add and /revoke refuse a foreign Origin', async () => {
    const { cookie, csrf } = await webSession();
    const add = await post('/auth/links/add', `csrf=${csrf}&caller=${encodeURIComponent(ROLE)}`, { cookie, origin: 'https://evil.example.invalid' });
    assert.equal(add.status, 403);
    const rev = await post('/auth/links/revoke', `csrf=${csrf}&pk=link%23x`, { cookie, origin: 'https://evil.example.invalid' });
    assert.equal(rev.status, 403);
    const ok = await post('/auth/links/add', `csrf=${csrf}&caller=${encodeURIComponent(ROLE)}`, { cookie, origin: BASE });
    assert.equal(ok.status, 302);
  });

  test('/auth/links/add rejects callers that are neither a role ARN nor an app client ID', async () => {
    const { cookie, csrf } = await webSession();
    for (const c of ['', 'not an arn', 'arn:aws:iam::000000000000:user/bob', 'arn:aws:iam::123:role/x', 'UPPERCASECLIENTID0123456789', 'short']) {
      const res = await post('/auth/links/add', `csrf=${csrf}&caller=${encodeURIComponent(c)}`, { cookie });
      assert.equal(res.status, 400, c);
    }
  });

  async function addLink(caller: string, sess: { cookie: string; csrf: string }, claims?: Record<string, unknown>) {
    const start = await post('/auth/links/add', `csrf=${sess.csrf}&caller=${encodeURIComponent(caller)}`, { cookie: sess.cookie });
    assert.equal(start.status, 302);
    assert.equal(new URL(start.headers.get('location')!).origin, 'https://auth.example.invalid', 'a fresh hosted login is required');
    assert.match(start.headers.get('content-security-policy') ?? '', /form-action 'self' https:\/\/auth\.example\.invalid/);
    const tx = q(start.headers.get('location')).get('state')!;
    if (claims) world.cognito.claims = claims;
    return get(`/auth/callback?state=${tx}&code=fake-code`, { cookie: cookieOf(start, '__Host-edge_tx') });
  }
  const codeOf = async (res: Response): Promise<string> => /<code>([A-Z2-7]{32})<\/code>/.exec(await res.text())?.[1] ?? '';

  test('plugin-initiated intent=link is refused and never reaches Cognito (regression for S1)', async () => {
    const params = new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: '3000', intent: 'link', caller: ROLE });
    const res = await get(`/auth/login?${params}`);
    assert.equal(res.status, 400);
    assert.equal(res.headers.get('location'), null);
    assert.equal(world.ddb.items.size, 0, 'no transaction is even started');
  });

  test('the add-link login ends in a pending item and a one-time code, never in a link item', async () => {
    const sess = await webSession();
    const cb = await addLink(ROLE, sess);
    assert.equal(cb.status, 200);
    const code = await codeOf(cb.clone());
    assert.match(code, /^[A-Z2-7]{32}$/, '20 random bytes as base32');
    assert.equal(linkItems().length, 0, 'the link is not active until the caller confirms it');
    assert.equal(pendingItems().length, 1);
    const item = pendingItems()[0]!;
    assert.equal(item.pk.S, `pending#${createHash('sha256').update(code).digest('hex')}`, 'keyed by the hash of the code, never the code');
    assert.equal(item.callerPk.S, `link#iam-role#${ROLE}`);
    assert.equal(item.profileId.S, 'profile-alice');
    assert.equal(item.ownerSub.S, 'sub-alice');
    assert.equal(Number(item.createdAt.N), world.ddb.nowS);
    assert.equal(Number(item.expiresAt.N), world.ddb.nowS + 900);
    assert.deepEqual(world.kms.calls[0]!.context, { profileId: 'profile-alice', pk: `link#iam-role#${ROLE}` });
    assert.equal(world.kms.calls.length, 1);
    assert.equal(Buffer.from(item.refreshTokenCiphertext.S, 'base64').toString(), 'fake-ciphertext-not-a-token');
    const stored = JSON.stringify(item);
    assert.ok(!stored.includes(code), 'the code is not stored in plain text');
    assert.ok(!stored.includes('fake-refresh-token'), 'the refresh token is only stored encrypted');
    assert.equal(cb.headers.get('cache-control'), 'no-store');
  });

  test('the code is shown once: not in any URL, cookie, log line or later page', async () => {
    const sess = await webSession();
    const cb = await addLink(ROLE, sess);
    const code = await codeOf(cb.clone());
    assert.ok(code);
    assert.ok(!(cb.headers.get('location') ?? '').includes(code));
    assert.ok(cb.headers.getSetCookie().every((c) => !c.includes(code)));
    const later = [
      await (await get('/auth/links', { cookie: sess.cookie })).text(),
      await (await get(`/auth/links?linked=1`, { cookie: sess.cookie })).text(),
    ];
    for (const page of later) assert.ok(!page.includes(code), 'a later page does not repeat the code');
    assert.ok(world.logs.every((l) => !l.includes(code)), 'the code is never logged');
    const hash = createHash('sha256').update(code).digest('hex');
    assert.ok(world.logs.every((l) => !l.includes(hash)), 'nor its hash (the owner cancel form legitimately carries the pending key)');
  });

  test('an app client ID outside EDGE_AUTH_M2M_CLIENT_IDS is refused, and a listed one is accepted', async () => {
    const sess = await webSession();
    const unlisted = 'zzzzzzzzzz9999999999yyyy';
    assert.ok(validCaller(unlisted), 'well-formed, so only the allow-list refuses it');
    const res = await post('/auth/links/add', `csrf=${sess.csrf}&caller=${unlisted}`, { cookie: sess.cookie });
    assert.equal(res.status, 400);
    assert.equal(res.headers.get('location'), null);
    assert.equal(world.kms.calls.length, 0);
    const cb = await addLink(CLIENT, sess);
    assert.equal(cb.status, 200);
    assert.equal(pendingItems()[0]!.callerPk.S, `link#oauth-client#${CLIENT}`);
  });

  test('role ARNs are accepted without an allow-list, and a path is dropped from the pending caller key', async () => {
    assert.equal(normalizeCaller(PATHED_ROLE), ROLE);
    assert.equal(normalizeCaller('arn:aws:iam::000000000000:role/a/b/c/name'), 'arn:aws:iam::000000000000:role/name');
    assert.equal(normalizeCaller(ROLE), ROLE);
    assert.equal(normalizeCaller(CLIENT), CLIENT);
    const sess = await webSession();
    await addLink(PATHED_ROLE, sess);
    assert.equal(pendingItems()[0]!.callerPk.S, `link#iam-role#${ROLE}`);
    assert.equal(world.kms.calls[0]!.context.pk, `link#iam-role#${ROLE}`);
  });

  test('a different account finishing the login is refused and nothing is stored or encrypted', async () => {
    const sess = await webSession();
    const cb = await addLink(ROLE, sess, { sub: 'sub-mallory', 'custom:profileId': 'profile-mallory' });
    assert.equal(cb.headers.get('location'), '/auth/links?error=link_failed');
    assert.equal(pendingItems().length, 0);
    assert.equal(linkItems().length, 0);
    assert.equal(world.kms.calls.length, 0);
  });

  test('no refresh token from Cognito means no pending link and no code', async () => {
    world.cognito.refresh = undefined;
    const sess = await webSession();
    const cb = await addLink(ROLE, sess);
    assert.equal(cb.headers.get('location'), '/auth/links?error=link_failed');
    assert.equal(pendingItems().length, 0);
  });

  test('caller validation helpers', () => {
    assert.ok(validCaller(ROLE));
    assert.ok(validCaller(PATHED_ROLE));
    assert.ok(validCaller(CLIENT));
    for (const c of ['', 'x', 'arn:aws:iam::000000000000:role/', 'arn:aws:iam::000000000000:role/bad name', `${CLIENT}!`]) assert.ok(!validCaller(c), c);
  });

  test('pending links are listed with their expiry and hide expired ones', async () => {
    const sess = await webSession();
    await addLink(ROLE, sess);
    const html = await (await get('/auth/links', { cookie: sess.cookie })).text();
    assert.ok(html.includes('Pending links'));
    assert.ok(html.includes('test-caller-role'));
    assert.ok(html.includes('/auth/links/cancel'));
    assert.ok(!html.includes('fake-ciphertext'));
    world.ddb.nowS += 901;
    const later = await (await get('/auth/links', { cookie: (await webSessionAgain()) })).text();
    assert.ok(later.includes('No pending links'));
  });

  async function webSessionAgain(): Promise<string> { return (await webSession()).cookie; }

  test('cancel deletes only the owner own pending link and needs the CSRF token and a pending key', async () => {
    const alice = await webSession();
    await addLink(ROLE, alice);
    const pk = pendingItems()[0]!.pk.S as string;
    const body = (csrf: string, key = pk): string => `csrf=${csrf}&pk=${encodeURIComponent(key)}`;
    assert.equal((await post('/auth/links/cancel', body('wrong'), { cookie: alice.cookie })).status, 403);
    assert.equal((await post('/auth/links/cancel', `pk=${encodeURIComponent(pk)}`, { cookie: alice.cookie })).status, 403);
    assert.equal((await post('/auth/links/cancel', body(alice.csrf), { cookie: alice.cookie, origin: 'https://evil.example.invalid' })).status, 403);
    assert.equal((await post('/auth/links/cancel', body(alice.csrf), { cookie: undefined as unknown as string })).status, 401);
    assert.equal(pendingItems().length, 1);
    for (const key of ['link#iam-role#x', 'session#abc', 'proof#abc']) {
      assert.equal((await post('/auth/links/cancel', body(alice.csrf, key), { cookie: alice.cookie })).status, 400, key);
    }
    world.cognito.claims = { sub: 'sub-bob', 'custom:profileId': 'profile-bob' };
    const bob = await webSession();
    assert.equal((await post('/auth/links/cancel', body(bob.csrf), { cookie: bob.cookie })).status, 404, 'another user cannot cancel it');
    assert.equal(pendingItems().length, 1);
    const ok = await post('/auth/links/cancel', body(alice.csrf), { cookie: alice.cookie });
    assert.equal(ok.status, 302);
    assert.equal(pendingItems().length, 0);
  });

  function seedLink(owner = 'sub-alice'): string {
    const pk = `link#iam-role#${ROLE}`;
    world.ddb.items.set(pk, { pk: { S: pk }, ownerSub: { S: owner }, profileId: { S: 'profile-alice' }, expiresAt: { N: String(world.ddb.nowS + 5000) } });
    return pk;
  }

  test('revoke deletes only the signed-in user own link, with CSRF', async () => {
    const alice = await webSession();
    const pk = seedLink();
    world.cognito.claims = { sub: 'sub-bob', 'custom:profileId': 'profile-bob' };
    const bob = await webSession();
    assert.equal((await post('/auth/links/revoke', `csrf=${bob.csrf}&pk=${encodeURIComponent(pk)}`, { cookie: bob.cookie })).status, 404);
    assert.equal(linkItems().length, 1);
    assert.equal((await post('/auth/links/revoke', `csrf=wrong&pk=${encodeURIComponent(pk)}`, { cookie: alice.cookie })).status, 403);
    assert.equal(linkItems().length, 1);
    assert.equal((await post('/auth/links/revoke', `csrf=${alice.csrf}&pk=${encodeURIComponent(pk)}`, { cookie: alice.cookie })).status, 302);
    assert.equal(linkItems().length, 0);
  });

  test('revoke refuses keys that are not links, such as session, proof or pending items', async () => {
    const sess = await webSession();
    for (const pk of ['session#abc', 'proof#abc', 'pending#abc', 'x']) {
      assert.equal((await post('/auth/links/revoke', `csrf=${sess.csrf}&pk=${encodeURIComponent(pk)}`, { cookie: sess.cookie })).status, 400, pk);
    }
    assert.equal(sessionItems('web').length, 1, 'the web session survived');
  });

  test('the links page lists only the owner links and escapes output', async () => {
    const sess = await webSession();
    seedLink();
    world.ddb.items.set('link#iam-role#arn:aws:iam::000000000000:role/other', {
      pk: { S: 'link#iam-role#arn:aws:iam::000000000000:role/other' }, ownerSub: { S: 'sub-someone-else' }, expiresAt: { N: String(world.ddb.nowS + 5) },
    });
    const html = await (await get('/auth/links', { cookie: sess.cookie })).text();
    assert.ok(html.includes('test-caller-role'));
    assert.ok(!html.includes('role/other'));
    const withError = await (await get('/auth/links?error=%3Cscript%3Ealert(1)%3C/script%3E', { cookie: sess.cookie })).text();
    assert.ok(!withError.includes('<script>'));
  });
});

describe('login: log lines are aligned with the backend', () => {
  test('each request logs msg, requestId, route, decision, reason, status and latencyMs, and nothing else', async () => {
    await get('/auth/nope', { 'lambda-web-request-id': 'req-9' });
    const line = JSON.parse(world.logs.at(-1)!);
    assert.deepEqual(Object.keys(line).sort(), ['decision', 'latencyMs', 'msg', 'reason', 'requestId', 'route', 'status']);
    assert.equal(line.msg, 'request');
    assert.equal(line.requestId, 'req-9');
    assert.equal(line.route, '/auth/nope');
    assert.equal(line.decision, 'deny');
    assert.equal(line.status, 404);
    assert.equal(typeof line.latencyMs, 'number');
    await get(`/auth/login?${new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: '3000', intent: 'signin' })}`);
    assert.equal(JSON.parse(world.logs.at(-1)!).decision, 'allow');
  });
});

describe('login: secrets never reach URLs, cookies or logs', () => {
  test('a full sign-in, link and revoke leaves no token in any redirect, cookie, page or log line', async () => {
    const seen: string[] = [];
    const collect = (res: Response): Response => {
      seen.push(res.headers.get('location') ?? '', ...res.headers.getSetCookie());
      return res;
    };
    const h = { 'content-type': 'application/json' };
    const { cliCode, cb } = await finishSignin();
    collect(cb);
    collect(await post('/auth/exchange', JSON.stringify({ code: cliCode, verifier: VERIFIER }), h));
    const sess = await webSession();
    const start = collect(await post('/auth/links/add', `csrf=${sess.csrf}&caller=${encodeURIComponent(ROLE)}`, { cookie: sess.cookie }));
    const tx = q(start.headers.get('location')).get('state')!;
    collect(await get(`/auth/callback?state=${tx}&code=fake-code`, { cookie: cookieOf(start, '__Host-edge_tx') }));
    seen.push(await (await get('/auth/links', { cookie: sess.cookie })).text());
    collect(await post('/auth/links/revoke', `csrf=${sess.csrf}&pk=${encodeURIComponent(`link#iam-role#${ROLE}`)}`, { cookie: sess.cookie }));
    // a failing case, to exercise the error logging
    world.cognito.status = 500;
    collect(await post('/auth/exchange', JSON.stringify({ code: 'x'.repeat(43), verifier: VERIFIER }), h));

    const tokenLike = /fake-access-token|fake-refresh-token|fake-ciphertext|fake-cognito-code|eyJ[A-Za-z0-9_-]{10,}|refresh_token|access_token|id_token|Bearer\s/;
    for (const s of seen) assert.ok(!tokenLike.test(s), `token-like content in a URL, cookie or page: ${s.slice(0, 60)}`);
    assert.ok(world.logs.length > 0, 'the handler logs events');
    for (const line of world.logs) {
      assert.ok(!tokenLike.test(line), `token-like content in log line: ${line}`);
      assert.ok(!line.includes(VERIFIER) && !line.includes(CHALLENGE));
      JSON.parse(line); // structured
    }
  });

  test('an unexpected error returns a generic message and logs only the error name', async () => {
    world.ddb.send = async () => { throw Object.assign(new Error('boom fake-refresh-token-0001'), { name: 'SomeAwsError' }); };
    const res = await get(`/auth/login?${new URLSearchParams({ code_challenge: CHALLENGE, state: STATE, port: '3000', intent: 'signin' })}`);
    assert.equal(res.status, 500);
    const text = await res.text();
    assert.ok(!text.includes('boom') && !text.includes('fake-refresh'));
    assert.ok(world.logs.some((l) => l.includes('SomeAwsError')));
    assert.ok(world.logs.every((l) => !l.includes('fake-refresh')));
  });
});
