import {
  CfnOutput,
  Duration,
  Fn,
  RemovalPolicy,
  Stack,
  type StackProps,
  Tags,
  Validations,
} from 'aws-cdk-lib';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import type { Construct } from 'constructs';
import { bundleHandler } from './bundle.js';

const RUNTIME = 'nodejs24.x';
const CRYPTO_ACTIONS = [
  'kms:Encrypt',
  'kms:Decrypt',
  'kms:ReEncrypt*',
  'kms:GenerateDataKey*',
  'kms:GenerateMac',
  'kms:VerifyMac',
  'kms:CreateGrant',
];

export class EdgeAuthStack extends Stack {
  constructor(scope: Construct, id: string, props: StackProps) {
    super(scope, id, props);

    const ctx = (key: string): string => String(this.node.getContext(`edgeAuth:${key}`));
    const prefix = ctx('namePrefix');
    const retain = ctx('destroyOnDelete') === 'true' ? RemovalPolicy.DESTROY : RemovalPolicy.RETAIN;
    const destroy = retain === RemovalPolicy.DESTROY;
    const retentionDays = Number(ctx('logRetentionDays')) as logs.RetentionDays;

    Tags.of(this).add('Project', 'actionboard-edge-auth');
    Tags.of(this).add('Environment', ctx('environment'));
    Tags.of(this).add('Owner', 'edge-auth-platform');

    const lambdaPrincipal = new iam.PrincipalWithConditions(new iam.ServicePrincipal('lambda.amazonaws.com'), {
      StringEquals: { 'aws:SourceAccount': this.account },
    });

    // Roles come first so the key policy can name them; their permissions are attached afterwards.
    const loginRole = new iam.Role(this, 'LoginExecutionRole', { assumedBy: lambdaPrincipal });
    const backendRole = new iam.Role(this, 'BackendExecutionRole', { assumedBy: lambdaPrincipal });

    const policy = new iam.PolicyDocument({
      statements: [
        new iam.PolicyStatement({
          sid: 'KeyAdministrationWithoutUse',
          principals: [new iam.AccountRootPrincipal()],
          actions: [
            'kms:Describe*',
            'kms:List*',
            'kms:GetKeyPolicy',
            'kms:GetKeyRotationStatus',
            'kms:PutKeyPolicy',
            'kms:EnableKeyRotation',
            'kms:EnableKey',
            'kms:DisableKey',
            'kms:TagResource',
            'kms:UntagResource',
            'kms:UpdateKeyDescription',
            'kms:ScheduleKeyDeletion',
            'kms:CancelKeyDeletion',
          ],
          resources: ['*'],
        }),
        new iam.PolicyStatement({
          sid: 'LoginEncryptOnly',
          principals: [new iam.ArnPrincipal(loginRole.roleArn)],
          actions: ['kms:Encrypt'],
          resources: ['*'],
          conditions: {
            Null: { 'kms:EncryptionContext:profileId': 'false', 'kms:EncryptionContext:pk': 'false' },
          },
        }),
        new iam.PolicyStatement({
          sid: 'BackendDecryptOnly',
          principals: [new iam.ArnPrincipal(backendRole.roleArn)],
          actions: ['kms:Decrypt'],
          resources: ['*'],
          conditions: {
            Null: { 'kms:EncryptionContext:profileId': 'false', 'kms:EncryptionContext:pk': 'false' },
          },
        }),
        new iam.PolicyStatement({
          sid: 'DynamoDbTableEncryptionViaService',
          principals: [new iam.AccountRootPrincipal()],
          actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:ReEncrypt*', 'kms:GenerateDataKey*', 'kms:DescribeKey', 'kms:CreateGrant'],
          resources: ['*'],
          conditions: {
            StringEquals: {
              'kms:ViaService': `dynamodb.${this.region}.amazonaws.com`,
              'kms:CallerAccount': this.account,
            },
          },
        }),
        new iam.PolicyStatement({
          sid: 'DenyUseByAnyoneElse',
          effect: iam.Effect.DENY,
          principals: [new iam.AnyPrincipal()],
          actions: CRYPTO_ACTIONS,
          resources: ['*'],
          conditions: {
            ArnNotEquals: { 'aws:PrincipalArn': [loginRole.roleArn, backendRole.roleArn] },
            StringNotEquals: { 'kms:ViaService': `dynamodb.${this.region}.amazonaws.com` },
          },
        }),
      ],
    });
    const key = new kms.Key(this, 'LinkKey', {
      description: 'Encrypts linked refresh tokens and the link table',
      enableKeyRotation: true,
      policy,
      removalPolicy: retain,
    });

    const table = new dynamodb.TableV2(this, 'LinkTable', {
      partitionKey: { name: 'pk', type: dynamodb.AttributeType.STRING },
      billing: dynamodb.Billing.onDemand(),
      timeToLiveAttribute: 'expiresAt',
      encryption: dynamodb.TableEncryptionV2.customerManagedKey(key),
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      deletionProtection: !destroy,
      removalPolicy: retain,
      globalSecondaryIndexes: [
        {
          indexName: 'byOwner',
          partitionKey: { name: 'ownerSub', type: dynamodb.AttributeType.STRING },
          projectionType: dynamodb.ProjectionType.INCLUDE,
          nonKeyAttributes: ['profileId', 'createdAt', 'expiresAt', 'callerPk'],
        },
      ],
    });
    const indexArn = `${table.tableArn}/index/byOwner`;

    const keyPrefixCondition = (prefixes: string[]) => ({
      'ForAllValues:StringLike': { 'dynamodb:LeadingKeys': prefixes },
    });
    loginRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PutSessionAndPendingItems',
        actions: ['dynamodb:PutItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['session#*', 'pending#*']),
      }),
    );
    loginRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'DeleteLinkSessionAndPendingItems',
        actions: ['dynamodb:DeleteItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['link#*', 'session#*', 'pending#*']),
      }),
    );
    loginRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'GetSessionAndPendingItems',
        actions: ['dynamodb:GetItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['session#*', 'pending#*']),
      }),
    );
    loginRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'QueryLinksByOwner',
        actions: ['dynamodb:Query'],
        resources: [indexArn],
      }),
    );
    loginRole.addToPolicy(
      new iam.PolicyStatement({ sid: 'EncryptRefreshToken', actions: ['kms:Encrypt'], resources: [key.keyArn] }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ReadLinks',
        actions: ['dynamodb:GetItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['link#*']),
      }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'ConfirmLinks',
        actions: ['dynamodb:GetItem', 'dynamodb:DeleteItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['pending#*']),
      }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'WriteLinks',
        actions: ['dynamodb:PutItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['link#*']),
      }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'RecordProofs',
        actions: ['dynamodb:PutItem'],
        resources: [table.tableArn],
        conditions: keyPrefixCondition(['proof#*']),
      }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({ sid: 'DecryptRefreshToken', actions: ['kms:Decrypt'], resources: [key.keyArn] }),
    );

    const presignRole = new iam.Role(this, 'PresignRole', {
      assumedBy: new iam.ArnPrincipal(backendRole.roleArn),
      maxSessionDuration: Duration.hours(1),
      description: 'Assumed by the backend with a profileId session tag to sign Pod object URLs',
    });
    presignRole.assumeRolePolicy?.addStatements(
      new iam.PolicyStatement({
        principals: [new iam.ArnPrincipal(backendRole.roleArn)],
        actions: ['sts:TagSession'],
        conditions: { StringLike: { 'aws:RequestTag/profileId': '?*' } },
      }),
    );
    presignRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'PodObjectsUnderAllowedPrefixes',
        actions: ['s3:GetObject', 's3:PutObject'],
        resources: ctx('s3KeyPrefixes').split(',').map((p) => `arn:${this.partition}:s3:::${ctx('podBucketPattern')}/${p.trim()}*`),
      }),
    );
    backendRole.addToPolicy(
      new iam.PolicyStatement({
        sid: 'AssumePresignRole',
        actions: ['sts:AssumeRole', 'sts:TagSession'],
        resources: [presignRole.roleArn],
      }),
    );

    // Interface I8: the ActionBoard AppSync APIs authorize with an API key, so the backend sends x-api-key when it
    // forwards. The secret starts with a random value; the operator puts the real key in after the first deploy
    // (runbook), so the key never appears in the template, the revision environment or a log. Only the backend
    // role can read it.
    const appsyncApiKeySecret = new secretsmanager.Secret(this, 'AppSyncApiKeySecret', {
      description: 'AppSync API key the edge auth backend sends as x-api-key (set by the operator)',
      removalPolicy: retain,
    });
    appsyncApiKeySecret.grantRead(backendRole);

    const revisionBucket = new s3.Bucket(this, 'RevisionBucket', {
      versioned: true,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      encryption: s3.BucketEncryption.S3_MANAGED,
      removalPolicy: retain,
      autoDeleteObjects: destroy,
    });
    revisionBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: 'LambdaServiceReadsRevisions',
        principals: [new iam.ServicePrincipal('lambda.amazonaws.com')],
        actions: ['s3:GetObject', 's3:GetObjectVersion'],
        resources: [revisionBucket.arnForObjects('*')],
        conditions: { StringEquals: { 'aws:SourceAccount': this.account } },
      }),
    );

    const commonEnv: Record<string, string> = {
      EDGE_AUTH_TABLE: table.tableName,
      EDGE_AUTH_KMS_KEY_ARN: key.keyArn,
      EDGE_AUTH_COGNITO_DOMAIN: ctx('cognitoDomain'),
      EDGE_AUTH_COGNITO_CLIENT_ID: ctx('cognitoClientId'),
      EDGE_AUTH_PUBLIC_BASE_URL: ctx('publicBaseUrl'),
      EDGE_AUTH_LINK_TTL_DAYS: ctx('linkTtlDays'),
      EDGE_AUTH_M2M_CLIENT_IDS: ctx('m2mClientIds'),
    };
    const backendEnv: Record<string, string> = {
      ...commonEnv,
      EDGE_AUTH_COGNITO_USER_POOL_ID: ctx('cognitoUserPoolId'),
      EDGE_AUTH_APPSYNC_URL: ctx('appsyncUrl'),
      EDGE_AUTH_APPSYNC_API_KEY_ARN: appsyncApiKeySecret.secretArn,
      EDGE_AUTH_PRESIGN_ROLE_ARN: presignRole.roleArn,
      EDGE_AUTH_POD_BUCKET_PATTERN: ctx('podBucketPattern'),
      EDGE_AUTH_STS_REGIONS: ctx('stsRegions'),
      EDGE_AUTH_S3_KEY_PREFIXES: ctx('s3KeyPrefixes'),
    };

    const webFunction = (name: 'login' | 'backend', role: iam.Role, env: Record<string, string>, authType: string) => {
      const functionName = `${prefix}-${name}`;
      const logGroup = new logs.LogGroup(this, `${name}LogGroup`, {
        logGroupName: `/actionboard/edge-auth/${functionName}`,
        retention: retentionDays,
        removalPolicy: retain,
      });
      role.addToPolicy(
        new iam.PolicyStatement({
          sid: 'WriteLogs',
          actions: ['logs:CreateLogStream', 'logs:PutLogEvents'],
          resources: [`${logGroup.logGroupArn}:*`],
        }),
      );

      const deployment = new s3deploy.BucketDeployment(this, `${name}Code`, {
        sources: [s3deploy.Source.asset(bundleHandler(name))],
        destinationBucket: revisionBucket,
        destinationKeyPrefix: `${name}/`,
        extract: false,
        prune: false,
        retainOnDelete: true,
      });

      const fn = new lambda.CfnWebFunction(this, `${name}Function`, { functionName });
      const revision = new lambda.CfnWebFunctionRevision(this, `${name}Revision`, {
        functionName,
        description: `${name} handler`,
        buildConfig: {
          runtimeConfig: { runtime: RUNTIME },
          codeConfig: {
            s3Object: {
              bucket: revisionBucket.bucketName,
              key: Fn.select(0, deployment.objectKeys),
              versionId: Fn.select(0, deployment.objectVersionIds),
            },
          },
        },
        serviceConfig: {
          executionRoleArn: role.roleArn,
          // Revision environment values must be at least one character long, so an empty optional setting (for
          // example m2mClientIds before an M2M client exists) is left out; the handlers read a missing one as empty.
          environmentVariables: Object.fromEntries(Object.entries(env).filter(([, v]) => v !== '')),
          timeoutSeconds: 30,
          telemetryConfig: { loggingConfig: { logGroup: logGroup.logGroupName } },
        },
      });
      revision.addResourceDependency(fn);
      revision.node.addDependency(role);
      revision.node.addDependency(logGroup);

      const endpoint = new lambda.CfnWebFunctionEndpoint(this, `${name}Endpoint`, {
        functionName,
        endpointName: 'prod',
        endpointType: 'HomeRegion',
        authType,
        revisionWeights: [{ revisionId: revision.attrRevisionId, weight: 100 }],
      });
      endpoint.addResourceDependency(revision);
      return { fn, endpoint };
    };

    const backend = webFunction('backend', backendRole, backendEnv, 'IamAuth');
    const login = webFunction('login', loginRole, commonEnv, 'ApplicationManaged');

    const oac = new cloudfront.FunctionUrlOriginAccessControl(this, 'BackendOac', {
      signing: cloudfront.Signing.SIGV4_ALWAYS_AMZ_AUTH,
      description: 'Signs requests to the backend Web Function endpoint',
    });

    const cachePolicy = new cloudfront.CachePolicy(this, 'NoCachePolicy', {
      comment: 'Authenticated API responses are never cached; Authorization stays in the cache key',
      minTtl: Duration.seconds(0),
      defaultTtl: Duration.seconds(0),
      maxTtl: Duration.seconds(1),
      headerBehavior: cloudfront.CacheHeaderBehavior.allowList('Authorization', 'X-Edge-Auth', 'X-Edge-Pod-Id'),
      cookieBehavior: cloudfront.CacheCookieBehavior.none(),
      queryStringBehavior: cloudfront.CacheQueryStringBehavior.all(),
    });
    const originRequestPolicy = new cloudfront.OriginRequestPolicy(this, 'ForwardEdgeHeaders', {
      comment: 'Forwards the edge auth headers, Origin, cookies and query string; never Host',
      headerBehavior: cloudfront.OriginRequestHeaderBehavior.allowList(
        'X-Edge-Auth',
        'X-Edge-Pod-Id',
        'X-Edge-Caller-Proof',
        'X-Edge-Audience',
        'Origin',
        'Content-Type',
        'Accept',
        'User-Agent',
      ),
      cookieBehavior: cloudfront.OriginRequestCookieBehavior.all(),
      queryStringBehavior: cloudfront.OriginRequestQueryStringBehavior.all(),
    });

    const backendOriginRequestPolicy = new cloudfront.OriginRequestPolicy(this, 'ForwardEdgeHeadersNoCookies', {
      comment: 'Backend: forwards the edge auth headers, Origin and query string; no cookies; never Host',
      headerBehavior: cloudfront.OriginRequestHeaderBehavior.allowList(
        'X-Edge-Auth',
        'X-Edge-Pod-Id',
        'X-Edge-Caller-Proof',
        'X-Edge-Audience',
        'X-Edge-Nonce',
        'Origin',
        'Content-Type',
        'Accept',
        'User-Agent',
      ),
      cookieBehavior: cloudfront.OriginRequestCookieBehavior.none(),
      queryStringBehavior: cloudfront.OriginRequestQueryStringBehavior.all(),
    });

    const backendOrigin = new origins.HttpOrigin(backend.endpoint.attrDomainName, {
      protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
      originAccessControlId: oac.originAccessControlId,
    });
    const loginOrigin = new origins.HttpOrigin(login.endpoint.attrDomainName, {
      protocolPolicy: cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
    });
    const behavior = (origin: cloudfront.IOrigin, orp: cloudfront.IOriginRequestPolicy): cloudfront.BehaviorOptions => ({
      origin,
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
      cachePolicy,
      originRequestPolicy: orp,
      compress: false,
    });
    const distribution = new cloudfront.Distribution(this, 'Distribution', {
      comment: 'ActionBoard edge auth',
      defaultBehavior: behavior(backendOrigin, backendOriginRequestPolicy),
      additionalBehaviors: { '/auth/*': behavior(loginOrigin, originRequestPolicy) },
      httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
    });

    const crossAccount = this.crossAccountPrincipals();
    new lambda.CfnResourcePolicy(this, 'BackendResourcePolicy', {
      resourceArn: backend.fn.attrFunctionArn,
      policyDocument: {
        Version: '2012-10-17',
        Statement: [
          {
            Sid: 'AllowCloudFrontOac',
            Effect: 'Allow',
            Principal: { Service: 'cloudfront.amazonaws.com' },
            Action: 'lambda:InvokeWebFunctionEndpoint',
            Resource: backend.endpoint.attrEndpointArn,
            Condition: {
              StringEquals: {
                'aws:SourceArn': `arn:${this.partition}:cloudfront::${this.account}:distribution/${distribution.distributionId}`,
              },
            },
          },
          ...crossAccount.map((arn, i) => ({
            Sid: `AllowCrossAccountCaller${i + 1}`,
            Effect: 'Allow',
            Principal: { AWS: arn },
            Action: 'lambda:InvokeWebFunctionEndpoint',
            Resource: backend.endpoint.attrEndpointArn,
          })),
        ],
      },
    });

    new CfnOutput(this, 'CloudFrontDomain', { value: distribution.distributionDomainName });
    new CfnOutput(this, 'BackendEndpointDomain', { value: backend.endpoint.attrDomainName });
    new CfnOutput(this, 'LoginEndpointDomain', { value: login.endpoint.attrDomainName });
    new CfnOutput(this, 'BackendEndpointArn', { value: backend.endpoint.attrEndpointArn });
    new CfnOutput(this, 'LoginEndpointArn', { value: login.endpoint.attrEndpointArn });
    new CfnOutput(this, 'BackendFunctionArn', { value: backend.fn.attrFunctionArn });
    new CfnOutput(this, 'LoginFunctionArn', { value: login.fn.attrFunctionArn });
    new CfnOutput(this, 'RevisionBucketName', { value: revisionBucket.bucketName });
    new CfnOutput(this, 'AppSyncApiKeySecretArn', { value: appsyncApiKeySecret.secretArn });

    this.suppress(revisionBucket, distribution, [loginRole, backendRole, presignRole]);
    Validations.of(appsyncApiKeySecret).acknowledge({
      id: 'AwsSolutions-SMG4',
      reason: 'AppSync creates and expires API keys itself; a Secrets Manager rotation function cannot mint one. The runbook rotates the key in AppSync and puts the new value here, and the backend reads it again within five minutes or after its first 401.',
    });
  }

  private crossAccountPrincipals(): string[] {
    let raw = this.node.tryGetContext('edgeAuth:crossAccountCallerPrincipals');
    if (typeof raw === 'string' && raw.trim().startsWith('[')) {
      try {
        raw = JSON.parse(raw);
      } catch {
        throw new Error('edgeAuth:crossAccountCallerPrincipals is not valid JSON');
      }
    }
    if (raw === undefined || raw === null || raw === '') return [];
    if (!Array.isArray(raw)) {
      throw new Error('edgeAuth:crossAccountCallerPrincipals must be an array of exact IAM role ARNs or 12-digit account IDs');
    }
    const roleArn = /^arn:aws[a-z-]*:iam::\d{12}:role\/[\w+=,.@\/-]+$/;
    for (const entry of raw) {
      if (typeof entry !== 'string' || !(/^\d{12}$/.test(entry) || roleArn.test(entry))) {
        throw new Error(
          'edgeAuth:crossAccountCallerPrincipals accepts only exact IAM role ARNs or 12-digit account IDs; wildcards and other values are refused',
        );
      }
    }
    return raw as string[];
  }

  private suppress(bucket: s3.Bucket, distribution: cloudfront.Distribution, roles: iam.Role[]): void {
    const ack = (scope: Construct, id: string, reason: string) => Validations.of(scope).acknowledge({ id, reason });
    ack(bucket, 'AwsSolutions-S1', 'The bucket holds only build output (handler zips). Access is auditable through CloudTrail; a log bucket would add cost and a second bucket to secure.');
    ack(distribution, 'AwsSolutions-CFR1', 'Callers are plugin users and cloud agents worldwide; geo restriction would block legitimate users.');
    ack(distribution, 'AwsSolutions-CFR2', 'Every route needs a signed-in user, a signed IAM proof or a Cognito JWT, and responses are not cached. A web ACL is a cost decision left to the operator for the dev stack.');
    ack(distribution, 'AwsSolutions-CFR3', 'Access logging would need an extra bucket; the Web Functions write structured request logs with the request ID. Enable it for production.');
    ack(distribution, 'AwsSolutions-CFR4', 'The default CloudFront certificate cannot enforce a minimum TLS version; set a TLS 1.2 minimum when a custom domain and certificate are added.');
    ack(distribution, 'AwsSolutions-CFR7', 'The backend origin uses origin access control of type lambda, which the rule does not recognize because it only checks S3 origins. The login origin is ApplicationManaged by design.');
    for (const role of roles) {
      ack(role, 'AwsSolutions-IAM5', "Wildcards are limited to log streams inside the function's own log group and, for the presign role, to object keys under the allowed prefixes in the Pod buckets (the backend narrows each session to one object and one action). S3 object actions have no narrower resource form.");
    }
    for (const child of this.node.children) {
      if (!child.node.id.startsWith('Custom::') && !child.node.id.startsWith('AWS')) continue;
      for (const [id, reason] of [
        ['AwsSolutions-IAM4', 'Managed policy attached by the CDK helper function, not by this app.'],
        ['AwsSolutions-IAM5', 'The CDK helper function needs wildcard access to its asset and destination buckets; the CDK generates them.'],
        ['AwsSolutions-L1', 'The helper runtime is chosen by aws-cdk-lib, not by this app. Web Function revisions use nodejs24.x.'],
      ] as const) {
        ack(child, id, reason);
      }
    }
  }
}
