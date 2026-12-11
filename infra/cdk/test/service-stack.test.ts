import { test } from "node:test";
import assert from "node:assert/strict";
import * as cdk from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import {
  ServiceStack,
  ServiceStackProps,
  WRITABLE_PATHS,
} from "../src/stacks/service-stack";
import { parseBooleanFlag } from "../src/config/env";

// Synthesise ServiceStack with the required props. Image asset staging only
// copies the repository root; it does not call Docker or AWS.
function synth(overrides: Partial<ServiceStackProps> = {}): Template {
  const app = new cdk.App();
  const stack = new ServiceStack(app, "TestService", {
    env: { account: "111111111111", region: "us-west-2" },
    resourcePrefix: "codekb-test",
    kbBucketName: "kb-bucket",
    vectorBucketName: "vector-bucket",
    vectorIndexName: "vector-index",
    bedrockModelId: "us.anthropic.claude-sonnet-4-6",
    bedrockRegion: "us-west-2",
    bedrockMaxTokens: "4096",
    bedrockReadTimeout: "120",
    guardrailArn:
      "arn:aws:bedrock:us-west-2:111111111111:guardrail/abc123example",
    guardrailVersion: "DRAFT",
    summarizationConcurrency: 4,
    containerCount: 3,
    otelLogsExporter: "none",
    otelProtocol: "http/protobuf",
    otelServiceName: "codekb-test",
    otelCloudWatchLogStreamPrefix: "codekb-test",
    otelCloudWatchLogStreamRotationMinutes: 60,
    ...overrides,
  });
  return Template.fromStack(stack);
}

test("ServiceStack runs one Fargate service behind one load balancer", () => {
  const template = synth();
  template.resourceCountIs("AWS::ECS::Service", 1);
  template.hasResourceProperties("AWS::ECS::Service", {
    LaunchType: "FARGATE",
  });
  template.resourceCountIs("AWS::ElasticLoadBalancingV2::LoadBalancer", 1);
  template.hasResourceProperties("AWS::ElasticLoadBalancingV2::LoadBalancer", {
    Scheme: "internal",
  });
});

test("ServiceStack passes containerCount through as the desired count", () => {
  const template = synth({ containerCount: 5 });
  template.hasResourceProperties("AWS::ECS::Service", { DesiredCount: 5 });
});

test("ServiceStack keeps the task size and the container health check", () => {
  const template = synth();
  template.hasResourceProperties("AWS::ECS::TaskDefinition", {
    Family: "codekb-test-service",
    Cpu: "4096",
    Memory: "16384",
    ContainerDefinitions: Match.arrayWith([
      Match.objectLike({
        HealthCheck: Match.objectLike({
          Command: [
            "CMD-SHELL",
            "curl -f http://localhost:8000/api/health || exit 1",
          ],
        }),
      }),
    ]),
  });
});

test("ServiceStack turns the guardrail off in the container when disabled", () => {
  const environment = Match.arrayWith([
    { Name: "CODEKB_BEDROCK_GUARDRAIL_ENABLED", Value: "false" },
  ]);
  synth({ guardrailEnabled: false }).hasResourceProperties(
    "AWS::ECS::TaskDefinition",
    {
      ContainerDefinitions: Match.arrayWith([
        Match.objectLike({ Environment: environment }),
      ]),
    },
  );
  // Enabled (the default) must not carry the switch.
  const enabled = synth().findResources("AWS::ECS::TaskDefinition");
  assert.ok(
    !JSON.stringify(enabled).includes("CODEKB_BEDROCK_GUARDRAIL_ENABLED"),
  );
});

function apiContainer(template: Template): Record<string, unknown> {
  const taskDefs = Object.values(
    template.findResources("AWS::ECS::TaskDefinition"),
  );
  assert.equal(taskDefs.length, 1);
  const containers = (
    taskDefs[0] as { Properties: { ContainerDefinitions: unknown[] } }
  ).Properties.ContainerDefinitions as Record<string, unknown>[];
  const api = containers.find((c) => c.Name === "codekb-api");
  assert.ok(api, "api container not found");
  return api;
}

test("ServiceStack leaves the root filesystem writable by default", () => {
  for (const template of [synth(), synth({ readonlyRootFilesystem: false })]) {
    const api = apiContainer(template);
    assert.equal(api.ReadonlyRootFilesystem, undefined);
    assert.equal(api.MountPoints, undefined);
    const taskDef = Object.values(
      template.findResources("AWS::ECS::TaskDefinition"),
    )[0] as { Properties: { Volumes?: unknown } };
    assert.equal(taskDef.Properties.Volumes, undefined);
  }
});

test("ServiceStack makes the root read-only and mounts each writable path", () => {
  const template = synth({ readonlyRootFilesystem: true });
  const api = apiContainer(template);
  assert.equal(api.ReadonlyRootFilesystem, true);

  const paths = Object.entries(WRITABLE_PATHS);
  assert.deepEqual(
    paths.map(([, p]) => p),
    ["/tmp", "/home/codekb"],
  );
  const mounts = api.MountPoints as {
    ContainerPath: string;
    SourceVolume: string;
    ReadOnly: boolean;
  }[];
  assert.equal(mounts.length, paths.length);
  for (const [name, containerPath] of paths) {
    assert.ok(
      mounts.some(
        (m) =>
          m.ContainerPath === containerPath &&
          m.SourceVolume === name &&
          m.ReadOnly === false,
      ),
      `no writable mount for ${containerPath}`,
    );
    // A volume with no host path is a non-persistent task volume.
    template.hasResourceProperties("AWS::ECS::TaskDefinition", {
      Volumes: Match.arrayWith([{ Name: name }]),
    });
  }
});

test("parseBooleanFlag accepts true/false and rejects anything else", () => {
  assert.equal(parseBooleanFlag("X", undefined, false), false);
  assert.equal(parseBooleanFlag("X", "", true), true);
  assert.equal(parseBooleanFlag("X", "true", false), true);
  assert.equal(parseBooleanFlag("X", "false", true), false);
  for (const bad of ["True", "1", "yes", "TRUE", " true"]) {
    assert.throws(
      () => parseBooleanFlag("CODEKB_READONLY_ROOT_FS", bad, false),
      /CODEKB_READONLY_ROOT_FS must be "true" or "false"/,
    );
  }
});
