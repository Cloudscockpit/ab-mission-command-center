// Shared fixtures for the CDK assertion tests. Everything is offline: placeholder context, no AWS calls.
import * as fs from 'node:fs';
import * as os from 'node:os';
import * as path from 'node:path';
import { App, Validations } from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { AwsSolutionsChecks } from 'cdk-nag';
import { EdgeAuthStack } from '../lib/edge-auth-stack.js';

const infraRoot = path.resolve(import.meta.dirname, '..');
const cdkJson = JSON.parse(fs.readFileSync(path.join(infraRoot, 'cdk.json'), 'utf8')) as {
  context: Record<string, unknown>;
};

export const PLACEHOLDER_CONTEXT: Record<string, unknown> = { ...cdkJson.context };

export interface Built {
  template: Template;
  json: Record<string, any>;
  outdir: string;
}

/** Build the stack the way bin/edge-auth.ts does and return its template. */
export function build(overrides: Record<string, unknown> = {}, withNag = false): Built {
  const outdir = fs.mkdtempSync(path.join(os.tmpdir(), 'edge-auth-test-'));
  const app = new App({ outdir, context: { ...PLACEHOLDER_CONTEXT, ...overrides } });
  const ctx = (key: string): string => String(app.node.getContext(`edgeAuth:${key}`));
  const stack = new EdgeAuthStack(app, ctx('stackName'), {
    env: { account: ctx('account'), region: ctx('region') },
  });
  if (withNag) Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
  const template = Template.fromStack(stack);
  return { template, json: template.toJSON(), outdir };
}

export function resourcesOfType(json: Record<string, any>, type: string): Array<[string, any]> {
  return Object.entries(json.Resources as Record<string, any>).filter(([, r]) => r.Type === type);
}

export function statements(policyDocument: any): any[] {
  const s = policyDocument?.Statement ?? [];
  return Array.isArray(s) ? s : [s];
}
