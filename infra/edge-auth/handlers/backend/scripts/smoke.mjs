// In-process smoke run (not a test): node scripts/smoke.mjs <path to compiled app.js>
// Mocks DynamoDB, KMS, STS, the presigner, the JWT verifiers and fetch (Cognito, AppSync, STS endpoint).
import { createServer } from "node:http";
import { randomBytes, createHash } from "node:crypto";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";

const appPath = process.argv[2];
if (!appPath) { console.error("usage: node smoke.mjs <compiled app.js>"); process.exit(2); }
const { createApp } = await import(pathToFileURL(resolve(appPath)).href);

const ROLE = "arn:aws:iam::111122223333:role/agent-role";
const items = new Map([
  [`link#iam-role#${ROLE}`, { profileId: "prof1", expiresAt: Math.floor(Date.now() / 1000) + 3600 }],
  ["link#oauth-client#m2mclient", { profileId: "prof2", expiresAt: Math.floor(Date.now() / 1000) + 3600 }],
]);
const nonce = () => randomBytes(16).toString("hex");
const sha = (x) => createHash("sha256").update(x).digest("hex");
const rawItems = new Map();
let proofWrites = 0;
const logs = [];
const secrets = [];
const tok = (label) => { const t = `${label}-${randomBytes(12).toString("hex")}`; secrets.push(t); return t; };
const MAIN = tok("mainaccess"), POD = tok("podidtoken"), REFRESHED = tok("refreshedaccess"), PODEX = tok("podexchanged");
const REFRESH_PLAIN = tok("refreshplain");
const appsyncSeen = [];
const assumed = [];
const txn = [];

