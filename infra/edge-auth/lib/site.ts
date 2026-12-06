// Per-site deploy settings. One stack is deployed per ActionBoard site (for example `bd` in one Region and `us` in
// another); the plugin user picks the site. Real values (account, pool, API, buckets) live in a gitignored JSON file
// named by `-c edgeAuth:siteFile=deploy/<site>.local.json`, so nothing account-specific enters the repository.
import * as fs from 'node:fs';
import * as path from 'node:path';
import { type App, DefaultStackSynthesizer } from 'aws-cdk-lib';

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
  'fileAssetsBucketName',
] as const;

/**
 * The stack synthesizer for the site: the default one, unless the Region's CDK bootstrap was created with a custom
 * asset bucket (`cdk bootstrap --bootstrap-bucket-name`), which the site file then names in `fileAssetsBucketName`
 * (`${AWS::AccountId}` and `${AWS::Region}` are allowed, as in DefaultStackSynthesizer).
 */
export function synthesizerFor(app: App): DefaultStackSynthesizer | undefined {
  const bucket = app.node.tryGetContext('edgeAuth:fileAssetsBucketName');
  return typeof bucket === 'string' && bucket !== '' ? new DefaultStackSynthesizer({ fileAssetsBucketName: bucket }) : undefined;
}

/** Keys whose cdk.json value is a placeholder: a site file must set each of them. */
export const REQUIRED_SITE_KEYS = [
  'account',
  'region',
  'publicBaseUrl',
  'cognitoDomain',
  'cognitoClientId',
  'cognitoUserPoolId',
  'appsyncUrl',
  'podBucketPattern',
  'stsRegions',
] as const;

/** The marks of the cdk.json placeholders. publicBaseUrl may keep one for the first of the two deploy steps. */
const PLACEHOLDER = /\.invalid\b|placeholder|^0{12}$|_PLACEHOLDER/i;

type Check = (v: unknown) => boolean;
const str: Check = (v) => typeof v === 'string';
const posInt: Check = (v) => typeof v === 'number' && Number.isInteger(v) && v > 0;
const CHECKS: Record<string, [Check, string]> = {
  account: [(v) => typeof v === 'string' && /^\d{12}$/.test(v), 'a 12-digit string'],
  region: [(v) => typeof v === 'string' && /^[a-z]{2}(-[a-z]+)+-\d{1,2}$/.test(v), 'a Region name such as "ap-southeast-1"'],
  destroyOnDelete: [(v) => typeof v === 'boolean', 'true or false'],
  logRetentionDays: [posInt, 'a positive whole number'],
  linkTtlDays: [posInt, 'a positive whole number'],
  crossAccountCallerPrincipals: [(v) => Array.isArray(v) && v.every((x) => typeof x === 'string'), 'an array of strings'],
};

/**
 * Apply the site file named by `edgeAuth:siteFile`, if any. Its values override every other source of context
 * (cdk.json and `-c`, which the CDK CLI merges before the app sees them). It is refused when a key is unknown, a
 * value has the wrong type, a key from REQUIRED_SITE_KEYS is missing, or a value is still a cdk.json placeholder,
 * so neither a typo nor an omission falls back to a placeholder. Must run before any construct is added.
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
  const values: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(data as Record<string, unknown>)) {
    if (key.startsWith('$')) continue; // "$comment" and similar notes
    if (!known.has(key)) throw new Error(`edgeAuth:siteFile ${file}: unknown key "${key}"`);
    const [check, expected] = CHECKS[key] ?? [str, 'a string'];
    if (!check(value)) throw new Error(`edgeAuth:siteFile ${file}: "${key}" has an unsupported value type; expected ${expected}`);
    values[key] = value;
  }
  const missing = REQUIRED_SITE_KEYS.filter((k) => !(k in values) || values[k] === '');
  if (missing.length) throw new Error(`edgeAuth:siteFile ${file}: missing ${missing.join(', ')}`);
  for (const [key, value] of Object.entries(values)) {
    if (key !== 'publicBaseUrl' && typeof value === 'string' && PLACEHOLDER.test(value)) {
      throw new Error(`edgeAuth:siteFile ${file}: "${key}" is still a placeholder`);
    }
  }
  for (const [key, value] of Object.entries(values)) app.node.setContext(`edgeAuth:${key}`, value);
  return file;
}
