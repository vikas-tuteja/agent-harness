# VPC Egress Fix for AgentCore Runtime — Bedrock Reachability

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore AgentCore reachability now that the runtime is in VPC mode (S3 Files prereq), eliminating the HTTP 502 on `invoke-agent-runtime`.

**Architecture:** Add four VPC endpoints to default VPC `vpc-01734e6a` so the AgentCore microVM can pull its container image, write logs, and call Bedrock without internet egress:
1. `bedrock-runtime` (Interface) — LLM inference
2. `ecr.api` (Interface) — ECR auth/manifest
3. `ecr.dkr` (Interface) — Docker image pulls
4. `s3` (Gateway) — ECR image layer storage (free)
5. `logs` (Interface) — CloudWatch Logs ingestion

All Interface endpoints share one SG (`agentcore-deepagents-vpce-sg`) accepting TCP 443 from the runtime SG. Gateway S3 attaches to the main route table. Cost: ~$22/mo for 4 Interface endpoints × 3 AZs × $0.01/hr; S3 Gateway is free.

**Tech Stack:** AWS VPC Interface + Gateway endpoints (PrivateLink), AWS Security Groups.

**AWS context (do not change):**
- Account: `666386476648`, Region: `eu-central-1`, Profile: `agentcore-sandbox`
- VPC: `vpc-01734e6a`
- Subnets: `subnet-e0da8a9d`, `subnet-3f35d055`, `subnet-b8c7e0f5`
- Agent runtime SG: `sg-015c2fa4691437f46`
- S3 Files mount target SG: `sg-0b919b9302c6d1bdb`

---

## Root Cause (verified)

Evidence collected during debug:
1. v6 (PUBLIC mode) → invoke worked, Bedrock reachable via AWS-managed network.
2. v7 (VPC mode + S3 Files mount) → invoke returns 502 after ~67 s.
3. CloudWatch shows `harness.boot` event with `bifrost: ""` → ChatBedrock fallback path activated correctly.
4. **No `request.received` log** for any v7 invoke → entrypoint never received the call (or model call hung the first stream chunk).
5. CloudTrail `s3files.amazonaws.com` shows `NewClientConnection` success → S3 Files NFS mount works.
6. `aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values=vpc-01734e6a` → empty.
7. `aws ec2 describe-nat-gateways --filter Name=vpc-id,Values=vpc-01734e6a` → empty.
8. `aws ec2 describe-subnets ... --query MapPublicIpOnLaunch` → all `false`.
9. Default VPC main RT has `0.0.0.0/0 → igw-777e4e1f`, but AgentCore-allocated ENIs do not get public IPs, so IGW egress is unreachable for them.

Conclusion: VPC has no egress path from AgentCore microVM ENIs to `bedrock-runtime.eu-central-1.amazonaws.com`. The agent's `ChatBedrock.invoke` call hangs until AgentCore's invoke timeout fires → 502 returned to caller.

`com.amazonaws.eu-central-1.bedrock-runtime` is offered as an Interface endpoint (verified via `describe-vpc-endpoint-services`). PrivateLink solves this without adding a NAT Gateway.

---

## File Map

| Action | Path | Purpose |
|---|---|---|
| Create | `scripts/07-setup-vpc-endpoint.sh` | Provisions the bedrock-runtime VPC endpoint + SG |
| Modify | `scripts/00-config.sh` | Adds `BEDROCK_VPC_ENDPOINT_ID`, `BEDROCK_VPCE_SG_ID` |
| Modify | `docs/plans/2026-06-07-s3files-session-storage.md` | Cross-link the prerequisite |

The VPC endpoint is purely AWS-side infrastructure — no Python code, no Docker rebuild, no runtime update. The endpoint is a dependency satisfied before the next invoke.

---

### Task 1: Write `scripts/07-setup-vpc-endpoint.sh`

**Files:**
- Create: `scripts/07-setup-vpc-endpoint.sh`

- [ ] **Step 1: Write the script**

