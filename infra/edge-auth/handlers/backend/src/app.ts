// Backend Web Function: POST /graphql and POST /s3/sign (route-contract.md, ADR 0002, Interfaces I1, I3, I4, I6).
// Deny by default: every route, method, caller type or header not recognised ends in 403 or 404 with a
// short JSON body. Tokens, proofs, signed URLs and Authorization values are never logged.
import { createHash, randomBytes } from "node:crypto";
import type { IncomingMessage, RequestListener, ServerResponse } from "node:http";
import { DynamoDBClient, GetItemCommand, PutItemCommand, TransactWriteItemsCommand } from "@aws-sdk/client-dynamodb";
import { DecryptCommand, KMSClient } from "@aws-sdk/client-kms";
import { AssumeRoleCommand, STSClient } from "@aws-sdk/client-sts";
import { GetObjectCommand, PutObjectCommand, S3Client } from "@aws-sdk/client-s3";
import { GetSecretValueCommand, SecretsManagerClient } from "@aws-sdk/client-secrets-manager";
import { getSignedUrl } from "@aws-sdk/s3-request-presigner";
import { CognitoJwtVerifier } from "aws-jwt-verify";
import type { Config } from "./config.js";
import { classify, signinRequest } from "./graphql.js";

// ---------------------------------------------------------------- dependency shapes

export interface Sender { send(command: any): Promise<any>; }
export interface SessionCreds { accessKeyId: string; secretAccessKey: string; sessionToken: string; }
export interface PresignRequest { bucket: string; key: string; method: "GET" | "PUT"; expiresIn: number; region: string; }
export interface JwtClaims { sub?: string; client_id?: string; "custom:profileId"?: string; [k: string]: unknown; }
export interface Verifiers {
  /** Main-pool access token (no client restriction). */
  main(token: string): Promise<JwtClaims>;
  /** Access token of one of EDGE_AUTH_M2M_CLIENT_IDS. */
  m2m(token: string): Promise<JwtClaims>;
}
export interface LogEntry { [k: string]: string | number | undefined; }
export interface Deps {
  config: Config;
  ddb: Sender;
  kms: Sender;
  sts: Sender;
  presign(creds: SessionCreds, req: PresignRequest): Promise<string>;
  verifiers: Verifiers;
  /**
   * The AppSync API key sent as x-api-key, or null when none is configured (Interface I8). `refresh` skips the
   * cache; the backend asks for that once after AppSync answers 401, so a rotated key takes effect at once.
   * Rejects when a key is configured but cannot be read; the value is never logged.
   */
  appsyncApiKey(refresh: boolean): Promise<string | null>;
  fetch: typeof fetch;
  now(): number; // epoch milliseconds
  log(entry: LogEntry): void;
}

const API_KEY_RE = /^[A-Za-z0-9_-]{8,256}$/;
const API_KEY_CACHE_MS = 5 * 60_000;
const API_KEY_REFRESH_MIN_MS = 10_000;

/**
 * Reads the AppSync API key from Secrets Manager, cached for five minutes, one read in flight at a time. A forced
 * refresh never reuses a read that started before it (that read may predate a rotation), and forced reads happen
 * at most once every ten seconds, so callers hitting a persistent 401 cannot drive Secrets Manager at their rate.
 */
export function secretApiKeySource(secretArn: string, sm: Sender, now: () => number): (refresh: boolean) => Promise<string | null> {
  let cached: { value: string; until: number } | null = null;
  let inflight: Promise<string> | null = null;
  let lastRefresh = Number.NEGATIVE_INFINITY;
  return async (refresh) => {
    if (!secretArn) return null;
    if (!refresh && cached && cached.until > now()) return cached.value;
    if (refresh) {
      if (cached && now() - lastRefresh < API_KEY_REFRESH_MIN_MS) return cached.value;
      if (inflight) await inflight.catch(() => undefined);
      lastRefresh = now();
    }
    if (!inflight) {
      inflight = (async () => {
        const out = (await sm.send(new GetSecretValueCommand({ SecretId: secretArn }))) as { SecretString?: unknown };
        const value = typeof out.SecretString === "string" ? out.SecretString.trim() : "";
        if (!API_KEY_RE.test(value)) throw new Error("appsync api key secret is empty or malformed");
        cached = { value, until: now() + API_KEY_CACHE_MS };
        return value;
      })().finally(() => { inflight = null; });
    }
    return inflight;
  };
}

