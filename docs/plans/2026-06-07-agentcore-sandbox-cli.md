# AgentCore Sandbox via AWS CLI — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deploy the deepagents harness container to AWS Bedrock AgentCore in sandbox account `666386476648` (eu-central-1) using only AWS CLI + local shell scripts — no Terraform, no GitLab CI — with a public (non-VPC) endpoint.

**Architecture:** Build a multi-arch (amd64 + arm64) image locally, push to private ECR (`agentse-deepagents`), then provision a new AgentCore agent runtime via AWS CLI. The endpoint uses `networkMode: PUBLIC` (no VPC). Callers authenticate via AWS SigV4 — mandatory for all AgentCore endpoints — using temporary STS credentials from the existing `OPS_CloudAdminEngineer` role (profile `agentcore-sandbox`). No permanent IAM user is needed or allowed. The Python invoke helper uses profile-based boto3 auth that transparently handles the session token.

**Tech Stack:** AWS CLI v2, Docker Desktop + buildx + QEMU, Amazon ECR (private), AWS Bedrock AgentCore Runtime, IAM, Python boto3

---

## Authentication Note

**AgentCore public endpoints always require AWS SigV4 authentication.** "Public" means no VPC/PrivateLink — not unauthenticated.

**Auth approach for this sandbox:**
- Permanent IAM users with access keys are not permitted in this environment
- All programmatic access uses temporary STS credentials (access key + secret + session token)
- Credentials are obtained via corporate SSO → `OPS_CloudAdminEngineer` role → stored in profile `agentcore-sandbox`
- When credentials expire, re-run the SSO login flow and update the profile
- `invoke/invoke_agent.py` uses `boto3.Session(profile_name=...)` — session token handled automatically

---

## Confirmed CLI Commands (verified against live account)

| Operation | Command |
|---|---|
| List runtimes | `aws bedrock-agentcore-control list-agent-runtimes` |
| Create runtime | `aws bedrock-agentcore-control create-agent-runtime` |
| Get runtime | `aws bedrock-agentcore-control get-agent-runtime` |
| Delete runtime | `aws bedrock-agentcore-control delete-agent-runtime` |
| Invoke | `aws bedrock-agentcore invoke-agent-runtime` |
| Runtime ready status | `"status": "READY"` (not `ACTIVE`) |

---

## File Map

```
scripts/
├── 00-config.sh              ← all variables (source before any other script)
├── 01-iam-exec-role.sh       ← create execution role for AgentCore runtime
├── 02-ecr-setup.sh           ← create ECR repo + auth docker
├── 03-build-push.sh          ← buildx multi-arch build + push
├── 04-deploy-agentcore.sh    ← create AgentCore agent runtime
├── 05-invoke-test.sh         ← test invoke via AWS CLI
└── 06-teardown.sh            ← delete all resources (sandbox cleanup)

invoke/
└── invoke_agent.py           ← STS-aware invocation helper (boto3 profile)
```

No changes to `src/`, `Dockerfile`, `pyproject.toml` — app code is untouched.

> **Windows users:** run scripts in Git Bash or WSL2. Each AWS CLI call works natively on PowerShell too — just replace `export` with `$env:` syntax.

---

## Task 1: Prerequisites & config

**Files:**
- Create: `scripts/00-config.sh`

- [ ] **Step 1: Verify AWS CLI profile works**

```bash
aws sts get-caller-identity --profile agentcore-sandbox
```

Expected:
```json
{
    "Account": "666386476648",
    "Arn": "arn:aws:sts::666386476648:assumed-role/OPS_CloudAdminEngineer/..."
}
```

If it fails with `ExpiredTokenException`, re-obtain STS credentials from corporate SSO and re-run:
```bash
aws configure set aws_access_key_id <new-key> --profile agentcore-sandbox
aws configure set aws_secret_access_key <new-secret> --profile agentcore-sandbox
aws configure set aws_session_token <new-token> --profile agentcore-sandbox
```

- [ ] **Step 2: Verify Docker Desktop with buildx**

```bash
docker buildx version
# Expected: github.com/docker/buildx v0.x.x ...
```

- [ ] **Step 3: Create `scripts/00-config.sh`**