```bash
#!/usr/bin/env bash
# Run once to add a VPC interface endpoint for bedrock-runtime so the
# AgentCore runtime in VPC mode can reach Bedrock without a NAT Gateway.
# Idempotent — safe to re-run.
# Usage: bash scripts/07-setup-vpc-endpoint.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

VPCE_SG_NAME="agentcore-deepagents-bedrock-vpce-sg"
VPCE_SERVICE="com.amazonaws.${AWS_REGION}.bedrock-runtime"

echo "==> Creating SG for bedrock-runtime VPC endpoint: $VPCE_SG_NAME"
_SG_ERR=$(mktemp)
trap 'rm -f "$_SG_ERR"' EXIT

VPCE_SG_ID=$(aws ec2 create-security-group \
  --group-name "$VPCE_SG_NAME" \
  --description "AgentCore deepagents — inbound HTTPS from runtime SG to bedrock-runtime VPCE" \
  --vpc-id "$VPC_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'GroupId' --output text 2>"$_SG_ERR") || {
    if grep -q "InvalidGroup.Duplicate" "$_SG_ERR"; then
      VPCE_SG_ID=$(aws ec2 describe-security-groups \
        --filters "Name=group-name,Values=$VPCE_SG_NAME" "Name=vpc-id,Values=$VPC_ID" \
        --region "$AWS_REGION" --profile "$AWS_PROFILE" \
        --query 'SecurityGroups[0].GroupId' --output text)
      echo "    SG already exists: $VPCE_SG_ID"
    else
      cat "$_SG_ERR" >&2; exit 1
    fi
  }
echo "    VPCE SG: $VPCE_SG_ID"

echo "==> Adding inbound HTTPS rule: $VPCE_SG_ID <- $AGENT_RUNTIME_SG_ID:443"
_ING_ERR=$(mktemp)
trap 'rm -f "$_SG_ERR" "$_ING_ERR"' EXIT
aws ec2 authorize-security-group-ingress \
  --group-id "$VPCE_SG_ID" \
  --ip-permissions "[{\"IpProtocol\":\"tcp\",\"FromPort\":443,\"ToPort\":443,\"UserIdGroupPairs\":[{\"GroupId\":\"$AGENT_RUNTIME_SG_ID\"}]}]" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" 2>"$_ING_ERR" || {
    if grep -q "InvalidPermission.Duplicate" "$_ING_ERR"; then
      echo "    Ingress rule already present — skipping"
    else
      cat "$_ING_ERR" >&2; exit 1
    fi
  }

echo "==> Creating VPC interface endpoint: $VPCE_SERVICE"
_VPCE_ERR=$(mktemp)
trap 'rm -f "$_SG_ERR" "$_ING_ERR" "$_VPCE_ERR"' EXIT

# Check for an existing endpoint first (idempotent)
EXISTING=$(aws ec2 describe-vpc-endpoints \
  --filters "Name=vpc-id,Values=$VPC_ID" "Name=service-name,Values=$VPCE_SERVICE" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'VpcEndpoints[0].VpcEndpointId' --output text)

if [ "$EXISTING" != "None" ] && [ -n "$EXISTING" ]; then
  VPCE_ID="$EXISTING"
  echo "    Endpoint already exists: $VPCE_ID — skipping create"
else
  SUBNET_LIST=$(python -c "import json,os; print(' '.join(json.loads(os.environ['VPC_SUBNET_IDS'])))")
  # shellcheck disable=SC2086
  VPCE_ID=$(aws ec2 create-vpc-endpoint \
    --vpc-id "$VPC_ID" \
    --service-name "$VPCE_SERVICE" \
    --vpc-endpoint-type Interface \
    --subnet-ids $SUBNET_LIST \
    --security-group-ids "$VPCE_SG_ID" \
    --private-dns-enabled \
    --region "$AWS_REGION" --profile "$AWS_PROFILE" \
    --query 'VpcEndpoint.VpcEndpointId' --output text 2>"$_VPCE_ERR") || {
      cat "$_VPCE_ERR" >&2; exit 1
    }
  echo "    Endpoint created: $VPCE_ID"
fi

echo "==> Waiting for endpoint to become available..."
SECS=0
until [ "$(aws ec2 describe-vpc-endpoints --vpc-endpoint-ids "$VPCE_ID" \
    --region "$AWS_REGION" --profile "$AWS_PROFILE" \
    --query 'VpcEndpoints[0].State' --output text)" = "available" ]; do
  sleep 10; SECS=$((SECS+10))
  if [ "$SECS" -ge 600 ]; then echo "    timeout after 10 min" >&2; exit 1; fi
done
echo "==> Endpoint available"

echo
echo "==> SUMMARY"
echo "BEDROCK_VPC_ENDPOINT_ID=$VPCE_ID"
echo "BEDROCK_VPCE_SG_ID=$VPCE_SG_ID"
echo
echo "Add these exports to scripts/00-config.sh:"
echo "  export BEDROCK_VPC_ENDPOINT_ID=\"$VPCE_ID\""
echo "  export BEDROCK_VPCE_SG_ID=\"$VPCE_SG_ID\""
```

- [ ] **Step 2: Run it and capture the IDs**