export function defaultDeps(config: Config): Deps {
  const region = process.env.AWS_REGION ?? process.env.AWS_DEFAULT_REGION;
  const poolId = config.userPoolId;
  const main = CognitoJwtVerifier.create({ userPoolId: poolId, tokenUse: "access", clientId: null });
  const m2m = config.m2mClientIds.length
    ? CognitoJwtVerifier.create({ userPoolId: poolId, tokenUse: "access", clientId: config.m2mClientIds })
    : null;
  return {
    config,
    ddb: new DynamoDBClient({ region }),
    kms: new KMSClient({ region }),
    sts: new STSClient({ region }),
    presign: async (creds, r) => {
      // WHEN_REQUIRED keeps checksum headers out of the signed URL; the plugin sends only Content-Type on PUT.
      const s3 = new S3Client({ region: r.region, credentials: creds, requestChecksumCalculation: "WHEN_REQUIRED" });
      const cmd = r.method === "PUT"
        ? new PutObjectCommand({ Bucket: r.bucket, Key: r.key })
        : new GetObjectCommand({ Bucket: r.bucket, Key: r.key });
      return getSignedUrl(s3, cmd, { expiresIn: r.expiresIn });
    },
    verifiers: {
      main: (t) => main.verify(t) as Promise<JwtClaims>,
      m2m: (t) => (m2m ? (m2m.verify(t) as Promise<JwtClaims>) : Promise.reject(new Error("no m2m clients"))),
    },
    appsyncApiKey: secretApiKeySource(config.appsyncApiKeySecretArn, new SecretsManagerClient({ region }), () => Date.now()),
    fetch: globalThis.fetch,
    now: () => Date.now(),
    log: (e) => process.stdout.write(JSON.stringify(e) + "\n"),
  };
}

// ---------------------------------------------------------------- small helpers

class HttpError extends Error {
  constructor(readonly status: number, readonly code: string) { super(code); }
}
const deny = (code: string, status = 403): never => { throw new HttpError(status, code); };

const MAX_BODY = 1024 * 1024;
const UPSTREAM_TIMEOUT_MS = 30_000;
const TOKEN_RE = /^[A-Za-z0-9._~+/=-]{10,8192}$/;
const POD_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;
const PROFILE_ID_RE = /^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}$/;
const REGION_RE = /^[a-z]{2}(-[a-z]+)+-\d{1,2}$/;
const BUCKET_RE = /^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$/;
const IPV4_RE = /^\d{1,3}(\.\d{1,3}){3}$/;
const sha256hex = (s: string): string => createHash("sha256").update(s).digest("hex");

function header(req: IncomingMessage, name: string): string {
  const v = req.headers[name];
  return Array.isArray(v) ? (v[0] ?? "") : (v ?? "");
}

function bearer(value: string): string | null {
  const m = /^Bearer ([^\s]+)$/i.exec(value.trim());
  return m && TOKEN_RE.test(m[1]!) ? m[1]! : null;
}

async function readBody(req: IncomingMessage): Promise<string> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const c of req) {
    const b = c as Buffer;
    size += b.length;
    if (size > MAX_BODY) deny("payload_too_large", 413);
    chunks.push(b);
  }
  return Buffer.concat(chunks).toString("utf8");
}

function sendJson(res: ServerResponse, status: number, body: unknown): void {
  const text = typeof body === "string" ? body : JSON.stringify(body);
  res.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  res.end(text);
}

// ---------------------------------------------------------------- caller model

type CallerType = "cognito" | "iam" | "agentcore-jwt" | "anonymous";

interface Link { pk: string; profileId: string; refreshTokenCiphertext: string; expiresAt: number; }

interface Caller {
  type: CallerType;
  profileId: string;
  /** Token for main-class operations. */
  mainToken(): Promise<string>;
  /** Token for pod-class operations. */
  podToken(podId: string): Promise<string>;
  resolveProfileId(): Promise<string>;
}

interface Identity { type: "iam" | "agentcore-jwt"; pk: string; }
interface TokenEntry { token: string; until: number; }

