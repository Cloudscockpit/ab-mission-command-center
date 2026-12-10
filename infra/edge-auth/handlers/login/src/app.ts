import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import type { IncomingMessage, RequestListener, ServerResponse } from "node:http";
import {
  DeleteItemCommand,
  GetItemCommand,
  PutItemCommand,
  QueryCommand,
  type AttributeValue,
} from "@aws-sdk/client-dynamodb";
import { EncryptCommand } from "@aws-sdk/client-kms";
import type { LoginConfig } from "./config.js";

export interface AwsClient {
  send(command: any): Promise<any>;
}

export interface Deps {
  config: LoginConfig;
  ddb: AwsClient;
  kms: AwsClient;
  fetch: typeof fetch;
  now: () => number;
  random?: (bytes: number) => Buffer;
}

const PLUGIN_PORTS = new Set(["3000", "3001"]);
const ROLE_ARN = /^arn:aws(?:-[a-z]+)*:iam::\d{12}:role\/[\w+=,.@/-]{1,512}$/;
const CLIENT_ID = /^[a-z0-9]{20,32}$/;
const CHALLENGE = /^[A-Za-z0-9_-]{43}$/;
const VERIFIER = /^[A-Za-z0-9._~-]{43,128}$/;
const PLUGIN_STATE = /^[A-Za-z0-9._~-]{8,128}$/;
const TX_COOKIE = "__Host-edge_tx";
const SESSION_COOKIE = "__Host-edge_sess";
const TX_TTL_S = 600;
const CODE_TTL_S = 120;
const WEB_TTL_S = 900;
const PENDING_TTL_S = 900;
const reasons = new WeakMap<ServerResponse, string>();
const note = (res: ServerResponse, reason: string): void => void reasons.set(res, reason);

class HttpError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

const S = (value: string): AttributeValue => ({ S: value });
const N = (value: number): AttributeValue => ({ N: String(value) });

const base32 = (buf: Buffer): string => {
  const A = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = 0, acc = 0, out = "";
  for (const b of buf) {
    acc = (acc << 8) | b;
    bits += 8;
    while (bits >= 5) { out += A[(acc >>> (bits - 5)) & 31]; bits -= 5; }
    acc &= 0xff;
  }
  if (bits > 0) out += A[(acc << (5 - bits)) & 31];
  return out;
};
const sha256 = (value: string): Buffer => createHash("sha256").update(value).digest();
const b64url = (buf: Buffer): string => buf.toString("base64url");
const safeEqual = (a: string, b: string): boolean => timingSafeEqual(sha256(a), sha256(b));

export function redirectBase(port: string): string | undefined {
  return PLUGIN_PORTS.has(port) ? `http://localhost:${port}/actionboard-cli/callback` : undefined;
}

export function validCaller(caller: string): boolean {
  return ROLE_ARN.test(caller) || CLIENT_ID.test(caller);
}

export function normalizeCaller(caller: string): string {
  return ROLE_ARN.test(caller) ? caller.replace(/(:role\/)(?:.*\/)?([^/]+)$/, "$1$2") : caller;
}

const callerPk = (caller: string): string =>
  ROLE_ARN.test(caller) ? `link#iam-role#${caller}` : `link#oauth-client#${caller}`;

const esc = (value: string): string =>
  value.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

function decodeClaims(jwt: string): Record<string, unknown> {
  const part = jwt.split(".")[1];
  if (!part) throw new HttpError(502, "sign-in did not return an identity");
  return JSON.parse(Buffer.from(part, "base64url").toString("utf8")) as Record<string, unknown>;
}

function parseCookies(header: string | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const pair of (header ?? "").split(";")) {
    const i = pair.indexOf("=");
    if (i > 0) out[pair.slice(0, i).trim()] = pair.slice(i + 1).trim();
  }
  return out;
}

async function readBody(req: IncomingMessage, limit = 4096): Promise<string> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > limit) throw new HttpError(413, "request too large");
    chunks.push(chunk as Buffer);
  }
  return Buffer.concat(chunks).toString("utf8");
}

const BASE_HEADERS: Record<string, string> = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
};

function send(
  res: ServerResponse,
  status: number,
  body: string,
  type: string,
  extra: Record<string, string | string[]> = {},
): void {
  res.writeHead(status, { ...BASE_HEADERS, "Content-Type": type, ...extra });
  res.end(body);
}

const json = (res: ServerResponse, status: number, value: unknown): void =>
  send(res, status, JSON.stringify(value), "application/json");

