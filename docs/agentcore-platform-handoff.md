# AgentCore Runtime Architecture — Platform Handoff

**Audience:** Platform team owning Terraform, IAM baselines, and CI/CD.
**Goal:** Replicate the working sandbox AgentCore deployment as a reusable, hardened module.

This document covers **AWS infrastructure only**. App-level changes
(Dockerfile CMD, ChatBedrock fallback, session paths, etc.) were forced
by some of the infra decisions below but are out of scope for the
platform team. They live in the application repo.

**Reference deployment:** account `666386476648`, region `eu-central-1`,
runtime `agentse_deepagents_sandbox-LmQTjuBET1`. All IDs cited below
are from this deployment and are placeholders for new environments.

---

## 1. Resource graph

```
                              ┌───────────────────────────┐
                              │  AWS Bedrock AgentCore    │
                              │  Runtime (managed micro-  │
                              │  VM per session)          │
                              └─────────────┬─────────────┘
                                            │ ENI in VPC
                                            ▼
   ┌────────────────────── VPC (vpc-01734e6a) ────────────────────────┐
   │                                                                  │
   │   3× private subnets (one per AZ):                               │
   │   • subnet-a (euc1-az1)  • subnet-b (euc1-az2)  • subnet-c       │
   │                                                                  │
   │   ┌─ Runtime SG ────────────────────────────────────────┐        │
   │   │ ingress: none                                        │        │
   │   │ egress : 0.0.0.0/0  (all)        → IGW unused        │        │
   │   │         tcp/2049    → S3-Files mount target SG       │        │
   │   └──────────────────────────────────────────────────────┘        │
   │                                                                  │
   │   ┌─ Interface VPCEs (1 per service, all SGs share) ────┐        │
   │   │  • bedrock-runtime         (LLM inference)           │        │
   │   │  • ecr.api                 (auth/manifest)           │        │
   │   │  • ecr.dkr                 (image pull)              │        │
   │   │  • logs                    (CloudWatch Logs)         │        │
   │   │  Shared SG ingress: tcp/443 from Runtime SG          │        │
   │   └──────────────────────────────────────────────────────┘        │
   │                                                                  │
   │   ┌─ Gateway VPCE ──────────────────────────────────────┐        │
   │   │  • s3                      (ECR layer storage)       │        │
   │   │  attached to main route table; no SG                 │        │
   │   └──────────────────────────────────────────────────────┘        │
   │                                                                  │
   │   ┌─ S3 Files Mount Target SG ──────────────────────────┐        │
   │   │  ingress: tcp/2049 from Runtime SG                   │        │
   │   │  egress : 0.0.0.0/0                                  │        │
   │   └──────────────────────────────────────────────────────┘        │
   │                                                                  │
   │   ┌─ S3 Files file system ──────────────────────────────┐        │
   │   │  backed by S3 bucket (per-tenant)                    │        │
   │   │  • mount targets: 1 per AZ in private subnets        │        │
   │   │  • access point: rootDir + creationPermissions       │        │
   │   │  • POSIX user/group: 1000:1000 (matches container)   │        │
   │   └──────────────────────────────────────────────────────┘        │
   │                                                                  │
   └──────────────────────────────────────────────────────────────────┘

   IAM
   ───
   • AgentCore execution role  (attached to runtime)
       - bedrock:InvokeModel*        on *
       - bedrock:Get/ListInferenceProfile  on *
       - s3files:GetAccessPoint      on access-point ARN  (no condition)
       - s3files:ListMountTargets,
         DescribeFileSystem,
         DescribeMountTarget         on *
       - s3files:ClientMount,
         s3files:ClientWrite          on filesystem ARN
                                       Condition: ArnEquals
                                                  s3files:AccessPointArn = AP ARN
       - logs: CloudWatch logs publish
   • S3 Files service role     (assumed by elasticfilesystem.amazonaws.com)
       - s3:Get/Put/Delete object on bucket/*
       - s3:ListBucket            on bucket
       - events:* (S3 Files internal sync) — see AWS docs

   AWS Bedrock AgentCore Runtime config
   ─────────────────────────────────────
   • networkMode: VPC
   • subnets:        all private subnets
   • securityGroups: [Runtime SG]
   • agentRuntimeArtifact.containerConfiguration.containerUri:
       <ecr-registry>/<repo>:<tag>          (linux/arm64 manifest)
   • filesystemConfigurations:
       [{ s3FilesAccessPoint: { accessPointArn, mountPath: /mnt/work } }]
   • environmentVariables: { AGENT_NAME, LOG_FORMAT, DOCKER_CONTAINER }
       (no Bifrost / OpenAI URLs in VPC mode — see §6)
```