```bash
#!/usr/bin/env bash
# Source before every other script: source scripts/00-config.sh

export AWS_PROFILE="agentcore-sandbox"
export AWS_REGION="eu-central-1"
export AWS_ACCOUNT_ID="666386476648"

export ECR_REPO_NAME="agentse-deepagents"
export ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
export IMAGE_TAG="sandbox-local"

export AGENT_NAME="agentse-deepagents-sandbox"
export EXECUTION_ROLE_NAME="agentcore-deepagents-exec-role"

# BIFROST values: sourced from .env (never hardcode here)
# shellcheck disable=SC1091
[ -f "$(dirname "$0")/../.env" ] && source "$(dirname "$0")/../.env"

# Populated after Task 2 and Task 4:
# export EXECUTION_ROLE_ARN="arn:aws:iam::666386476648:role/agentcore-deepagents-exec-role"
# export AGENT_RUNTIME_ID="<id-from-create-agent-runtime>"
```

- [ ] **Step 4: Verify BIFROST vars load**

```bash
source scripts/00-config.sh
echo "BIFROST_BASE_URL=${BIFROST_BASE_URL}"
echo "BIFROST_API_KEY set: $([ -n "${BIFROST_API_KEY:-}" ] && echo yes || echo NO)"
```

Expected: URL printed, API key present.

- [ ] **Step 5: Commit**

```bash
git add scripts/00-config.sh
git commit -m "chore: sandbox config script"
```

---

## Task 2: IAM execution role

**Files:**
- Create: `scripts/01-iam-exec-role.sh`

> No invocation user or role is needed — the caller uses existing `OPS_CloudAdminEngineer` credentials (profile `agentcore-sandbox`) which have admin permissions. Only the **execution role** (what AgentCore assumes to pull and run the container) needs to be created.

- [ ] **Step 1: Write trust policy to `/tmp/`**

```bash
cat > /tmp/agentcore-trust-policy.json << 'EOF'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Service": "bedrock-agentcore.amazonaws.com" },
      "Action": "sts:AssumeRole",
      "Condition": {
        "StringEquals": { "aws:SourceAccount": "666386476648" },
        "ArnLike": { "aws:SourceArn": "arn:aws:bedrock-agentcore:eu-central-1:666386476648:*" }
      }
    }
  ]
}
EOF
```

- [ ] **Step 2: Write permissions policy to `/tmp/`**

```bash
cat > /tmp/agentcore-exec-policy.json << 'EOF'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ECRPrivatePull",
      "Effect": "Allow",
      "Action": [
        "ecr:GetDownloadUrlForLayer",
        "ecr:BatchGetImage",
        "ecr:BatchCheckLayerAvailability",
        "ecr:GetAuthorizationToken"
      ],
      "Resource": "*"
    },
    {
      "Sid": "CloudWatchLogs",
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents",
        "logs:DescribeLogGroups",
        "logs:DescribeLogStreams"
      ],
      "Resource": "arn:aws:logs:eu-central-1:666386476648:log-group:/aws/bedrock-agentcore/runtimes/*:*"
    },
    {
      "Sid": "CloudWatchMetrics",
      "Effect": "Allow",
      "Action": "cloudwatch:PutMetricData",
      "Resource": "*",
      "Condition": { "StringEquals": { "cloudwatch:namespace": "bedrock-agentcore" } }
    },
    {
      "Sid": "AgentCoreWorkloadIdentity",
      "Effect": "Allow",
      "Action": [
        "bedrock-agentcore:GetWorkloadAccessToken",
        "bedrock-agentcore:GetWorkloadAccessTokenForJWT"
      ],
      "Resource": [
        "arn:aws:bedrock-agentcore:eu-central-1:666386476648:workload-identity-directory/default",
        "arn:aws:bedrock-agentcore:eu-central-1:666386476648:workload-identity-directory/default/workload-identity/*"
      ]
    }
  ]
}
EOF
```