const deps = {
  config: {
    table: "t", kmsKeyArn: "arn:aws:kms:us-east-1:111122223333:key/k", cognitoDomain: "auth.example.test", cognitoClientId: "cid",
    userPoolId: "us-east-1_x", m2mClientIds: ["m2mclient"], appsyncUrl: "https://appsync.example.test/graphql",
    presignRoleArn: "arn:aws:iam::111122223333:role/presign", podBucketPattern: "pod-*", stsRegions: ["us-east-1"], s3KeyPrefixes: ["PremiumBoardKB/"],
    linkTtlDays: 30, publicBaseUrl: "",
  },
  ddb: { async send(cmd) {
    const n = cmd.constructor.name, i = cmd.input;
    if (n === "TransactWriteItemsCommand") {
      const [put, del] = i.TransactItems;
      const cur = items.get(put.Put.Item.pk.S);
      const ownerOk = !cur || cur.ownerSub === i.TransactItems[0].Put.ExpressionAttributeValues[":o"].S || cur.expiresAt < Math.floor(Date.now() / 1000);
      const pendOk = rawItems.has(del.Delete.Key.pk.S);
      if (!ownerOk || !pendOk) { const e = new Error("x"); e.name = "TransactionCanceledException"; e.CancellationReasons = [{ Code: ownerOk ? "None" : "ConditionalCheckFailed" }, { Code: pendOk ? "None" : "ConditionalCheckFailed" }]; throw e; }
      const it2 = put.Put.Item; items.set(it2.pk.S, { profileId: it2.profileId.S, ownerSub: it2.ownerSub.S, expiresAt: Number(it2.expiresAt.N) });
      rawItems.delete(del.Delete.Key.pk.S); txn.push(put.Put); return {};
    }
    if (n === "GetItemCommand" && i.Key.pk.S.startsWith("pending#")) { const r = rawItems.get(i.Key.pk.S); return r ? { Item: r } : {}; }
    if (n === "GetItemCommand") {
      const it = items.get(i.Key.pk.S);
      return it ? { Item: { pk: { S: i.Key.pk.S }, profileId: { S: it.profileId }, refreshTokenCiphertext: { S: Buffer.from("ct").toString("base64") }, expiresAt: { N: String(it.expiresAt) } } } : {};
    }
    if (n === "PutItemCommand") {
      if (items.has(i.Item.pk.S)) { const e = new Error("x"); e.name = "ConditionalCheckFailedException"; throw e; }
      items.set(i.Item.pk.S, {}); proofWrites++; return {};
    }
    throw new Error("unexpected ddb " + n);
  } },
  kms: { async send(cmd) {
    if (cmd.input.EncryptionContext?.pk === undefined) throw new Error("no context");
    return { Plaintext: Buffer.from(REFRESH_PLAIN) };
  } },
  sts: { async send(cmd) {
    const i = cmd.input;
    assumed.push(i);
    if (i.DurationSeconds < 900 || i.Tags[0].Key !== "profileId") throw new Error("bad assume");
    return { Credentials: { AccessKeyId: "ASIAEXAMPLE", SecretAccessKey: "s", SessionToken: "t" } };
  } },
  presign: async (_c, r) => `https://${r.bucket}.s3.${r.region}.example.test/${r.key}?X=1`,
  verifiers: {
    main: async (t) => { if (t !== MAIN) throw new Error("no"); return { sub: "u1", client_id: "cid" }; },
    m2m: async (t) => { if (t.startsWith("m2m-ok")) return { client_id: "m2mclient" }; if (t.startsWith("m2m-other")) return { client_id: "other" }; throw new Error("no"); },
  },
  fetch: async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith("https://auth.example.test/oauth2/token"))
      return Response.json({ access_token: REFRESHED, expires_in: 3600 });
    if (u.startsWith("https://sts.us-east-1.amazonaws.com/")) {
      if (init.headers["x-edge-audience"] === undefined || !/^[0-9a-f]{32}$/.test(init.headers["x-edge-nonce"] ?? "")) return new Response("no", { status: 403 });
      if (u.includes("X-Amz-Signature=" + "0".repeat(64))) return new Response("no", { status: 403 });
      const role = u.includes("AKIDNEWROLE") ? "new-role" : "agent-role";
      return Response.json({ GetCallerIdentityResponse: { GetCallerIdentityResult: { Arn: `arn:aws:sts::111122223333:assumed-role/${role}/sess` } } });
    }
    if (u.startsWith("https://appsync.example.test/")) {
      const b = JSON.parse(init.body);
      appsyncSeen.push({ auth: init.headers.authorization, edge: init.headers["x-edge-auth"], q: b.query.slice(0, 40) });
      if (b.query.includes("createExchangeCode")) return Response.json({ data: { pods_createExchangeCode: { data: { code: "c1" } } } });
      if (b.query.includes("consumeExchangeCode")) return Response.json({ data: { pods_consumeExchangeCode: { data: { idToken: PODEX, expiresIn: 3600 } } } });
      if (b.query.includes("pods_getMyPods") && b.query.includes("bucketName")) return Response.json({ data: { pods_getMyPods: { data: [{ podId: "p", bucketName: "pod-abc" }] } } });
      return Response.json({ data: { ok: true } });
    }
    throw new Error("unexpected fetch");
  },
  now: () => Date.now(),
  log: (e) => logs.push(JSON.stringify(e)),
};

const server = createServer(createApp(deps));
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const host = `127.0.0.1:${server.address().port}`;
const base = `http://${host}`;

const stamp = () => new Date().toISOString().replace(/[-:]|\.\d{3}/g, "");
const proof = (opts = {}) => {
  const q = new URLSearchParams({
    Action: "GetCallerIdentity", Version: "2011-06-15", "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
    "X-Amz-Credential": `${opts.ak ?? "AKIDEXAMPLE"}/20261205/us-east-1/sts/aws4_request`, "X-Amz-Date": opts.date ?? stamp(),
    "X-Amz-Expires": "60", "X-Amz-SignedHeaders": opts.signed ?? "host;x-edge-audience;x-edge-nonce", "X-Amz-Signature": opts.sig ?? randomBytes(32).toString("hex"),
  });
  return `https://${opts.host ?? "sts.us-east-1.amazonaws.com"}/?${q}`;
};
const PODS = "query Pods_getMyPods { pods_getMyPods { success } }";
const BOARDS = "query Boards_getMyBoards { boards_getMyBoards { success } }";
const post = (path, body, headers) => fetch(base + path, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) });