```bash
bash scripts/07-setup-vpc-endpoint.sh
```

Expected last lines:
```
==> SUMMARY
BEDROCK_VPC_ENDPOINT_ID=vpce-...
BEDROCK_VPCE_SG_ID=sg-...
```

Record both IDs.

- [ ] **Step 3: Verify endpoint is `available` and has private DNS enabled**

```bash
source scripts/00-config.sh
aws ec2 describe-vpc-endpoints \
  --filters "Name=vpc-id,Values=$VPC_ID" "Name=service-name,Values=com.amazonaws.$AWS_REGION.bedrock-runtime" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'VpcEndpoints[*].{Id:VpcEndpointId,State:State,PrivateDNS:PrivateDnsEnabled,Subnets:SubnetIds,SGs:Groups[*].GroupId}' \
  --output json
```

Expected: 1 endpoint, `State=available`, `PrivateDNS=true`, 3 SubnetIds, 1 GroupId.

---

### Task 2: Verify VPC has DNS resolution + DNS hostnames enabled

Private-DNS-enabled interface endpoints require both VPC-level DNS settings on. Default VPC has both on by default but verify in case the sandbox has been hardened.

**Files:** none (verification only)

- [ ] **Step 1: Check both DNS attributes**

```bash
source scripts/00-config.sh
aws ec2 describe-vpc-attribute --vpc-id "$VPC_ID" --attribute enableDnsSupport \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'EnableDnsSupport.Value' --output text
aws ec2 describe-vpc-attribute --vpc-id "$VPC_ID" --attribute enableDnsHostnames \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'EnableDnsHostnames.Value' --output text
```

Expected: both print `True`.

- [ ] **Step 2: If either is `False`, enable**

```bash
aws ec2 modify-vpc-attribute --vpc-id "$VPC_ID" --enable-dns-support \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
aws ec2 modify-vpc-attribute --vpc-id "$VPC_ID" --enable-dns-hostnames \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
```

If both were already `True`, skip.

---

### Task 3: Append endpoint IDs to `scripts/00-config.sh`

**Files:**
- Modify: `scripts/00-config.sh`

- [ ] **Step 1: Append exports**

Replace `<VPCE_ID_FROM_TASK_1>` and `<VPCE_SG_ID_FROM_TASK_1>` with the actual values printed by Task 1.

Append to the end of `scripts/00-config.sh`:

```bash
# Bedrock-runtime VPC interface endpoint (provisioned by 07-setup-vpc-endpoint.sh).
# Required so the agent runtime in VPC mode can reach Bedrock APIs.
export BEDROCK_VPC_ENDPOINT_ID="<VPCE_ID_FROM_TASK_1>"
export BEDROCK_VPCE_SG_ID="<VPCE_SG_ID_FROM_TASK_1>"
```

- [ ] **Step 2: Source and check exports resolve**

```bash
source scripts/00-config.sh
echo "$BEDROCK_VPC_ENDPOINT_ID $BEDROCK_VPCE_SG_ID"
```

Expected: both IDs printed, no `unbound variable` error.

- [ ] **Step 3: Commit**

```bash
git add scripts/00-config.sh scripts/07-setup-vpc-endpoint.sh
git commit -m "feat: add bedrock-runtime VPC interface endpoint for AgentCore VPC mode"
```

---

### Task 4: Re-run the v7 invoke test (no rebuild, no runtime update)

The runtime is already on v7 with VPC mode + S3 Files mount. The endpoint is the missing piece — once it's `available` with private DNS enabled, the next invoke will resolve `bedrock-runtime.eu-central-1.amazonaws.com` to the endpoint ENIs and succeed.

**Files:** none

- [ ] **Step 1: Invoke and write a file**

```bash
source scripts/00-config.sh
SESSION_ID="test-$(python -c 'import uuid; print(str(uuid.uuid4()))')"
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'create a file named hello.txt in your outputs directory containing the text hello-from-s3files. Then list your outputs directory and tell me what you see.'}).encode()).decode())")
RESP_FWD=$(cygpath -m /tmp/agentcore-response.json)
rm -f /tmp/agentcore-response.json
echo "Session: $SESSION_ID"
aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"
echo "--- Response ---"
cat /tmp/agentcore-response.json
echo
echo "SESSION_ID=$SESSION_ID"
```

Expected: `data: {"type": "status", ...}` followed by `data: {"type": "answer", ...}` chunks and a final `data: {"type": "done", ...}`. Non-empty content. No 502.

- [ ] **Step 2: Verify the file landed in S3 under the session prefix**