- [ ] **Step 3: Create `scripts/01-iam-exec-role.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

echo "==> Creating execution role: $EXECUTION_ROLE_NAME"

EXEC_ROLE_ARN=$(aws iam create-role \
  --role-name "$EXECUTION_ROLE_NAME" \
  --assume-role-policy-document file:///tmp/agentcore-trust-policy.json \
  --profile "$AWS_PROFILE" \
  --query 'Role.Arn' --output text)

aws iam put-role-policy \
  --role-name "$EXECUTION_ROLE_NAME" \
  --policy-name "agentcore-exec-permissions" \
  --policy-document file:///tmp/agentcore-exec-policy.json \
  --profile "$AWS_PROFILE"

echo ""
echo "Execution role ARN: $EXEC_ROLE_ARN"
echo "Add to 00-config.sh:"
echo "  export EXECUTION_ROLE_ARN=\"$EXEC_ROLE_ARN\""
```

- [ ] **Step 4: Run the script**

```bash
source scripts/00-config.sh
bash scripts/01-iam-exec-role.sh
```

Expected: role ARN printed.

- [ ] **Step 5: Update `scripts/00-config.sh`**

Uncomment and fill:

```bash
export EXECUTION_ROLE_ARN="arn:aws:iam::666386476648:role/agentcore-deepagents-exec-role"
```

- [ ] **Step 6: Commit**

```bash
git add scripts/01-iam-exec-role.sh
git commit -m "chore: AgentCore execution role script"
```

---

## Task 3: ECR repository

**Files:**
- Create: `scripts/02-ecr-setup.sh`

- [ ] **Step 1: Create `scripts/02-ecr-setup.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

echo "==> Creating ECR repository: $ECR_REPO_NAME"
aws ecr create-repository \
  --repository-name "$ECR_REPO_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --image-scanning-configuration scanOnPush=false \
  2>/dev/null || echo "(repository already exists — continuing)"

echo "==> Authenticating Docker to ECR"
aws ecr get-login-password --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  | docker login --username AWS --password-stdin "$ECR_REGISTRY"

echo ""
echo "ECR ready: ${ECR_REGISTRY}/${ECR_REPO_NAME}"
```

- [ ] **Step 2: Run the script**

```bash
bash scripts/02-ecr-setup.sh
```

Expected: `Login Succeeded` from Docker.

- [ ] **Step 3: Commit**

```bash
git add scripts/02-ecr-setup.sh
git commit -m "chore: ECR setup script"
```

---

## Task 4: Build & push multi-arch image

**Files:**
- Create: `scripts/03-build-push.sh`

> **Why multi-arch?** AgentCore Runtime runs on AWS Graviton (arm64). A single-arch amd64 image will either be rejected or run under emulation with severe performance degradation.

- [ ] **Step 1: Enable QEMU arm64 emulation (one-time)**

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
```

Expected: output includes `linux/arm64` in supported platforms.

- [ ] **Step 2: Create buildx builder (one-time)**

```bash
docker buildx create --name multiarch --driver docker-container --use
docker buildx inspect --bootstrap
```

Expected: builder named `multiarch` running, platforms include `linux/amd64` and `linux/arm64`.

- [ ] **Step 3: Create `scripts/03-build-push.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

FULL_IMAGE="${ECR_REGISTRY}/${ECR_REPO_NAME}:${IMAGE_TAG}"

echo "==> Re-authenticating Docker to ECR"
aws ecr get-login-password --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  | docker login --username AWS --password-stdin "$ECR_REGISTRY"

echo "==> Building multi-arch image: $FULL_IMAGE"
docker buildx build \
  --platform linux/amd64,linux/arm64 \
  --push \
  -t "$FULL_IMAGE" \
  .

echo "==> Verifying multi-arch manifest"
docker buildx imagetools inspect "$FULL_IMAGE"

echo ""
echo "Pushed: $FULL_IMAGE"
```

- [ ] **Step 4: Run from repo root**

```bash
cd /path/to/agentse-deepagents-harness-ac
bash scripts/03-build-push.sh
```

Expected: build logs for both amd64 and arm64, manifest list shows both platforms. First build takes 15-30 min (arm64 emulation). Subsequent builds use Docker layer cache.

- [ ] **Step 5: Commit**

```bash
git add scripts/03-build-push.sh
git commit -m "chore: multi-arch build and push script"
```

---

## Task 5: Deploy AgentCore agent runtime

**Files:**
- Create: `scripts/04-deploy-agentcore.sh`

- [ ] **Step 1: Create `scripts/04-deploy-agentcore.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

FULL_IMAGE="${ECR_REGISTRY}/${ECR_REPO_NAME}:${IMAGE_TAG}"