---

## 2. AWS components, in deploy order

| # | Component | Purpose | Notes |
|---|---|---|---|
| 1 | S3 bucket | Backing store for S3 Files | Versioning **must** be on (S3 Files prerequisite). Block public access. |
| 2 | IAM role for S3 Files service | Service principal `elasticfilesystem.amazonaws.com` assumes this; reads/writes the bucket | Trust must include `aws:SourceAccount` and `aws:SourceArn` conditions scoped to your AgentCore account. |
| 3 | S3 Files file system | NFS-over-S3 abstraction | One per logical tenant or shared across tenants. Set `--accept-bucket-warning` on first create. |
| 4 | Mount target SG | Receives NFS from runtime | inbound tcp/2049 from runtime SG only. |
| 5 | Runtime SG | Attached to AgentCore ENIs | egress all + tcp/2049 to mount-target SG. ingress can stay empty. |
| 6 | S3 Files mount targets | One per AZ; private IP in each subnet | Must overlap AZs of runtime subnets. |
| 7 | S3 Files access point | POSIX identity + root path | `posixUser` and `creationPermissions` **must** match the container's user (typically uid/gid 1000). `rootDirectory.path` must NOT be `/` — pick a subdir like `/work` so creationPermissions actually apply (see §6). |
| 8 | Interface VPC endpoints | Private DNS for AWS APIs the runtime calls | `bedrock-runtime`, `ecr.api`, `ecr.dkr`, `logs`. All in all subnets, all behind one shared VPCE SG with tcp/443 from runtime SG. `--private-dns-enabled`. |
| 9 | Gateway VPC endpoint (S3) | Free; required because ECR layer storage hits S3 | Attach to main route table. |
| 10 | AgentCore execution role | Assumed by AgentCore Runtime service | See IAM block in §1. |
| 11 | ECR repository | Private images for the runtime | Lifecycle policy to age out old tags. |
| 12 | AgentCore Runtime resource | The runtime itself | `networkMode: VPC`, list of subnets, runtime SG, container artifact, filesystem config, env vars. |

The order matters: S3 Files needs the bucket; access point needs the
file system; runtime needs all the VPC plumbing + access point + IAM
ready before its first invocation succeeds.

---

## 3. Terraform module sketches

Resource graph in `terraform-aws-bedrock-agentcore` form. Inputs and
required attributes only — adapt to your conventions.

### 3.1 Variables

```hcl
variable "name_prefix"          { type = string }
variable "vpc_id"               { type = string }
variable "private_subnet_ids"   { type = list(string) }   # length >= 1, one per AZ recommended
variable "ecr_repository_url"   { type = string }
variable "container_tag"        { type = string }
variable "container_user_uid"   { type = number; default = 1000 }
variable "container_user_gid"   { type = number; default = 1000 }
variable "agent_environment"    { type = map(string); default = {} }
```

### 3.2 S3 bucket + S3 Files

