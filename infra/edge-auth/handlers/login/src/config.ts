import { readFileSync } from "node:fs";

export interface LoginConfig {
  table: string;
  kmsKeyArn: string;
  cognitoDomain: string;
  cognitoClientId: string;
  publicBaseUrl: string;
  linkTtlDays: number;
  m2mClientIds?: string[];
}

const REQUIRED = [
  "EDGE_AUTH_TABLE",
  "EDGE_AUTH_KMS_KEY_ARN",
  "EDGE_AUTH_COGNITO_DOMAIN",
  "EDGE_AUTH_COGNITO_CLIENT_ID",
  "EDGE_AUTH_PUBLIC_BASE_URL",
] as const;

function fileValues(path: string): Record<string, string> {
  try {
    return JSON.parse(readFileSync(path, "utf8")) as Record<string, string>;
  } catch {
    return {};
  }
}

export function loadConfig(
  env: Record<string, string | undefined> = process.env,
  configPath = new URL("./config.json", import.meta.url),
): LoginConfig {
  const file = fileValues(configPath.pathname);
  const get = (key: string): string | undefined => {
    const value = env[key] ?? file[key];
    return value === undefined || value === "" ? undefined : String(value);
  };
  const missing = REQUIRED.filter((key) => get(key) === undefined);
  if (missing.length > 0) throw new Error(`missing configuration: ${missing.join(", ")}`);
  const domain = get("EDGE_AUTH_COGNITO_DOMAIN")!.replace(/\/+$/, "");
  return {
    table: get("EDGE_AUTH_TABLE")!,
    kmsKeyArn: get("EDGE_AUTH_KMS_KEY_ARN")!,
    cognitoDomain: /^https:\/\//.test(domain) ? domain : `https://${domain}`,
    cognitoClientId: get("EDGE_AUTH_COGNITO_CLIENT_ID")!,
    publicBaseUrl: get("EDGE_AUTH_PUBLIC_BASE_URL")!.replace(/\/+$/, ""),
    m2mClientIds: (get("EDGE_AUTH_M2M_CLIENT_IDS") ?? "").split(",").map((x) => x.trim()).filter(Boolean),
    linkTtlDays: Number(get("EDGE_AUTH_LINK_TTL_DAYS") ?? "30"),
  };
}