echo "==> Creating AgentCore agent runtime: $AGENT_NAME"
echo "    Image: $FULL_IMAGE"
echo "    Role:  $EXECUTION_ROLE_ARN"

RESPONSE=$(aws bedrock-agentcore-control create-agent-runtime \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --agent-runtime-name "$AGENT_NAME" \
  --execution-role-arn "$EXECUTION_ROLE_ARN" \
  --network-configuration '{"networkMode":"PUBLIC"}' \
  --agent-runtime-artifact "{
    \"containerConfiguration\": {
      \"containerUri\": \"${FULL_IMAGE}\",
      \"port\": 8080,
      \"environment\": [
        {\"name\": \"AGENT_NAME\",       \"value\": \"${AGENT_NAME}\"},
        {\"name\": \"BIFROST_BASE_URL\", \"value\": \"${BIFROST_BASE_URL}\"},
        {\"name\": \"BIFROST_API_KEY\",  \"value\": \"${BIFROST_API_KEY}\"},
        {\"name\": \"LOG_FORMAT\",       \"value\": \"json\"},
        {\"name\": \"DOCKER_CONTAINER\", \"value\": \"1\"}
      ]
    }
  }" \
  --output json)

echo "$RESPONSE" | tee /tmp/agentcore-create-response.json

AGENT_ID=$(echo "$RESPONSE" | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d.get('agentRuntimeId','<check /tmp/agentcore-create-response.json>'))")

echo ""
echo "Agent Runtime ID: $AGENT_ID"
echo "Add to 00-config.sh:"
echo "  export AGENT_RUNTIME_ID=\"$AGENT_ID\""
```

- [ ] **Step 2: Run the deploy script**

```bash
source scripts/00-config.sh
bash scripts/04-deploy-agentcore.sh
```

Expected: JSON with `agentRuntimeId`. Note the ID.

- [ ] **Step 3: Poll until READY**

```bash
source scripts/00-config.sh
export AGENT_RUNTIME_ID="<id-from-Step-2>"

while true; do
  STATUS=$(aws bedrock-agentcore-control get-agent-runtime \
    --agent-runtime-id "$AGENT_RUNTIME_ID" \
    --region "$AWS_REGION" \
    --profile "$AWS_PROFILE" \
    --query 'status' --output text 2>/dev/null)
  echo "$(date +%H:%M:%S)  Status: $STATUS"
  [ "$STATUS" = "READY" ] && break
  sleep 15
done
```

Expected: transitions to `READY` within 3-5 minutes.

- [ ] **Step 4: Update `scripts/00-config.sh`**

Uncomment and fill:

```bash
export AGENT_RUNTIME_ID="<id-from-Step-2>"
```

- [ ] **Step 5: Commit**

```bash
git add scripts/00-config.sh scripts/04-deploy-agentcore.sh
git commit -m "chore: AgentCore deploy script"
```

---

## Task 6: Invoke test & Python helper

**Files:**
- Create: `scripts/05-invoke-test.sh`
- Create: `invoke/invoke_agent.py`

- [ ] **Step 1: Create `scripts/05-invoke-test.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

SESSION_ID="test-$(date +%s)"

echo "==> Invoking: $AGENT_RUNTIME_ID  session: $SESSION_ID"

aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --agent-runtime-id "$AGENT_RUNTIME_ID" \
  --session-id "$SESSION_ID" \
  --payload '{"prompt": "say hello and tell me your agent name"}' \
  /tmp/agentcore-response.json

echo "==> Response:"
cat /tmp/agentcore-response.json
```

- [ ] **Step 2: Run CLI invoke test**

```bash
source scripts/00-config.sh
bash scripts/05-invoke-test.sh
```

Expected: JSON response from the agent. If `AccessDeniedException`, the `OPS_CloudAdminEngineer` role may need an explicit AgentCore invoke policy — check with:

```bash
aws iam simulate-principal-policy \
  --policy-source-arn "arn:aws:iam::666386476648:role/OPS_CloudAdminEngineer" \
  --action-names "bedrock-agentcore:InvokeAgentRuntime" \
  --resource-arns "*" \
  --profile agentcore-sandbox
```

- [ ] **Step 3: Create `invoke/invoke_agent.py`**

```python
"""
Invoke AWS Bedrock AgentCore Runtime using STS profile credentials.

Usage:
    python invoke/invoke_agent.py "your prompt here"

Required env vars:
    AGENT_RUNTIME_ID   - runtime ID from 00-config.sh
    AWS_REGION         - e.g. eu-central-1

Optional env vars:
    AWS_PROFILE        - defaults to 'agentcore-sandbox'
"""
import json
import os
import sys
import uuid

import boto3


def invoke(prompt: str, session_id: str | None = None) -> dict:
    session_id = session_id or str(uuid.uuid4())
    profile = os.environ.get("AWS_PROFILE", "agentcore-sandbox")
    region = os.environ.get("AWS_REGION", "eu-central-1")
    agent_runtime_id = os.environ["AGENT_RUNTIME_ID"]

    boto_session = boto3.Session(profile_name=profile, region_name=region)
    client = boto_session.client("bedrock-agentcore")

    response = client.invoke_agent_runtime(
        agentRuntimeId=agent_runtime_id,
        sessionId=session_id,
        payload=json.dumps({"prompt": prompt}).encode(),
    )

    body = response["body"].read()
    return json.loads(body)


if __name__ == "__main__":
    prompt = " ".join(sys.argv[1:]) or "say hello"
    result = invoke(prompt)
    print(json.dumps(result, indent=2))
```

- [ ] **Step 4: Install boto3 and test**

```bash
pip install boto3   # or: uv pip install boto3

AGENT_RUNTIME_ID=<agent-runtime-id> \
AWS_REGION=eu-central-1 \
python invoke/invoke_agent.py "what tools do you have available?"
```

Expected: JSON with the agent's response.

- [ ] **Step 5: Commit**

```bash
git add scripts/05-invoke-test.sh invoke/invoke_agent.py
git commit -m "chore: invoke test scripts and Python STS-aware helper"
```

---

## Task 7: Teardown script

**Files:**
- Create: `scripts/06-teardown.sh`

- [ ] **Step 1: Create `scripts/06-teardown.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

echo "==> WARNING: Deletes all sandbox resources. Ctrl-C to abort."
sleep 5

echo "==> Deleting AgentCore agent runtime: $AGENT_RUNTIME_ID"
aws bedrock-agentcore-control delete-agent-runtime \
  --agent-runtime-id "$AGENT_RUNTIME_ID" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" || true

echo "==> Deleting ECR image: $IMAGE_TAG"
aws ecr batch-delete-image \
  --repository-name "$ECR_REPO_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --image-ids imageTag="$IMAGE_TAG" || true

echo "==> Deleting IAM execution role: $EXECUTION_ROLE_NAME"
aws iam delete-role-policy \
  --role-name "$EXECUTION_ROLE_NAME" \
  --policy-name "agentcore-exec-permissions" \
  --profile "$AWS_PROFILE" || true
aws iam delete-role \
  --role-name "$EXECUTION_ROLE_NAME" \
  --profile "$AWS_PROFILE" || true

echo "Teardown complete."
```

- [ ] **Step 2: Commit**

```bash
git add scripts/06-teardown.sh
git commit -m "chore: sandbox teardown script"
```

---

## Credential Refresh (when STS token expires)

STS credentials from the corporate SSO session expire (typically 1-8 hours). When `aws sts get-caller-identity` returns `ExpiredTokenException`, obtain fresh credentials and run:

```bash
aws configure set aws_access_key_id <new-key> --profile agentcore-sandbox
aws configure set aws_secret_access_key <new-secret> --profile agentcore-sandbox
aws configure set aws_session_token <new-token> --profile agentcore-sandbox
```

Then re-source `scripts/00-config.sh` and continue.

---

## Verification Checklist

```
[ ] aws sts get-caller-identity --profile agentcore-sandbox → Account: 666386476648
[ ] ECR repo exists: aws ecr describe-repositories --repository-names agentse-deepagents
[ ] Multi-arch manifest: docker buildx imagetools inspect 666386476648.dkr.ecr.eu-central-1.amazonaws.com/agentse-deepagents:sandbox-local
      → shows linux/amd64 AND linux/arm64
[ ] Runtime status READY: aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <id>
[ ] CLI invoke returns agent response (Task 6 Step 2)
[ ] Python helper returns agent response (Task 6 Step 4)
```