const page = (res: ServerResponse, status: number, title: string, body: string, extra = {}): void =>
  send(
    res,
    status,
    `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${esc(title)}</title></head><body><h1>${esc(title)}</h1>${body}</body></html>`,
    "text/html; charset=utf-8",
    extra,
  );

const redirect = (res: ServerResponse, location: string, extra: Record<string, string | string[]> = {}): void =>
  send(res, 302, "", "text/plain", { Location: location, ...extra });

const log = (fields: Record<string, string | number>): void => console.log(JSON.stringify({ msg: "request", ...fields }));

export function createApp(deps: Deps): RequestListener {
  const { config, ddb, kms } = deps;
  const rand = deps.random ?? ((n: number) => randomBytes(n));
  const nowS = (): number => Math.floor(deps.now() / 1000);
  const secure = (name: string, value: string, maxAge: number): string =>
    `${name}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Lax`;
  const redirectUri = `${config.publicBaseUrl}/auth/callback`;

  async function putSession(fields: Record<string, AttributeValue>, ttl: number): Promise<string> {
    const id = b64url(rand(32));
    await ddb.send(
      new PutItemCommand({
        TableName: config.table,
        Item: { ...fields, pk: S(`session#${id}`), expiresAt: N(nowS() + ttl) },
        ConditionExpression: "attribute_not_exists(pk)",
      }),
    );
    return id;
  }

  async function takeSession(id: string, kind: string): Promise<Record<string, AttributeValue>> {
    if (!/^[A-Za-z0-9_-]{43}$/.test(id)) throw new HttpError(400, "invalid or expired request");
    try {
      const out = await ddb.send(
        new DeleteItemCommand({
          TableName: config.table,
          Key: { pk: S(`session#${id}`) },
          ConditionExpression: "attribute_exists(pk) AND #k = :kind AND expiresAt > :now",
          ExpressionAttributeNames: { "#k": "kind" },
          ExpressionAttributeValues: { ":kind": S(kind), ":now": N(nowS()) },
          ReturnValues: "ALL_OLD",
        }),
      );
      return out.Attributes as Record<string, AttributeValue>;
    } catch (err) {
      if ((err as Error).name === "ConditionalCheckFailedException") {
        throw new HttpError(400, "invalid or expired request");
      }
      throw err;
    }
  }

  async function cognitoTokens(code: string, verifier: string) {
    const resp = await deps.fetch(`${config.cognitoDomain}/oauth2/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: new URLSearchParams({
        grant_type: "authorization_code",
        client_id: config.cognitoClientId,
        code,
        redirect_uri: redirectUri,
        code_verifier: verifier,
      }),
      signal: AbortSignal.timeout(10_000),
    });
    if (!resp.ok) {
      throw new HttpError(401, "sign-in was rejected");
    }
    const t = (await resp.json()) as Record<string, any>;
    if (!t.access_token || !t.id_token) throw new HttpError(502, "sign-in returned no tokens");
    const claims = decodeClaims(String(t.id_token));
    const profileId = claims["custom:profileId"];
    if (typeof profileId !== "string" || profileId === "" || typeof claims.sub !== "string") {
      throw new HttpError(403, "this account has no ActionBoard profile");
    }
    return {
      accessToken: String(t.access_token),
      idToken: String(t.id_token),
      refreshToken: t.refresh_token ? String(t.refresh_token) : undefined,
      expiresIn: Number(t.expires_in ?? 3600),
      profileId,
      sub: claims.sub,
      email: typeof claims.email === "string" ? claims.email : "",
      name: typeof claims.name === "string" ? claims.name : "",
    };
  }

  async function webSession(req: IncomingMessage): Promise<{ sub: string; profileId: string; csrf: string } | undefined> {
    const id = parseCookies(req.headers.cookie)[SESSION_COOKIE];
    if (!id || !/^[A-Za-z0-9_-]{43}$/.test(id)) return undefined;
    const out = await ddb.send(
      new GetItemCommand({
        TableName: config.table,
        Key: { pk: S(`session#${id}`) },
        ConsistentRead: true,
      }),
    );
    const item = out.Item as Record<string, AttributeValue> | undefined;
    if (!item || item.kind?.S !== "web" || Number(item.expiresAt?.N) <= nowS()) return undefined;
    return { sub: item.sub!.S!, profileId: item.profileId!.S!, csrf: item.csrf!.S! };
  }

  function authorizeUrl(txId: string, challenge: string): string {
    return `${config.cognitoDomain}/oauth2/authorize?${new URLSearchParams({
      response_type: "code",
      client_id: config.cognitoClientId,
      redirect_uri: redirectUri,
      scope: "openid email profile aws.cognito.signin.user.admin",
      state: txId,
      code_challenge: challenge,
      code_challenge_method: "S256",
    })}`;
  }

  async function startLogin(
    res: ServerResponse,
    fields: Record<string, AttributeValue>,
    extra: Record<string, string> = {},
  ): Promise<void> {
    const cogVerifier = b64url(rand(48));
    const nonce = b64url(rand(32));
    const txId = await putSession(
      { ...fields, kind: S("login"), cogVerifier: S(cogVerifier), nonceHash: S(b64url(sha256(nonce))) },
      TX_TTL_S,
    );
    redirect(res, authorizeUrl(txId, b64url(sha256(cogVerifier))), {
      "Set-Cookie": secure(TX_COOKIE, nonce, TX_TTL_S),
      ...extra,
    });
  }

  async function login(res: ServerResponse, q: URLSearchParams): Promise<void> {
    const intent = q.get("intent") ?? "signin";
    if (intent === "manage") return startLogin(res, { intent: S("manage") });
    if (intent !== "signin") throw new HttpError(400, "invalid intent");
    const challenge = q.get("code_challenge") ?? "";
    const state = q.get("state") ?? "";
    const port = q.get("port") ?? "";
    if (!CHALLENGE.test(challenge) || !PLUGIN_STATE.test(state) || !redirectBase(port)) {
      throw new HttpError(400, "invalid login request");
    }
    const fields: Record<string, AttributeValue> = {
      intent: S(intent),
      pluginChallenge: S(challenge),
      pluginState: S(state),
      port: S(port),
    };
    return startLogin(res, fields);
  }

  function failToPlugin(res: ServerResponse, port: string, state: string, error: string): void {
    const base = redirectBase(port)!;
    redirect(res, `${base}?${new URLSearchParams({ nonce: state, state, error })}`, {
      "Set-Cookie": secure(TX_COOKIE, "", 0),
    });
  }

  async function callback(req: IncomingMessage, res: ServerResponse, q: URLSearchParams): Promise<void> {
    const clearTx = { "Set-Cookie": secure(TX_COOKIE, "", 0) };
    const tx = await takeSession(q.get("state") ?? "", "login");
    const nonce = parseCookies(req.headers.cookie)[TX_COOKIE] ?? "";
    if (!safeEqual(b64url(sha256(nonce)), tx.nonceHash!.S!)) {
      note(res, "callback_nonce_mismatch");
      throw new HttpError(400, "invalid or expired request");
    }
    const intent = tx.intent!.S!;
    const port = tx.port?.S ?? "";
    const code = q.get("code");
    const toLinks = (error: string): void => redirect(res, `/auth/links?error=${error}`, clearTx);
    if (q.get("error") || !code) {
      if (intent === "link") return toLinks("login_failed");
      if (intent === "signin") return failToPlugin(res, port, tx.pluginState!.S!, "login_failed");
      throw new HttpError(401, "sign-in was cancelled");
    }

    if (intent === "signin") {
      const cliCode = await putSession(
        {
          kind: S("code"),
          pluginChallenge: tx.pluginChallenge!,
          cogCode: S(code),
          cogVerifier: tx.cogVerifier!,
        },
        CODE_TTL_S,
      );
      return redirect(
        res,
        `${redirectBase(port)}?${new URLSearchParams({ nonce: tx.pluginState!.S!, state: tx.pluginState!.S!, "cli-code": cliCode })}`,
        clearTx,
      );
    }

    let tokens;
    try {
      tokens = await cognitoTokens(code, tx.cogVerifier!.S!);
    } catch (err) {
      if (intent === "link") return toLinks("login_failed");
      throw err;
    }

    if (intent === "link") {
      let confirmCode: string;
      try {
        if (tx.sub?.S !== tokens.sub) throw new HttpError(403, "different account");
        confirmCode = await createPending(tx.caller!.S!, tokens);
      } catch {
        note(res, "link_failed");
        return toLinks("link_failed");
      }
      note(res, "pending_created");
      return page(
        res,
        200,
        "Confirm the link",
        `<p>Your confirmation code (shown once, valid for 15 minutes):</p><p><code>${esc(confirmCode)}</code></p><p>The role or agent being linked must run <code>actionboard-cli edge confirm-link</code> with this code within 15 minutes. Until then the link is pending and grants nothing.</p><p><a href="/auth/links">Back to linked callers</a></p>`,
        clearTx,
      );
    }

    const sid = await putSession(
      { kind: S("web"), sub: S(tokens.sub), profileId: S(tokens.profileId), csrf: S(b64url(rand(32))) },
      WEB_TTL_S,
    );
    redirect(res, "/auth/links", { "Set-Cookie": [secure(TX_COOKIE, "", 0), secure(SESSION_COOKIE, sid, WEB_TTL_S)] });
  }

  async function createPending(
    caller: string,
    tokens: { refreshToken?: string; profileId: string; sub: string },
  ): Promise<string> {
    if (!tokens.refreshToken) throw new HttpError(502, "sign-in returned no refresh token");
    const pk = callerPk(caller);
    const enc = await kms.send(
      new EncryptCommand({
        KeyId: config.kmsKeyArn,
        Plaintext: Buffer.from(tokens.refreshToken, "utf8"),
        EncryptionContext: { profileId: tokens.profileId, pk },
      }),
    );
    const code = base32(rand(20));
    const now = nowS();
    await ddb.send(
      new PutItemCommand({
        TableName: config.table,
        Item: {
          pk: S(`pending#${sha256(code).toString("hex")}`),
          callerPk: S(pk),
          profileId: S(tokens.profileId),
          ownerSub: S(tokens.sub),
          refreshTokenCiphertext: S(Buffer.from(enc.CiphertextBlob).toString("base64")),
          createdAt: N(now),
          expiresAt: N(now + PENDING_TTL_S),
        },
        ConditionExpression: "attribute_not_exists(pk)",
      }),
    );
    return code;
  }

  async function exchange(req: IncomingMessage, res: ServerResponse): Promise<void> {
    let body: { code?: unknown; verifier?: unknown };
    try {
      body = JSON.parse(await readBody(req));
    } catch (err) {
      if (err instanceof HttpError) throw err;
      throw new HttpError(400, "invalid request");
    }
    if (typeof body.code !== "string" || typeof body.verifier !== "string" || !VERIFIER.test(body.verifier)) {
      throw new HttpError(400, "invalid request");
    }
    const item = await takeSession(body.code, "code");
    if (!safeEqual(b64url(sha256(body.verifier)), item.pluginChallenge!.S!)) {
      throw new HttpError(400, "invalid or expired request");
    }
    const t = await cognitoTokens(item.cogCode!.S!, item.cogVerifier!.S!);
    json(res, 200, {
      success: true,
      message: "ok",
      data: {
        tokens: { accessToken: t.accessToken, idToken: t.idToken, refreshToken: t.refreshToken, expiresIn: t.expiresIn },
        user: { profileId: t.profileId, userId: t.sub, email: t.email, name: t.name },
      },
    });
  }

  async function linksPage(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const session = await webSession(req);
    if (!session) return redirect(res, "/auth/login?intent=manage");
    const out = await ddb.send(
      new QueryCommand({
        TableName: config.table,
        IndexName: "byOwner",
        KeyConditionExpression: "ownerSub = :s",
        FilterExpression: "begins_with(pk, :p) OR begins_with(pk, :q)",
        ExpressionAttributeValues: { ":s": S(session.sub), ":p": S("link#"), ":q": S("pending#") },
      }),
    );
    const items = (out.Items ?? []) as Record<string, AttributeValue>[];
    const row = (i: Record<string, AttributeValue>, label: string, action: string, button: string): string =>
      `<li>${esc(label)} (expires ${new Date(Number(i.expiresAt!.N) * 1000).toISOString()})
<form method="post" action="${action}"><input type="hidden" name="csrf" value="${esc(session.csrf)}"><input type="hidden" name="pk" value="${esc(i.pk!.S!)}"><button type="submit">${button}</button></form></li>`;
    const rows = items
      .filter((i) => i.pk!.S!.startsWith("link#"))
      .map((i) => row(i, i.pk!.S!.replace(/^link#/, ""), "/auth/links/revoke", "Revoke"))
      .join("");
    const pending = items
      .filter((i) => i.pk!.S!.startsWith("pending#") && Number(i.expiresAt!.N) > nowS())
      .map((i) => row(i, i.callerPk!.S!.replace(/^link#/, ""), "/auth/links/cancel", "Cancel"))
      .join("");
    const q = new URL(req.url ?? "/", "http://internal").searchParams;
    const notes: Record<string, string> = {
      caller_already_linked: "That caller is already linked to another account.",
      login_failed: "Sign-in did not complete.",
      link_failed: "The link could not be created.",
    };
    const note = notes[q.get("error") ?? ""] ? `<p>${esc(notes[q.get("error")!]!)}</p>` : "";
    const form = `<h2>Link an IAM role or AgentCore app client</h2><form method="post" action="/auth/links/add"><input type="hidden" name="csrf" value="${esc(session.csrf)}"><label>Role ARN or app client ID <input type="text" name="caller" required maxlength="600"></label><button type="submit">Link</button></form>`;
    page(
      res,
      200,
      "Linked callers",
      `${note}${rows ? `<ul>${rows}</ul>` : "<p>No linked callers.</p>"}<h2>Pending links</h2>${pending ? `<ul>${pending}</ul>` : "<p>No pending links.</p>"}${form}`,
      { "Content-Security-Policy": formActionCsp() },
    );
  }

  const formActionCsp = (): string =>
    BASE_HEADERS["Content-Security-Policy"]!.replace(
      "form-action 'self'",
      `form-action 'self' ${new URL(config.cognitoDomain).origin}`,
    );

  async function addLink(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const session = await webSession(req);
    if (!session) throw new HttpError(401, "sign in again");
    const origin = req.headers.origin;
    if (origin && origin !== new URL(config.publicBaseUrl).origin) throw new HttpError(403, "forbidden");
    const form = new URLSearchParams(await readBody(req));
    if (!safeEqual(form.get("csrf") ?? "", session.csrf)) throw new HttpError(403, "forbidden");
    const caller = (form.get("caller") ?? "").trim();
    if (!validCaller(caller)) throw new HttpError(400, "invalid caller");
    if (!ROLE_ARN.test(caller) && !(config.m2mClientIds ?? []).includes(caller)) {
      throw new HttpError(400, "invalid caller");
    }
    return startLogin(
      res,
      { intent: S("link"), caller: S(normalizeCaller(caller)), sub: S(session.sub) },
      { "Content-Security-Policy": formActionCsp() },
    );
  }

  async function revoke(req: IncomingMessage, res: ServerResponse, prefix: "link#" | "pending#"): Promise<void> {
    const session = await webSession(req);
    if (!session) throw new HttpError(401, "sign in again");
    const origin = req.headers.origin;
    if (origin && origin !== new URL(config.publicBaseUrl).origin) throw new HttpError(403, "forbidden");
    const form = new URLSearchParams(await readBody(req));
    if (!safeEqual(form.get("csrf") ?? "", session.csrf)) throw new HttpError(403, "forbidden");
    const pk = form.get("pk") ?? "";
    if (!pk.startsWith(prefix)) throw new HttpError(400, "invalid request");
    try {
      await ddb.send(
        new DeleteItemCommand({
          TableName: config.table,
          Key: { pk: S(pk) },
          ConditionExpression: "ownerSub = :s",
          ExpressionAttributeValues: { ":s": S(session.sub) },
        }),
      );
    } catch (err) {
      if ((err as Error).name !== "ConditionalCheckFailedException") throw err;
      throw new HttpError(404, "no such link");
    }
    note(res, prefix === "link#" ? "link_revoked" : "pending_cancelled");
    redirect(res, "/auth/links");
  }

  return (req, res) => {
    const start = deps.now();
    const url = new URL(req.url ?? "/", "http://internal");
    const route = `${req.method} ${url.pathname}`;
    const requestId = String(req.headers["lambda-web-request-id"] ?? "");
    const run = async (): Promise<void> => {
      switch (route) {
        case "GET /auth/login":
          return login(res, url.searchParams);
        case "GET /auth/callback":
          return callback(req, res, url.searchParams);
        case "POST /auth/exchange":
          return exchange(req, res);
        case "GET /auth/links":
          return linksPage(req, res);
        case "POST /auth/links/add":
          return addLink(req, res);
        case "POST /auth/links/revoke":
          return revoke(req, res, "link#");
        case "POST /auth/links/cancel":
          return revoke(req, res, "pending#");
        default:
          throw new HttpError(404, "not found");
      }
    };
    run().catch((err: unknown) => {
      const status = err instanceof HttpError ? err.status : 500;
      const message = err instanceof HttpError ? err.message : "internal error";
      note(res, err instanceof HttpError ? message : `unhandled_${(err as Error)?.name ?? "Error"}`);
      if (res.headersSent) return res.end();
      if (url.pathname === "/auth/exchange") json(res, status, { success: false, message });
      else page(res, status, "Sign-in", `<p>${esc(message)}</p>`);
    }).finally(() => {
      log({
        requestId,
        route: url.pathname,
        decision: res.statusCode < 400 ? "allow" : "deny",
        reason: reasons.get(res) ?? "",
        status: res.statusCode,
        latencyMs: deps.now() - start,
      });
    });
  };
}