```hcl
resource "aws_s3_bucket" "harness" {
  bucket = "${var.name_prefix}-storage"
}

resource "aws_s3_bucket_versioning" "harness" {
  bucket = aws_s3_bucket.harness.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_public_access_block" "harness" {
  bucket                  = aws_s3_bucket.harness.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

resource "aws_iam_role" "s3files_service" {
  name = "${var.name_prefix}-s3files-service"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "elasticfilesystem.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        ArnLike      = { "aws:SourceArn"     = "arn:aws:s3files:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:file-system/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "s3files_service" {
  role = aws_iam_role.s3files_service.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                  "s3:GetObjectVersion", "s3:DeleteObjectVersion",
                  "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource = "${aws_s3_bucket.harness.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = aws_s3_bucket.harness.arn
      },
      # EventBridge integration for S3 Files internal sync — see AWS docs
      # for the exact set of actions; keep them scoped to the sync rules
      # AWS creates with the DO-NOT-DELETE-S3-Files* prefix.
    ]
  })
}

# AWS provider must support these — currently only via raw AwsCC or local-exec
# in many provider versions. If aws_s3files_* resources are not available,
# fall back to: null_resource + AWS CLI in user_data_replace_on_change.
resource "aws_s3files_file_system" "harness" {
  bucket   = aws_s3_bucket.harness.arn
  role_arn = aws_iam_role.s3files_service.arn
}

resource "aws_security_group" "mount_target" {
  name   = "${var.name_prefix}-s3files-mt-sg"
  vpc_id = var.vpc_id
  ingress {
    from_port       = 2049
    to_port         = 2049
    protocol        = "tcp"
    security_groups = [aws_security_group.runtime.id]
  }
  egress { from_port = 0  to_port = 0  protocol = "-1"  cidr_blocks = ["0.0.0.0/0"] }
}

resource "aws_s3files_mount_target" "this" {
  for_each          = toset(var.private_subnet_ids)
  file_system_id    = aws_s3files_file_system.harness.id
  subnet_id         = each.value
  security_groups   = [aws_security_group.mount_target.id]
}

resource "aws_s3files_access_point" "harness" {
  file_system_id = aws_s3files_file_system.harness.id

  posix_user {
    uid = var.container_user_uid
    gid = var.container_user_gid
  }

  # IMPORTANT: never use "/" — creationPermissions only apply to subdirs
  # the access point creates. See §6.
  root_directory {
    path = "/work"
    creation_permissions {
      owner_uid   = var.container_user_uid
      owner_gid   = var.container_user_gid
      permissions = "0755"
    }
  }
}
```

### 3.3 Runtime SG and VPC endpoints

```hcl
resource "aws_security_group" "runtime" {
  name   = "${var.name_prefix}-runtime-sg"
  vpc_id = var.vpc_id
  egress { from_port = 0  to_port = 0  protocol = "-1"  cidr_blocks = ["0.0.0.0/0"] }
}

# NFS to mount targets
resource "aws_vpc_security_group_egress_rule" "runtime_to_mount_target" {
  security_group_id            = aws_security_group.runtime.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
  referenced_security_group_id = aws_security_group.mount_target.id
}

resource "aws_security_group" "vpce" {
  name   = "${var.name_prefix}-vpce-sg"
  vpc_id = var.vpc_id
  ingress {
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    security_groups = [aws_security_group.runtime.id]
  }
  egress { from_port = 0  to_port = 0  protocol = "-1"  cidr_blocks = ["0.0.0.0/0"] }
}

locals {
  interface_endpoints = [
    "bedrock-runtime",
    "ecr.api",
    "ecr.dkr",
    "logs",
  ]
}

resource "aws_vpc_endpoint" "interface" {
  for_each = toset(local.interface_endpoints)

  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${data.aws_region.current.name}.${each.value}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = var.private_subnet_ids
  security_group_ids  = [aws_security_group.vpce.id]
  private_dns_enabled = true
}

resource "aws_vpc_endpoint" "s3_gateway" {
  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = data.aws_route_tables.private.ids
}

data "aws_route_tables" "private" {
  vpc_id = var.vpc_id
  filter {
    name   = "association.subnet-id"
    values = var.private_subnet_ids
  }
}
```

### 3.4 AgentCore execution role

