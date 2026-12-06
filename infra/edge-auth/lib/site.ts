// Per-site deploy settings. One stack is deployed per ActionBoard site (for example `bd` in one Region and `us` in
// another); the plugin user picks the site. Real values (account, pool, API, buckets) live in a gitignored JSON file
// named by `-c edgeAuth:siteFile=deploy/<site>.local.json`, so nothing account-specific enters the repository.
import * as fs from 'node:fs';
import * as path from 'node:path';
import type { App } from 'aws-cdk-lib';

/** Every context key a site file may set (the `edgeAuth:` prefix is implied). */
export const SITE_KEYS = [
  'stackName',
  'namePrefix',
  'environment',
  'account',
  'region',
  'destroyOnDelete',
  'logRetentionDays',
  'linkTtlDays',
  'publicBaseUrl',
  'cognitoDomain',
  'cognitoClientId',
  'cognitoUserPoolId',
  'm2mClientIds',
  'appsyncUrl',
  'podBucketPattern',
  's3KeyPrefixes',
  'stsRegions',
  'crossAccountCallerPrincipals',
] as const;

/**
 * Apply the site file named by `edgeAuth:siteFile`, if any. Its values override cdk.json; an unknown key or a
 * value that is not a string, number, boolean or (for crossAccountCallerPrincipals) a string array is refused,
 * so a typo cannot silently fall back to a placeholder. Must run before any construct is added to the app.
 */
export function applySiteFile(app: App, cwd: string = process.cwd()): string | null {
  const name = app.node.tryGetContext('edgeAuth:siteFile');
  if (name === undefined || name === null || name === '') return null;
  const file = path.resolve(cwd, String(name));
  let data: unknown;
  try {
    data = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (e) {
    throw new Error(`edgeAuth:siteFile ${file} cannot be read as JSON: ${(e as Error).message}`);
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) {
    throw new Error(`edgeAuth:siteFile ${file} must hold a JSON object`);
  }
  const known = new Set<string>(SITE_KEYS);
  for (const [key, value] of Object.entries(data as Record<string, unknown>)) {
    if (key.startsWith('$')) continue; // "$comment" and similar notes
    if (!known.has(key)) throw new Error(`edgeAuth:siteFile ${file}: unknown key "${key}"`);
    const scalar = ['string', 'number', 'boolean'].includes(typeof value);
    const list = key === 'crossAccountCallerPrincipals' && Array.isArray(value) && value.every((v) => typeof v === 'string');
    if (!scalar && !list) throw new Error(`edgeAuth:siteFile ${file}: "${key}" has an unsupported value type`);
    app.node.setContext(`edgeAuth:${key}`, value);
  }
  return file;
}
