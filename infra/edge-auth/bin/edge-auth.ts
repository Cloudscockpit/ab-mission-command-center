import * as cdk from 'aws-cdk-lib';
import { Validations } from 'aws-cdk-lib';
import { AwsSolutionsChecks } from 'cdk-nag';
import { EdgeAuthStack } from '../lib/edge-auth-stack.js';
import { applySiteFile } from '../lib/site.js';

const app = new cdk.App();
applySiteFile(app);
const ctx = (key: string): string => String(app.node.getContext(`edgeAuth:${key}`));

new EdgeAuthStack(app, ctx('stackName'), {
  env: { account: ctx('account'), region: ctx('region') },
  description: 'ActionBoard edge auth: Lambda Web Functions behind CloudFront',
});

Validations.of(app).addPlugins(new AwsSolutionsChecks(app, { verbose: true }));