```hcl
resource "aws_iam_role" "agentcore_exec" {
  name = "${var.name_prefix}-exec"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "agentcore_exec_bedrock" {
  role = aws_iam_role.agentcore_exec.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid    = "BedrockInvoke"
      Effect = "Allow"
      Action = [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream",
        "bedrock:GetInferenceProfile",
        "bedrock:ListInferenceProfiles",
      ]
      Resource = "*"
    }]
  })
}

# CRITICAL: GetAccessPoint, ListMountTargets, etc. must NOT be conditioned on
# s3files:AccessPointArn — AgentCore validates these at attach-time before
# the access point ARN is in scope. ClientMount and ClientWrite *do* take
# the AccessPointArn condition.
resource "aws_iam_role_policy" "agentcore_exec_s3files" {
  role = aws_iam_role.agentcore_exec.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "S3FilesValidation"
        Effect   = "Allow"
        Action   = [
          "s3files:GetAccessPoint",
          "s3files:ListMountTargets",
          "s3files:DescribeFileSystem",
          "s3files:DescribeMountTarget",
        ]
        Resource = "*"
      },
      {
        Sid      = "S3FilesMountWrite"
        Effect   = "Allow"
        Action   = ["s3files:ClientMount", "s3files:ClientWrite"]
        Resource = aws_s3files_file_system.harness.arn
        Condition = {
          ArnEquals = {
            "s3files:AccessPointArn" = aws_s3files_access_point.harness.arn
          }
        }
      },
    ]
  })
}
```

### 3.5 Runtime resource

The AWS Terraform provider may not yet support
`aws_bedrock_agentcore_runtime`. If not, drive it with `awscc_*` (Cloud
Control) or wrap a `null_resource` + `local-exec` calling `aws
bedrock-agentcore-control`. Whichever you pick, the inputs are:

```hcl
{
  agent_runtime_name        = "${var.name_prefix}_runtime"   # underscores only — pattern [a-zA-Z][a-zA-Z0-9_]{0,47}
  role_arn                  = aws_iam_role.agentcore_exec.arn
  network_configuration = {
    network_mode = "VPC"
    network_mode_config = {
      subnets         = var.private_subnet_ids
      security_groups = [aws_security_group.runtime.id]
    }
  }
  agent_runtime_artifact = {
    container_configuration = {
      container_uri = "${var.ecr_repository_url}:${var.container_tag}"   # arm64 manifest required
    }
  }
  filesystem_configurations = [{
    s3_files_access_point = {
      access_point_arn = aws_s3files_access_point.harness.arn
      mount_path       = "/mnt/work"
    }
  }]
  environment_variables = var.agent_environment
}
```

---

## 4. CI/CD pipeline stages

A new image revision is the only thing that changes per deploy. The
infra plumbing above is provisioned once and is generally stable.

```
┌─ stage: build ──────────────────────────────────────────────┐
│  - docker buildx create (docker-container driver) once       │
│  - docker buildx build --platform linux/arm64                │
│      --tag $ECR_REGISTRY/$REPO:$TAG --push .                 │
│  - capture digest for later verify                           │
└──────────────────────────────────────────────────────────────┘
┌─ stage: deploy ─────────────────────────────────────────────┐
│  - aws bedrock-agentcore-control update-agent-runtime         │
│      --agent-runtime-id $RUNTIME_ID                           │
│      --role-arn $EXEC_ROLE_ARN                                │
│      --network-configuration <VPC>                            │
│      --agent-runtime-artifact <ECR URI>                       │
│      --environment-variables <ENV>                            │
│      --filesystem-configurations <S3 Files AP + mount path>   │
│  - poll get-agent-runtime until status == READY               │
└──────────────────────────────────────────────────────────────┘
┌─ stage: smoke ──────────────────────────────────────────────┐
│  - aws bedrock-agentcore invoke-agent-runtime                 │
│      --agent-runtime-arn $ARN                                 │
│      --runtime-session-id <uuid4>                             │
│      --payload <base64 of {"prompt":"hello"}>                 │
│      out.bin                                                  │
│  - parse SSE stream, assert at least one type=answer event    │
│  - assert final type=done within 60s                          │
└──────────────────────────────────────────────────────────────┘
┌─ stage: rollback (manual gate) ─────────────────────────────┐
│  - aws bedrock-agentcore-control update-agent-runtime         │
│      with previous container_uri (saved as pipeline artifact) │
└──────────────────────────────────────────────────────────────┘
```

Required IAM for the CI runner:
- `ecr:GetAuthorizationToken`, `ecr:BatchCheckLayerAvailability`,
  `ecr:Initiate*` / `ecr:Upload*` / `ecr:Complete*` / `ecr:Put*` on the
  ECR repo (push)
- `bedrock-agentcore:UpdateAgentRuntime`,
  `bedrock-agentcore:GetAgentRuntime`,
  `bedrock-agentcore:InvokeAgentRuntime` on the runtime ARN