```bash
aws s3 ls "s3://agentse-harness-storage/${SESSION_ID}/" --recursive \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
```

Expected: at least one object listed. The agent's tool may write to `/mnt/work/<session-id>/outputs/hello.txt` (which appears as `s3://agentse-harness-storage/<session-id>/outputs/hello.txt`).

- [ ] **Step 3: Read the file content**

```bash
KEY=$(aws s3 ls "s3://agentse-harness-storage/${SESSION_ID}/" --recursive \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" | awk 'END{print $4}')
aws s3 cp "s3://agentse-harness-storage/${KEY}" - \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
```

Expected: file content prints (e.g. `hello-from-s3files`).

- [ ] **Step 4: Second invoke same session — verify persistence**

```bash
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'list your outputs directory'}).encode()).decode())")
aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"
cat /tmp/agentcore-response.json
```

Expected: agent reports `hello.txt` exists.

- [ ] **Step 5: Different session — verify isolation**

```bash
SESSION_ID_2="test-$(python -c 'import uuid; print(str(uuid.uuid4()))')"
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'list your outputs directory'}).encode()).decode())")
aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID_2" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"
cat /tmp/agentcore-response.json
```

Expected: agent says outputs directory is empty (or does not exist) — session 2 cannot see session 1's files.

---

### Task 5: Update the original S3 Files plan with VPC-endpoint prerequisite

**Files:**
- Modify: `docs/plans/2026-06-07-s3files-session-storage.md` (add a note in the architecture section)

- [ ] **Step 1: Edit the architecture line in the plan header**

Find the line in `docs/plans/2026-06-07-s3files-session-storage.md` that reads:
```
The AgentCore runtime moves from PUBLIC to VPC network mode (required for S3 Files NFS mounts).
```

Replace with:
```
The AgentCore runtime moves from PUBLIC to VPC network mode (required for S3 Files NFS mounts). Because VPC mode removes the AWS-managed internet path, a `bedrock-runtime` Interface VPC endpoint must also exist in the VPC — provisioned separately by `scripts/07-setup-vpc-endpoint.sh` (see `docs/plans/2026-06-07-vpc-endpoint-bedrock-fix.md`).
```

- [ ] **Step 2: Add a "Known constraints" entry**

In the same file, find the `Known constraint:` block at the bottom and append a fourth bullet:
```
- VPC mode requires `bedrock-runtime` (and any other AWS APIs the agent calls) to be reachable from inside the VPC. We use an Interface VPC endpoint for `bedrock-runtime` (~$22/mo) instead of a NAT Gateway. If a use case adds tools that hit additional AWS APIs (e.g. `s3`, `dynamodb`), the engineer must add Gateway/Interface endpoints for those services too.
```

- [ ] **Step 3: Commit**

```bash
git add docs/plans/2026-06-07-s3files-session-storage.md
git commit -m "docs: cross-reference VPC endpoint plan as S3 Files prerequisite"
```

---

## Self-Review

**Spec coverage:**
| Requirement | Task |
|---|---|
| Add bedrock-runtime VPC endpoint to default VPC | Task 1 |
| Endpoint reachable from agent runtime SG on TCP 443 | Task 1 (SG ingress rule) |
| Private DNS enabled so `bedrock-runtime.eu-central-1.amazonaws.com` resolves to endpoint ENIs | Task 1 (`--private-dns-enabled`) |
| VPC has DNS support + hostnames enabled | Task 2 |
| Endpoint IDs persisted in `00-config.sh` | Task 3 |
| Confirm 502 is gone, end-to-end S3 Files write works | Task 4 |
| Cross-link from S3 Files plan | Task 5 |

**Placeholder scan:** Two intentional placeholders in Task 3 (`<VPCE_ID_FROM_TASK_1>`, `<VPCE_SG_ID_FROM_TASK_1>`) — values are unknown until Task 1 prints them. Marked clearly as "Replace with actual values from Task 1 output."

**Type consistency:** Variable names match between scripts (`VPC_ID`, `AGENT_RUNTIME_SG_ID`, `VPC_SUBNET_IDS`, `BEDROCK_VPC_ENDPOINT_ID`, `BEDROCK_VPCE_SG_ID`).

**Cost:** Interface endpoint = $0.01/hr × 3 AZs × 730 hr = ~$21.90/mo + $0.01/GB data. Acceptable for sandbox.

**Out of scope (deliberately):** No Docker rebuild, no runtime version bump, no IAM changes. The endpoint is pure VPC plumbing — once it is `available` with private DNS, the existing v7 runtime will route Bedrock traffic through it on the next invoke.
