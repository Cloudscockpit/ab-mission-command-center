// Backend Web Function settings (Interface I6): process.env first, then a config.json beside index.js.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export interface Config {
  table: string;
  kmsKeyArn: string;
  cognitoDomain: string; // host name only, no scheme
  cognitoClientId: string;
  userPoolId: string;
  m2mClientIds: string[];
  appsyncUrl: string;
  /** Secrets Manager ARN of the AppSync API key sent as x-api-key; "" sends no key (Interface I8). */
  appsyncApiKeySecretArn: string;
  presignRoleArn: string;
  podBucketPattern: string; // regular expression, anchored by the caller of this config
  stsRegions: string[];
  s3KeyPrefixes: string[]; // allowed object key prefixes, each ending in '/'
  linkTtlDays: number;
  publicBaseUrl: string;
}

const REQUIRED = [
  "EDGE_AUTH_TABLE",
  "EDGE_AUTH_KMS_KEY_ARN",
  "EDGE_AUTH_COGNITO_DOMAIN",
  "EDGE_AUTH_COGNITO_CLIENT_ID",
  "EDGE_AUTH_COGNITO_USER_POOL_ID",
  "EDGE_AUTH_APPSYNC_URL",
  "EDGE_AUTH_PRESIGN_ROLE_ARN",
  "EDGE_AUTH_POD_BUCKET_PATTERN",
  "EDGE_AUTH_STS_REGIONS",
] as const;

function readFileConfig(): Record<string, unknown> {
  try {
    const here = dirname(fileURLToPath(import.meta.url));
    return JSON.parse(readFileSync(join(here, "config.json"), "utf8")) as Record<string, unknown>;
  } catch {
    // fall through to the working directory (the revision root)
  }
  try {
    return JSON.parse(readFileSync(join(process.cwd(), "config.json"), "utf8")) as Record<string, unknown>;
  } catch {
    return {};
  }
}

const list = (v: string): string[] =>
  v.split(",").map((s) => s.trim()).filter((s) => s.length > 0);

export function loadConfig(env: Record<string, string | undefined> = process.env): Config {
  const file = readFileConfig();
  const get = (k: string): string => {
    const e = env[k];
    if (e !== undefined && e !== "") return e;
    const f = file[k];
    if (typeof f === "string") return f;
    if (Array.isArray(f)) return f.map(String).join(",");
    if (typeof f === "number") return String(f);
    return "";
  };
  const missing = REQUIRED.filter((k) => get(k) === "");
  if (missing.length > 0) throw new Error(`missing configuration: ${missing.join(", ")}`);
  const domain = get("EDGE_AUTH_COGNITO_DOMAIN").replace(/^https?:\/\//, "").replace(/\/+$/, "");
  const ttl = Number(get("EDGE_AUTH_LINK_TTL_DAYS") || "30");
  return {
    table: get("EDGE_AUTH_TABLE"),
    kmsKeyArn: get("EDGE_AUTH_KMS_KEY_ARN"),
    cognitoDomain: domain,
    cognitoClientId: get("EDGE_AUTH_COGNITO_CLIENT_ID"),
    userPoolId: get("EDGE_AUTH_COGNITO_USER_POOL_ID"),
    m2mClientIds: list(get("EDGE_AUTH_M2M_CLIENT_IDS")),
    appsyncUrl: get("EDGE_AUTH_APPSYNC_URL"),
    appsyncApiKeySecretArn: get("EDGE_AUTH_APPSYNC_API_KEY_ARN"),
    presignRoleArn: get("EDGE_AUTH_PRESIGN_ROLE_ARN"),
    podBucketPattern: get("EDGE_AUTH_POD_BUCKET_PATTERN"),
    stsRegions: list(get("EDGE_AUTH_STS_REGIONS")),
    s3KeyPrefixes: (list(get("EDGE_AUTH_S3_KEY_PREFIXES")).length ? list(get("EDGE_AUTH_S3_KEY_PREFIXES")) : ["PremiumBoardKB/"]).map((x) => (x.endsWith("/") ? x : x + "/")),
    linkTtlDays: Number.isFinite(ttl) && ttl > 0 ? ttl : 30,
    publicBaseUrl: get("EDGE_AUTH_PUBLIC_BASE_URL"),
  };
}