export function createApp(deps: Deps): RequestListener {
  const { config } = deps;
  // EDGE_AUTH_POD_BUCKET_PATTERN is a glob; "*" must match what IAM's "*" matches in the bucket ARN (any run of
  // bucket-name characters). Everything else is escaped and matched literally; the expression is anchored.
  const bucketRe = new RegExp("^" + config.podBucketPattern.split("*").map((x) => x.replace(/[.*+?^${}()|[\]\\/-]/g, "\\$&")).join("[a-z0-9.-]*") + "$");
  const stsRegions = new Set(config.stsRegions);
  const m2mIds = new Set(config.m2mClientIds);
  const tokenCache = new Map<string, TokenEntry>();
  const inflight = new Map<string, Promise<string>>();
  const profileCache = new Map<string, { id: string; until: number }>();
  const nowSec = (): number => Math.floor(deps.now() / 1000);

  function cachePut(key: string, token: string, lifetimeSec: number): void {
    // Keep the entry for less than the token lifetime (a minute of margin, at most an hour).
    const keepMs = Math.max(0, Math.min(lifetimeSec, 3600) - 60) * 1000;
    if (keepMs <= 0) return;
    if (tokenCache.size >= 500) {
      const first = tokenCache.keys().next().value;
      if (first !== undefined) tokenCache.delete(first);
    }
    tokenCache.set(key, { token, until: deps.now() + keepMs });
  }
  function cacheGet(key: string): string | null {
    const e = tokenCache.get(key);
    if (!e) return null;
    if (e.until <= deps.now()) { tokenCache.delete(key); return null; }
    return e.token;
  }
  async function once(key: string, make: () => Promise<string>): Promise<string> {
    const hit = cacheGet(key);
    if (hit) return hit;
    const running = inflight.get(key);
    if (running) return running;
    const p = make().finally(() => inflight.delete(key));
    inflight.set(key, p);
    return p;
  }

  // ------------------------------------------------------------ upstream calls

  async function apiKey(refresh: boolean): Promise<string | null> {
    try {
      return await deps.appsyncApiKey(refresh);
    } catch {
      return deny("upstream_unavailable", 502);
    }
  }

  async function appsync(query: string, variables: unknown, operationName: unknown, auth: string | null, edgeAuth: string | null): Promise<{ status: number; text: string }> {
    const body: Record<string, unknown> = { query, variables: variables ?? {} };
    if (typeof operationName === "string") body.operationName = operationName;
    const payload = JSON.stringify(body);
    const send = async (key: string | null): Promise<{ status: number; text: string }> => {
      const headers: Record<string, string> = { "content-type": "application/json", accept: "application/json" };
      if (auth) headers.authorization = `Bearer ${auth}`;
      // Upstream to AppSync the main token keeps the name the existing edge Worker sends. Only the
      // inbound names changed to X-AB-*, because CloudFront reserves X-Edge-* in its policies.
      if (edgeAuth) headers["x-edge-auth"] = `Bearer ${edgeAuth}`;
      if (key) headers["x-api-key"] = key;
      let r: Response;
      try {
        r = await deps.fetch(config.appsyncUrl, {
          method: "POST", headers, body: payload, redirect: "error",
          signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
        });
      } catch {
        return deny("upstream_unavailable", 502);
      }
      return { status: r.status, text: await r.text() };
    };
    const key = await apiKey(false);
    const first = await send(key);
    // AppSync rejects an expired or rotated key with 401 before running the operation, so one retry with a
    // fresh read of the secret is safe; it happens only when the secret now holds a different key.
    if (first.status !== 401 || key === null) return first;
    let fresh: string | null = null;
    try { fresh = await deps.appsyncApiKey(true); } catch { return first; }
    return fresh !== null && fresh !== key ? send(fresh) : first;
  }

  async function refreshAtCognito(refreshToken: string): Promise<{ access: string; lifetime: number }> {
    const form = new URLSearchParams({ grant_type: "refresh_token", client_id: config.cognitoClientId, refresh_token: refreshToken });
    let r: Response;
    try {
      r = await deps.fetch(`https://${config.cognitoDomain}/oauth2/token`, {
        method: "POST", redirect: "error", body: form.toString(),
        headers: { "content-type": "application/x-www-form-urlencoded", accept: "application/json" },
        signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
      });
    } catch {
      return deny("upstream_unavailable", 502);
    }
    if (r.status >= 500) return deny("upstream_unavailable", 502);
    if (!r.ok) return deny("link_refresh_failed"); // revoked, expired or refused (for example a federated session)
    let j: { access_token?: unknown; expires_in?: unknown };
    try { j = (await r.json()) as typeof j; } catch { return deny("upstream_unavailable", 502); }
    if (typeof j.access_token !== "string" || !TOKEN_RE.test(j.access_token)) return deny("link_refresh_failed");
    const life = typeof j.expires_in === "number" && j.expires_in > 0 ? j.expires_in : 3600;
    return { access: j.access_token, lifetime: life };
  }

  async function exchangePodToken(main: string, podId: string): Promise<{ token: string; lifetime: number }> {
    const created = await appsync(
      "mutation Pods_createExchangeCode($podId: String!, $returnUrl: String!) { pods_createExchangeCode(podId: $podId, returnUrl: $returnUrl) { success message data { code } } }",
      { podId, returnUrl: "http://localhost:3000" }, undefined, main, main);
    const code = pick(created.text, ["data", "pods_createExchangeCode", "data", "code"]);
    if (created.status !== 200 || typeof code !== "string" || !code) return deny("pod_exchange_failed");
    const consumed = await appsync(
      "mutation Pods_consumeExchangeCode($code: String!, $podId: String!) { pods_consumeExchangeCode(code: $code, podId: $podId) { success message data { token idToken accessToken refreshToken expiresIn userId email username } } }",
      { code, podId }, undefined, main, main);
    const base = ["data", "pods_consumeExchangeCode", "data"];
    const tok = pick(consumed.text, [...base, "idToken"]) ?? pick(consumed.text, [...base, "token"]);
    const exp = pick(consumed.text, [...base, "expiresIn"]);
    if (consumed.status !== 200 || typeof tok !== "string" || !TOKEN_RE.test(tok)) return deny("pod_exchange_failed");
    return { token: tok, lifetime: typeof exp === "number" && exp > 0 ? exp : 3600 };
  }

  // ------------------------------------------------------------ caller resolution

  function cognitoCaller(mainTok: string, claims: JwtClaims): Caller {
    const sub = String(claims.sub ?? "");
    const c: Caller = {
      type: "cognito", profileId: "",
      mainToken: async () => mainTok,
      podToken: async () => deny("pod_token_not_available"), // plugin supplies its own Pod token in Authorization
      resolveProfileId: async () => {
        const claim = claims["custom:profileId"];
        let id = typeof claim === "string" ? claim : "";
        if (!id) {
          const hit = profileCache.get(sub);
          if (hit && hit.until > deps.now()) id = hit.id;
        }
        if (!id) {
          const r = await appsync("query Assistprofile_getMyProfile { assistprofile_getMyProfile { id profileId userId status profileVerified } }", {}, undefined, mainTok, mainTok);
          const v = pick(r.text, ["data", "assistprofile_getMyProfile", "profileId"]);
          if (r.status !== 200 || typeof v !== "string") return deny("no_profile");
          id = v;
          profileCache.set(sub, { id, until: deps.now() + 300_000 });
        }
        if (!PROFILE_ID_RE.test(id)) return deny("no_profile");
        c.profileId = id;
        return id;
      },
    };
    return c;
  }

  async function linkedCaller(type: "iam" | "agentcore-jwt", pk: string): Promise<Caller> {
    const link = await loadLink(pk);
    const refresh = async (): Promise<string> => {
      const key = `m|${pk}`;
      return once(key, async () => {
        const dec = await deps.kms.send(new DecryptCommand({
          CiphertextBlob: Buffer.from(link.refreshTokenCiphertext, "base64"),
          KeyId: config.kmsKeyArn,
          EncryptionContext: { profileId: link.profileId, pk },
        })).catch(() => deny("link_decrypt_failed"));
        const plain = dec?.Plaintext;
        if (!plain) return deny("link_decrypt_failed");
        const { access, lifetime } = await refreshAtCognito(Buffer.from(plain as Uint8Array).toString("utf8"));
        cachePut(key, access, lifetime);
        return access;
      });
    };
    return {
      type, profileId: link.profileId,
      mainToken: refresh,
      podToken: async (podId) => once(`p|${pk}|${podId}`, async () => {
        const main = await refresh();
        const { token, lifetime } = await exchangePodToken(main, podId);
        cachePut(`p|${pk}|${podId}`, token, lifetime);
        return token;
      }),
      resolveProfileId: async () => link.profileId,
    };
  }

  async function loadLink(pk: string): Promise<Link> {
    const r = await deps.ddb.send(new GetItemCommand({ TableName: config.table, Key: { pk: { S: pk } }, ConsistentRead: true }))
      .catch(() => deny("store_unavailable", 502));
    const it = r?.Item as Record<string, { S?: string; N?: string }> | undefined;
    if (!it) return deny("not_linked");
    const profileId = it.profileId?.S ?? "";
    const ct = it.refreshTokenCiphertext?.S ?? "";
    const exp = Number(it.expiresAt?.N ?? "0");
    if (!profileId || !ct || !PROFILE_ID_RE.test(profileId)) return deny("not_linked");
    if (!(exp > nowSec())) return deny("link_expired");
    return { pk, profileId, refreshTokenCiphertext: ct, expiresAt: exp };
  }

  /** IAM path: validate the presigned sts:GetCallerIdentity proof, replay-guard it, ask STS who signed. */
  async function iamIdentity(req: IncomingMessage): Promise<Identity> {
    const proof = header(req, "x-ab-caller-proof");
    const audience = header(req, "x-ab-audience").toLowerCase();
    const host = header(req, "host").toLowerCase();
    if (!audience || audience !== host) return deny("bad_audience");
    if (proof.length > 4096 || proof.includes("#")) return deny("bad_proof");
    let u: URL;
    try { u = new URL(proof); } catch { return deny("bad_proof"); }
    const m = /^sts\.([a-z0-9-]+)\.amazonaws\.com$/.exec(u.hostname);
    if (u.protocol !== "https:" || u.port || u.username || u.password || u.pathname !== "/" || !m || !stsRegions.has(m[1]!)) return deny("bad_proof");
    const region = m[1]!;
    const q = new Map<string, string>();
    for (const [k, v] of u.searchParams) {
      if (q.has(k)) return deny("bad_proof"); // duplicate parameters are ambiguous
      q.set(k, v);
    }
    if (q.get("Action") !== "GetCallerIdentity") return deny("bad_proof");
    const expires = Number(q.get("X-Amz-Expires"));
    if (!Number.isInteger(expires) || expires < 1 || expires > 60) return deny("bad_proof");
    const dm = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(q.get("X-Amz-Date") ?? "");
    if (!dm) return deny("bad_proof");
    const signedAt = Date.UTC(+dm[1]!, +dm[2]! - 1, +dm[3]!, +dm[4]!, +dm[5]!, +dm[6]!);
    const t = deps.now();
    if (t > signedAt + expires * 1000) return deny("proof_expired");
    if (signedAt > t + 60_000) return deny("bad_proof");
    const signed = (q.get("X-Amz-SignedHeaders") ?? "").split(";");
    if (!signed.includes("x-ab-audience") || !signed.includes("x-ab-nonce") || !signed.every((h) => h === "host" || h === "x-ab-audience" || h === "x-ab-nonce")) return deny("bad_proof");
    const nonce = header(req, "x-ab-nonce");
    if (!/^[0-9a-f]{32}$/.test(nonce)) return deny("bad_proof");
    const scope = (q.get("X-Amz-Credential") ?? "").split("/");
    if (scope.length !== 5 || scope[2] !== region || scope[3] !== "sts") return deny("bad_proof");
    const sig = q.get("X-Amz-Signature") ?? "";
    if (!/^[0-9a-f]{64}$/.test(sig)) return deny("bad_proof");

    let r: Response;
    try {
      r = await deps.fetch(u.toString(), {
        method: "GET", redirect: "error",
        headers: { "x-ab-audience": audience, "x-ab-nonce": nonce, accept: "application/json" },
        signal: AbortSignal.timeout(10_000),
      });
    } catch {
      return deny("upstream_unavailable", 502);
    }
    if (!r.ok) return deny("proof_rejected");
    const arn = parseArn(await r.text());
    if (!arn) return deny("proof_rejected");

    // Replay guard (I3), after STS accepted the proof so that fake proofs cost no write: the first use wins; a second use of the same signature fails the condition.
    try {
      await deps.ddb.send(new PutItemCommand({
        TableName: config.table,
        Item: { pk: { S: `proof#${sha256hex(sig)}` }, expiresAt: { N: String(nowSec() + 120) } },
        ConditionExpression: "attribute_not_exists(pk)",
      }));
    } catch (e) {
      if ((e as { name?: string }).name === "ConditionalCheckFailedException") return deny("proof_replayed");
      return deny("store_unavailable", 502);
    }
    return { type: "iam", pk: `link#iam-role#${arn}` };
  }

  async function agentcoreIdentity(token: string): Promise<Identity> {
    let claims: JwtClaims;
    try { claims = await deps.verifiers.m2m(token); } catch { return deny("bad_token"); }
    const cid = claims.client_id;
    if (typeof cid !== "string" || !m2mIds.has(cid)) return deny("bad_token");
    return { type: "agentcore-jwt", pk: `link#oauth-client#${cid}` };
  }

  type Resolved = { identity: Identity } | { caller: Caller } | null;
  async function resolveAny(req: IncomingMessage): Promise<Resolved> {
    const proof = header(req, "x-ab-caller-proof");
    const edgeAuth = header(req, "x-ab-auth");
    const authz = header(req, "authorization");
    if (proof) {
      if (edgeAuth) return deny("ambiguous_caller");
      return { identity: await iamIdentity(req) };
    }
    if (edgeAuth) {
      const tok = bearer(edgeAuth);
      if (!tok) return deny("bad_token");
      let claims: JwtClaims;
      try { claims = await deps.verifiers.main(tok); } catch { return deny("bad_token"); }
      if (typeof claims.client_id === "string" && m2mIds.has(claims.client_id)) return deny("bad_token");
      return { caller: cognitoCaller(tok, claims) };
    }
    if (authz) {
      const tok = bearer(authz);
      if (!tok) return deny("bad_token");
      return { identity: await agentcoreIdentity(tok) };
    }
    return null; // anonymous: allowed only for the sign-in operations
  }

  async function resolveCaller(req: IncomingMessage): Promise<Caller | null> {
    const r = await resolveAny(req);
    if (!r) return null;
    return "caller" in r ? r.caller : linkedCaller(r.identity.type, r.identity.pk);
  }

  // ------------------------------------------------------------ routes

  // Interface I7: the only route an authenticated but unlinked iam or agentcore-jwt caller may use.
  async function confirmLink(req: IncomingMessage, res: ServerResponse, ctx: Ctx): Promise<void> {
    const r = await resolveAny(req);
    if (!r || "caller" in r) { ctx.caller = r ? "cognito" : "anonymous"; return deny("unauthenticated"); }
    ctx.caller = r.identity.type;
    const body = await jsonBody(req);
    const code = typeof body.code === "string" ? body.code.trim().toUpperCase() : "";
    const fail = (): never => deny("confirm_failed");
    if (!/^[A-Z2-7]{32}$/.test(code)) return fail();
    const pendingPk = `pending#${sha256hex(code)}`;
    const got = await deps.ddb.send(new GetItemCommand({ TableName: config.table, Key: { pk: { S: pendingPk } }, ConsistentRead: true }))
      .catch(() => deny("store_unavailable", 502));
    const it = got?.Item as Record<string, { S?: string; N?: string }> | undefined;
    if (!it || it.callerPk?.S !== r.identity.pk || !(Number(it.expiresAt?.N ?? "0") > nowSec())) return fail();
    const { profileId, ownerSub, refreshTokenCiphertext, createdAt } = it;
    if (!profileId?.S || !ownerSub?.S || !refreshTokenCiphertext?.S || !PROFILE_ID_RE.test(profileId.S)) return fail();
    ctx.profileId = profileId.S;
    try {
      await deps.ddb.send(new TransactWriteItemsCommand({ TransactItems: [
        { Put: {
          TableName: config.table,
          Item: {
            pk: { S: r.identity.pk }, profileId: { S: profileId.S }, ownerSub: { S: ownerSub.S }, refreshTokenCiphertext: { S: refreshTokenCiphertext.S },
            ...(createdAt?.S ? { createdAt: { S: createdAt.S } } : createdAt?.N ? { createdAt: { N: createdAt.N } } : {}),
            expiresAt: { N: String(nowSec() + Math.round(config.linkTtlDays * 86400)) },
          },
          // An expired link left behind by TTL lag does not block a new owner.
          ConditionExpression: "attribute_not_exists(pk) OR ownerSub = :o OR expiresAt < :now",
          ExpressionAttributeValues: { ":o": { S: ownerSub.S }, ":now": { N: String(nowSec()) } },
        } },
        { Delete: { TableName: config.table, Key: { pk: { S: pendingPk } }, ConditionExpression: "attribute_exists(pk)" } },
      ] }));
    } catch (e) {
      const reasons = (e as { CancellationReasons?: Array<{ Code?: string }> }).CancellationReasons;
      if ((e as { name?: string }).name === "TransactionCanceledException" && reasons) {
        if (reasons[0]?.Code === "ConditionalCheckFailed") return deny("caller_already_linked", 409);
        if (reasons[1]?.Code === "ConditionalCheckFailed") return fail();
      }
      return deny("store_unavailable", 502);
    }
    ctx.decision = "allow"; ctx.reason = "link_confirmed";
    sendJson(res, 200, { linked: true, profileId: profileId.S });
  }

  async function graphql(req: IncomingMessage, res: ServerResponse, ctx: Ctx): Promise<void> {
    const body = await jsonBody(req);
    const query = body.query;
    if (typeof query !== "string" || query.length === 0 || query.length > 200_000) return deny("bad_request", 400);
    if (body.variables !== undefined && (typeof body.variables !== "object" || body.variables === null)) return deny("bad_request", 400);
    const cls = classify(query);
    if (!cls) return deny("bad_request", 400);

    const caller = await resolveCaller(req);
    if (!caller) {
      ctx.caller = "anonymous";
      if (cls !== "anonymous") return deny("unauthenticated");
      // The client's document is never forwarded on this path: it carries the API key and no user token.
      const signin = signinRequest(query, body.variables);
      if (!signin) return deny("bad_request", 400);
      const r = await appsync(signin.query, signin.variables, signin.operationName, null, null);
      ctx.decision = "allow"; ctx.reason = "anonymous_signin";
      return sendJson(res, r.status, r.text);
    }
    ctx.caller = caller.type;
    if (cls === "anonymous") return deny("signin_with_credentials"); // sign-in operations carry no credentials

    let auth: string; let edge: string;
    if (caller.type === "cognito") {
      edge = await caller.mainToken();
      if (cls === "main") {
        auth = bearer(header(req, "authorization")) ?? edge;
      } else {
        const a = bearer(header(req, "authorization"));
        if (!a) return deny("bad_token");
        auth = a;
      }
      await caller.resolveProfileId().then((id) => { ctx.profileId = id; }).catch(() => undefined);
    } else {
      ctx.profileId = caller.profileId;
      edge = await caller.mainToken();
      if (cls === "main") auth = edge;
      else {
        const podId = header(req, "x-ab-pod-id");
        if (!POD_ID_RE.test(podId)) return deny("pod_id_required", 400);
        auth = await caller.podToken(podId);
      }
    }
    const r = await appsync(query, body.variables, body.operationName, auth, edge);
    ctx.decision = "allow"; ctx.reason = `forwarded_${cls}`;
    sendJson(res, r.status, r.text);
  }

  // Key rule: the key must start with one of EDGE_AUTH_S3_KEY_PREFIXES (default "PremiumBoardKB/", the plugin's
  // board-files layout "<s3_prefix>/<boardId>/files/...") and contain no empty, "." or ".." segments, no
  // leading slash, backslash, control characters, or the characters * ? $ (wildcards and policy variables).
  function keyAllowed(key: string): boolean {
    if (key.length === 0 || key.length > 1024 || key.startsWith("/") || /[\\\u0000-\u001f\u007f*?$]/.test(key)) return false;
    if (key.split("/").some((p) => p === "" || p === "." || p === "..")) return false;
    return config.s3KeyPrefixes.some((p) => key.startsWith(p) && key.length > p.length);
  }

  // Bucket rule: the plugin learns a Pod's bucket from Pods_getMyPods (data[].bucketName, called with the main
  // token; operations.py QUERY_MY_PODS_STORAGE, pod_services.py _pod_bucket). That response exposes the bucket,
  // so the bucket must be one of the buckets of the profile's own Pods, fetched with the profile's main token
  // and cached in memory per profile for at most 5 minutes. EDGE_AUTH_POD_BUCKET_PATTERN is an additional
  // allow-list on top of that, not a substitute.
  const podBuckets = new Map<string, { buckets: Set<string>; until: number }>();
  async function profileBuckets(caller: Caller, profileId: string): Promise<Set<string>> {
    const hit = podBuckets.get(profileId);
    if (hit && hit.until > deps.now()) return hit.buckets;
    const main = await caller.mainToken();
    const r = await appsync("query Pods_getMyPodsStorage { pods_getMyPods { success message data { podId bucketName } } }", {}, undefined, main, main);
    const data = pick(r.text, ["data", "pods_getMyPods", "data"]);
    const list = Array.isArray(data) ? data : [];
    if (r.status !== 200) return deny("upstream_unavailable", 502);
    const buckets = new Set<string>();
    for (const p of list) {
      const b = (p as { bucketName?: unknown } | null)?.bucketName;
      if (typeof b === "string" && b) buckets.add(b);
    }
    if (podBuckets.size >= 500) podBuckets.delete(podBuckets.keys().next().value as string);
    podBuckets.set(profileId, { buckets, until: deps.now() + 300_000 });
    return buckets;
  }

  async function s3sign(req: IncomingMessage, res: ServerResponse, ctx: Ctx): Promise<void> {
    const body = await jsonBody(req);
    const { bucket, key, method } = body;
    const expiresIn = body.expiresIn === undefined ? 900 : body.expiresIn;
    const regionIn = body.region;
    if (typeof bucket !== "string" || typeof key !== "string" || (method !== "PUT" && method !== "GET")) return deny("bad_request", 400);
    if (typeof expiresIn !== "number" || !Number.isInteger(expiresIn) || expiresIn < 1 || expiresIn > 3000) return deny("bad_request", 400);
    if (regionIn !== undefined && (typeof regionIn !== "string" || !REGION_RE.test(regionIn))) return deny("bad_request", 400);
    const region = (regionIn as string | undefined) ?? process.env.AWS_REGION ?? "";
    if (!REGION_RE.test(region)) return deny("bad_request", 400);

    const caller = await resolveCaller(req);
    if (!caller) { ctx.caller = "anonymous"; return deny("unauthenticated"); }
    ctx.caller = caller.type;
    const profileId = await caller.resolveProfileId();
    ctx.profileId = profileId;
    if (!BUCKET_RE.test(bucket) || bucket.includes("..") || IPV4_RE.test(bucket) || !bucketRe.test(bucket)) return deny("bucket_not_allowed");
    if (!keyAllowed(key)) return deny("key_not_allowed");
    if (!(await profileBuckets(caller, profileId)).has(bucket)) return deny("bucket_not_allowed");

    // The session must outlive the URL it signs; STS minimum is 900 seconds, the role maximum is 3600.
    const duration = Math.min(3600, Math.max(900, expiresIn + 600));
    const out = await deps.sts.send(new AssumeRoleCommand({
      RoleArn: config.presignRoleArn,
      RoleSessionName: `edge-${randomBytes(8).toString("hex")}`,
      DurationSeconds: duration,
      Tags: [{ Key: "profileId", Value: profileId }], // audit only; the inline policy below does the scoping
      // Least privilege per request: only this action on exactly this object.
      Policy: JSON.stringify({
        Version: "2012-10-17",
        Statement: [{ Effect: "Allow", Action: method === "PUT" ? "s3:PutObject" : "s3:GetObject", Resource: `arn:aws:s3:::${bucket}/${key}` }],
      }),
    })).catch(() => deny("upstream_unavailable", 502));
    const c = out?.Credentials;
    if (!c?.AccessKeyId || !c.SecretAccessKey || !c.SessionToken) return deny("upstream_unavailable", 502);
    const url = await deps.presign(
      { accessKeyId: c.AccessKeyId, secretAccessKey: c.SecretAccessKey, sessionToken: c.SessionToken },
      { bucket, key, method, expiresIn, region },
    ).catch(() => deny("upstream_unavailable", 502));
    ctx.decision = "allow"; ctx.reason = "signed";
    sendJson(res, 200, { url, region });
  }

  // ------------------------------------------------------------ dispatch

  interface Ctx { requestId: string; route: string; caller: string; profileId: string; decision: string; reason: string; }

  async function jsonBody(req: IncomingMessage): Promise<Record<string, unknown>> {
    if (!/^application\/json\b/i.test(header(req, "content-type"))) return deny("bad_request", 415);
    let v: unknown;
    try { v = JSON.parse(await readBody(req)); } catch (e) {
      if (e instanceof HttpError) throw e;
      return deny("bad_request", 400);
    }
    if (typeof v !== "object" || v === null || Array.isArray(v)) return deny("bad_request", 400);
    return v as Record<string, unknown>;
  }

  return (req, res) => {
    const start = deps.now();
    const path = (req.url ?? "").split("?")[0]!;
    const ctx: Ctx = { requestId: header(req, "lambda-web-request-id"), route: "other", caller: "none", profileId: "", decision: "deny", reason: "" };
    const run = async (): Promise<void> => {
      if (req.method === "POST" && path === "/graphql") { ctx.route = "/graphql"; return graphql(req, res, ctx); }
      if (req.method === "POST" && path === "/links/confirm") { ctx.route = "/links/confirm"; return confirmLink(req, res, ctx); }
      if (req.method === "POST" && path === "/s3/sign") { ctx.route = "/s3/sign"; return s3sign(req, res, ctx); }
      return deny("not_found", 404);
    };
    run().catch((e: unknown) => {
      const h = e instanceof HttpError ? e : new HttpError(500, "internal_error");
      ctx.reason = h.code;
      if (!res.headersSent) sendJson(res, h.status, { error: h.code });
      else res.end();
    }).finally(() => {
      deps.log({
        msg: "request", requestId: ctx.requestId, route: ctx.route, caller: ctx.caller,
        profileId: ctx.profileId, decision: ctx.decision, reason: ctx.reason,
        status: res.statusCode, latencyMs: deps.now() - start,
      });
    });
  };
}

// ---------------------------------------------------------------- pure helpers

function pick(text: string, path: string[]): unknown {
  try {
    let cur: unknown = JSON.parse(text);
    for (const k of path) {
      if (typeof cur !== "object" || cur === null) return undefined;
      cur = (cur as Record<string, unknown>)[k];
    }
    return cur;
  } catch { return undefined; }
}

/** Role ARN from a GetCallerIdentity response (JSON or XML). Only assumed-role callers are accepted; the
 *  session name is dropped so every session of a role maps to the same link. Role paths are not present in
 *  assumed-role ARNs, so links are keyed on the role name without its path. */
export function parseArn(text: string): string | null {
  let arn = "";
  const j = pick(text, ["GetCallerIdentityResponse", "GetCallerIdentityResult", "Arn"]);
  if (typeof j === "string") arn = j;
  else {
    const m = /<Arn>([^<]+)<\/Arn>/.exec(text);
    if (m) arn = m[1]!;
  }
  const a = /^arn:(aws[a-z-]*):sts::(\d{12}):assumed-role\/([\w+=,.@-]{1,64})\/([\w+=,.@-]{2,64})$/.exec(arn);
  return a ? `arn:${a[1]}:iam::${a[2]}:role/${a[3]}` : null;
}