- `iam:PassRole` on the AgentCore exec role to
  `bedrock-agentcore.amazonaws.com`

Notes for the platform team:
- Runner must have buildx with the `docker-container` driver — the
  default `desktop-linux` driver cannot push multi-arch manifests.
- The image **must be linux/arm64**. AgentCore Runtime rejects amd64
  manifests with `Architecture incompatible for uri ... Supported
  platforms: [arm64]`.
- The runtime is a long-lived resource. CI updates the version pointer;
  rollback = pointing it back at the previous container URI.

---

## 5. Surprises & gotchas (must be in the platform doc)

1. **AgentCore service principal is `bedrock-agentcore.amazonaws.com`.**
   Not the obvious `agentcore.amazonaws.com` or anything Bedrock-shaped.
   Trust policy is one line, easy to get wrong.

2. **Container must be linux/arm64.** Single-arch arm64 build, no
   amd64 fallback. Multi-arch manifests work but waste push time —
   build arm64 only.

3. **Runtime name pattern is restrictive:** `[a-zA-Z][a-zA-Z0-9_]{0,47}`.
   No hyphens. Use underscores or remove separators. Easy to silently
   fail at create time.

4. **Network mode VPC unlocks file-system mounts but breaks egress.**
   The default VPC IGW is unreachable from AgentCore-allocated ENIs (no
   public IPs). Without VPC endpoints for ECR/Logs/S3/bedrock-runtime,
   the container cannot start and invocations return HTTP 502 with
   nothing in CloudWatch logs (because CloudWatch is also unreachable).
   You **need all four interface endpoints + the S3 gateway endpoint**
   from day one.

5. **IAM split between `s3files:GetAccessPoint` and `ClientMount`.**
   AgentCore validates `GetAccessPoint` at runtime-attach time using
   the file system ARN as the resource — **before** the access point is
   in scope, so a `Condition: ArnEquals s3files:AccessPointArn` blocks
   it. You must split the policy: validation actions get an unconditional
   statement; mount/write get the access-point-scoped one.

6. **Access point root path `/` is a footgun.** S3 Files mounts the
   filesystem read-write but the mount root inside the access point is
   owned by `root:root` mode `0755` — your non-root container cannot
   write directly. **Always set `rootDirectory.path` to a subdir** (we
   use `/work`) and provide `creationPermissions { ownerUid, ownerGid,
   permissions }` matching the container UID/GID. AgentCore creates the
   subdir with those perms on first mount.

7. **Mount target AZ overlap is mandatory.** Each S3 Files mount target
   covers exactly one AZ. The runtime's subnets must overlap with the
   mount-target AZs or invocations fail with a 30-second mount timeout.
   Recommend: provision mount targets in **all** AZs the runtime is
   allowed to use.

8. **VPC must have DNS resolution + DNS hostnames enabled.** Both
   attributes must be `true` for private DNS on Interface endpoints to
   resolve `bedrock-runtime.{region}.amazonaws.com` to your endpoint
   ENIs. Default VPCs have these on; bespoke / hardened VPCs may not.

9. **`--filesystem-configurations` may require boto3, not the AWS CLI.**
   AgentCore's S3 Files-as-mount is newer than some `aws-cli`
   distributions; `s3FilesAccessPoint` is unrecognized in CLI 2.34.x
   even though boto3 1.43+ accepts it. If your CI image's CLI doesn't
   know the field, drive the API call from a Python step.

10. **`runtimeSessionId` minimum length is 33.** UUID4 strings (36)
    pass; many internal tracking IDs are shorter. Either pad
    deterministically (we hash-pad) or generate UUID4s.

11. **CLI `--payload` is base64-blob, not raw JSON.** Pre-encode
    `{"prompt": "..."}` to base64 before passing it. No
    `--content-type` flag needed.

12. **The CLI's `bedrock-agentcore` invocation returns SSE
    (`text/event-stream`), not JSON.** Reading the body with
    `response['response'].read()` blocks for the full stream and
    breaks on long responses; iterate `response['response'].iter_chunks()`.

---

## 6. Open questions / future work