let failed = 0;
const check = async (name, promise, want) => {
  const r = await promise;
  const ok = r.status === want;
  if (!ok) failed++;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}: ${r.status} (want ${want})`);
  return r;
};

// cognito: allowed, then denied
await check("cognito allow main op", post("/graphql", { query: PODS }, { authorization: `Bearer ${MAIN}`, "x-edge-auth": `Bearer ${MAIN}` }), 200);
await check("cognito allow pod op", post("/graphql", { query: BOARDS }, { authorization: `Bearer ${POD}0123456789`, "x-edge-auth": `Bearer ${MAIN}` }), 200);
await check("cognito deny forged main token", post("/graphql", { query: PODS }, { authorization: `Bearer ${POD}0123456789`, "x-edge-auth": `Bearer forged-token-0123456789` }), 403);
// iam: allowed, replay denied, wrong audience, bad sts host, stale
const p1 = proof();
await check("iam allow pod op", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": p1, "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 200);
await check("iam deny replayed proof", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": p1, "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
await check("iam deny wrong audience", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof(), "x-edge-audience": "other.example.test", "x-edge-pod-id": "pod-1" }), 403);
await check("iam deny non-STS host", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof({ host: "evil.example.test" }), "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
await check("iam deny stale proof", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof({ date: "20200101T000000Z" }), "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
// agentcore-jwt
await check("jwt allow pod op", post("/graphql", { query: BOARDS }, { authorization: "Bearer m2m-ok-0123456789", "x-edge-pod-id": "pod-2" }), 200);
await check("jwt deny unlinked client", post("/graphql", { query: BOARDS }, { authorization: "Bearer m2m-other-0123456789", "x-edge-pod-id": "pod-2" }), 403);
// anonymous sign-in and deny
await check("anon allow sign-in op", post("/graphql", { query: "mutation Auth_login($i: X!) { auth_login(input: $i) { success } }" }, {}), 200);
await check("anon deny app op", post("/graphql", { query: BOARDS }, {}), 403);
// s3 sign
const sign = (key, bucket = "pod-abc", proofv = proof()) => post("/s3/sign", { bucket, key, method: "PUT", expiresIn: 900, region: "us-east-1" }, { "x-edge-caller-proof": proofv, "x-edge-audience": host, "x-edge-nonce": nonce() });
const GOOD = "PremiumBoardKB/Boards/Investor+Boards/board1/files/1-a.txt";
await check("s3 allow real-layout key in profile pod bucket", sign(GOOD), 200);
const pol = JSON.parse(assumed.at(-1).Policy);
if (pol.Statement.length !== 1 || pol.Statement[0].Action !== "s3:PutObject" || pol.Statement[0].Resource !== `arn:aws:s3:::pod-abc/${GOOD}` || assumed.at(-1).DurationSeconds < 900 + 0) { failed++; console.log("FAIL session policy"); } else console.log("PASS session policy names only the object ARN and PutObject");
await check("s3 deny bucket of a pod the profile lacks", sign(GOOD, "pod-zzz"), 403);
await check("s3 deny key outside allowed prefixes", sign("prof1/board/files/a.txt"), 403);
await check("s3 deny dot segments", sign("PremiumBoardKB/../x/a"), 403);
await check("s3 deny bucket outside pattern", sign(GOOD, "other-bucket"), 403);
// S3: proof must sign x-edge-nonce; STS verification precedes the replay write (S5)
await check("iam deny proof without nonce in signed headers", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof({ signed: "host;x-edge-audience" }), "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
await check("iam deny missing nonce header", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof(), "x-edge-audience": host, "x-edge-pod-id": "pod-1" }), 403);
const before = proofWrites;
await check("iam deny proof STS rejects", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof({ sig: "0".repeat(64) }), "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
if (proofWrites !== before) { failed++; console.log("FAIL S5: replay write happened for a proof STS rejected"); } else console.log("PASS S5: no replay write for a rejected proof");
// S4 glob, S8 key characters
await check("s3 deny bucket not anchored by glob", sign(GOOD, "xpod-abc"), 403);
await check("s3 deny * in key", sign("PremiumBoardKB/*/a"), 403);
await check("s3 deny ? in key", sign("PremiumBoardKB/a?b"), 403);
await check("s3 deny $ in key", sign("PremiumBoardKB/${aws:username}/a"), 403);
// I7 link confirmation
const NEWPK = "link#iam-role#arn:aws:iam::111122223333:role/new-role";
const mkCode = () => { const A = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"; return Array.from(randomBytes(32), (b) => A[b % 32]).join(""); };
const addPending = (code, o = {}) => rawItems.set(`pending#${sha(code)}`, { pk: { S: `pending#${sha(code)}` }, callerPk: { S: o.callerPk ?? NEWPK }, profileId: { S: "prof7" }, ownerSub: { S: o.owner ?? "owner1" }, refreshTokenCiphertext: { S: "Y3Q=" }, createdAt: { S: "2026-12-05T00:00:00Z" }, expiresAt: { N: String(Math.floor(Date.now() / 1000) + (o.ttl ?? 900)) } });
const confirm = (code, ak = "AKIDNEWROLE") => post("/links/confirm", { code }, { "x-edge-caller-proof": proof({ ak }), "x-edge-audience": host, "x-edge-nonce": nonce() });
await check("unlinked caller denied on /graphql", post("/graphql", { query: BOARDS }, { "x-edge-caller-proof": proof({ ak: "AKIDNEWROLE" }), "x-edge-audience": host, "x-edge-nonce": nonce(), "x-edge-pod-id": "pod-1" }), 403);
const c1 = mkCode(); addPending(c1);
const ok = await check("confirm allow", confirm(c1), 200);
const okBody = await ok.json();
if (okBody.linked !== true || okBody.profileId !== "prof7" || !items.has(NEWPK) || rawItems.size !== 0 || txn.length !== 1) { failed++; console.log("FAIL confirm result"); } else console.log("PASS confirm wrote link, deleted pending");
const bad = await check("confirm deny reused code", confirm(c1), 403);
const badBody = JSON.stringify(await bad.json());
const c2 = mkCode(); addPending(c2, { callerPk: "link#iam-role#arn:aws:iam::111122223333:role/other" });
const mm = await check("confirm deny caller mismatch", confirm(c2), 403);
const c3 = mkCode(); addPending(c3, { ttl: -10 });
const ex = await check("confirm deny expired", confirm(c3), 403);
const unk = await check("confirm deny unknown code", confirm(mkCode()), 403);
const same = [await mm.json(), await ex.json(), await unk.json()].every((b) => JSON.stringify(b) === badBody && b.error === "confirm_failed");
if (!same) { failed++; console.log("FAIL confirm 403 bodies differ"); } else console.log("PASS confirm 403 bodies identical");
const c4 = mkCode(); addPending(c4, { callerPk: `link#iam-role#${ROLE}`, owner: "someone-else" });
const cf = await check("confirm conflict", confirm(c4, "AKIDEXAMPLE"), 409);
if ((await cf.json()).error !== "caller_already_linked") { failed++; console.log("FAIL conflict body"); }
await check("confirm deny cognito caller", post("/links/confirm", { code: mkCode() }, { authorization: `Bearer ${MAIN}`, "x-edge-auth": `Bearer ${MAIN}` }), 403);
await check("confirm deny anonymous", post("/links/confirm", { code: mkCode() }, {}), 403);
await check("unknown route", fetch(base + "/admin", { method: "POST" }), 404);
await check("unknown method", fetch(base + "/graphql", { method: "GET" }), 404);

// linked caller token selection
const iamPod = appsyncSeen.find((s) => s.auth === `Bearer ${PODEX}`);
if (!iamPod || iamPod.edge !== `Bearer ${REFRESHED}`) { failed++; console.log("FAIL linked pod call should carry exchanged pod token + refreshed main token"); } else console.log("PASS linked pod call carries pod token + main token");

server.close();
secrets.push(c1, c2, c3, c4);
const all = logs.join("\n");
const leaked = secrets.filter((s) => all.includes(s));
const patterns = /eyJ[A-Za-z0-9_-]{10,}|Bearer\s|X-Amz-Signature|X-Amz-Credential|AKIA[0-9A-Z]{16}|sts\.[a-z0-9-]+\.amazonaws\.com/i;
if (leaked.length || patterns.test(all)) { failed++; console.log("FAIL log scan: token-like content found"); } else console.log(`PASS log scan: ${logs.length} lines, no token pattern`);
console.log(logs[0]);
process.exit(failed ? 1 : 0);