- **NAT vs Interface endpoints.** Today we chose Interface endpoints
  (~$22/mo for 4 endpoints × 3 AZs). NAT Gateway (~$32/mo + data
  charges) would simplify the egress story (one NAT, all AWS APIs and
  arbitrary internet) but costs more and exposes broader egress. For a
  multi-tenant platform the choice depends on whether use cases need
  external HTTP (web search, third-party APIs). If yes → NAT. If
  Bedrock + CloudWatch + S3 + ECR is enough → endpoints stay cheaper
  and more secure. Recommend documenting this as a per-environment
  choice rather than a hard convention.
- **Multi-tenant isolation.** S3 Files is a shared file system. Today
  we isolate by per-session `<session-id>/` subdirectories inside one
  bucket. For multi-tenant: either (a) one bucket / file system / access
  point per tenant, or (b) one shared filesystem with per-tenant root
  paths and POSIX-user separation. Option (a) is simpler to reason
  about for compliance; option (b) is cheaper at scale.
- **Session cleanup.** S3 Files BYO doesn't auto-expire. Each
  invocation leaves data in `s3://bucket/work/<session-id>/...`
  permanently. Need a lifecycle policy or scheduled prune job. AWS
  managed `sessionStorage` (not BYO) auto-expires after 14 days idle —
  consider that path for ephemeral data and only use BYO for data the
  user expects to persist.
- **Log retention.** `/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT`
  log groups are auto-created with no retention set. Add a CloudWatch
  retention policy (`aws_cloudwatch_log_group` with `retention_in_days`)
  in the Terraform module. Log groups can be created with retention if
  the module precedes the first invocation; AWS won't overwrite an
  existing retention setting on a service-created group.
- **Observability.** No dashboards exist. Suggested: CloudWatch metric
  filters on the runtime log group surfacing `request.received`,
  `harness.boot`, error patterns. Consider X-Ray traces for the
  bedrock-runtime call chain. Latency metrics: `cold-start` log line
  already includes `refresh_secrets / create_model / build_tools /
  load_prompt / create_agent` timings — easy to extract.
- **STS credentials in CI.** Sandbox uses STS session tokens (1-12 h).
  Production CI should use IAM Roles Anywhere or OIDC federation
  (GitHub OIDC, GitLab OIDC) so the runner assumes the deployment role
  with no long-lived secret in the runner config.
- **IAM `Resource: "*"` on bedrock and s3files validation actions.**
  Tighten if AWS supports resource-level scoping on these actions in a
  later API version. Today the `*` is forced by the API.
- **Disaster recovery.** What happens if the AgentCore service has an
  outage? No fallback today. Consider a multi-region active-passive
  topology if SLA matters. Note that S3 Files is regional and cannot
  cross VPCs/accounts.
- **Container image scanning.** ECR has scan-on-push. Plug into your
  vulnerability dashboards before promoting `:latest` to prod.
- **Secrets management.** Sandbox uses static env vars on the runtime.
  Production should pull from Secrets Manager or Parameter Store at
  boot — the agent harness already supports `file:/path` references in
  its TOML config (CSI Secrets Store driver pattern).

---

## 7. Pointers into the source repo

- `scripts/06-setup-s3files.sh` — idempotent provisioning script for
  the bucket / S3 Files / mount targets / access point. Read this for
  the exact AWS CLI calls and order.
- `scripts/07-setup-vpc-endpoint.sh` — provisions all four interface
  endpoints + the S3 gateway endpoint and their shared SG.
- `scripts/04-deploy-agentcore.sh` — `update-agent-runtime` invocation
  with all required flags wired.
- `scripts/00-config.sh` — single source of truth for resource IDs in
  the sandbox; the variable names map 1:1 to the Terraform variables.
- `docs/plans/2026-06-07-s3files-session-storage.md` — original
  implementation plan (architecture rationale + per-task steps).
- `docs/plans/2026-06-07-vpc-endpoint-bedrock-fix.md` — VPC-endpoint
  fix plan with the empirical investigation that uncovered gotcha #4.

---

**Open this for review. The platform team can stand up the resource
graph in Terraform from §3 and harden it against §5/§6 before
green-lighting use cases beyond the sandbox.**
