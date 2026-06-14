# S3 Files Session Storage for AgentCore Runtime

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Mount an S3-backed POSIX filesystem into the AgentCore runtime so every invocation's working files are stored in S3 under a `<runtime-session-id>/` prefix.

**Architecture:** Create S3 bucket `agentse-harness-storage` and an Amazon S3 Files file system backed by it, then mount it at `/mnt/work` via AgentCore's `filesystemConfigurations`. S3 Files provides full POSIX semantics over NFS; writes sync bidirectionally to the bucket. Each invocation computes session-scoped subdirs (`/mnt/work/<session-id>/uploads`, `/outputs`, `/tool_results`) so sessions are isolated within the shared filesystem. The AgentCore runtime moves from PUBLIC to VPC network mode (required for S3 Files NFS mounts).

**Tech Stack:** AWS S3 Files, AWS S3, AWS VPC (default VPC `vpc-01734e6a`), IAM, AWS Bedrock AgentCore Control Plane, Python/Pydantic v2

**AWS context (do not change these):**
- Account: `666386476648`, Region: `eu-central-1`, Profile: `agentcore-sandbox`
- Runtime ID: `agentse_deepagents_sandbox-LmQTjuBET1`
- Execution role ARN: `arn:aws:iam::666386476648:role/agentcore-deepagents-exec-role`
- VPC: `vpc-01734e6a` (172.31.0.0/16)
- Subnets (one per AZ):
  - `subnet-e0da8a9d` (eu-central-1b / euc1-az3, 172.31.32.0/20)
  - `subnet-3f35d055` (eu-central-1a / euc1-az2, 172.31.16.0/20)
  - `subnet-b8c7e0f5` (eu-central-1c / euc1-az1, 172.31.0.0/20)
- All AWS CLI commands use `--region eu-central-1 --profile agentcore-sandbox`
- Auth is STS session token only (no permanent IAM user). If session expires: `aws sso login --profile agentcore-sandbox` or re-run `aws configure` with fresh STS tokens.

---

## File Map

| Action | Path |
|---|---|
| Create | `scripts/06-setup-s3files.sh` |
| Modify | `scripts/00-config.sh` |
| Modify | `scripts/04-deploy-agentcore.sh` |
| Modify | `deepagents.toml` |
| Modify | `src/agentse_deepagent/entrypoint.py` |
| Create | `tests/test_session_paths.py` |

---

### Task 1: Create S3 bucket `agentse-harness-storage`

**Files:**
- Create: `scripts/06-setup-s3files.sh` (start of this file; later tasks append to it)

- [ ] **Step 1: Write the script header and create the S3 bucket**

```bash
#!/usr/bin/env bash
# Run once to provision all S3 Files infrastructure for the AgentCore sandbox.
# Usage: bash scripts/06-setup-s3files.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

BUCKET_NAME="agentse-harness-storage"

echo "==> Creating S3 bucket: $BUCKET_NAME"
aws s3api create-bucket \
  --bucket "$BUCKET_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --create-bucket-configuration LocationConstraint="$AWS_REGION"

# Block all public access
aws s3api put-public-access-block \
  --bucket "$BUCKET_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"

echo "==> Bucket created: s3://$BUCKET_NAME"
```

- [ ] **Step 2: Run it and verify**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: `==> Bucket created: s3://agentse-harness-storage`

If you get `BucketAlreadyOwnedByYou`, the bucket already exists — that's fine, continue.

---

### Task 2: Create S3 Files service IAM role

S3 Files needs an IAM role it can assume to read/write the backing S3 bucket. This is separate from the AgentCore execution role.

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append IAM role creation to the script**

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
S3FILES_ROLE_NAME="agentcore-deepagents-s3files-role"
BUCKET_NAME="agentse-harness-storage"

echo "==> Creating S3 Files service role: $S3FILES_ROLE_NAME"

TRUST_DOC=$(python -c "import json; print(json.dumps({
  'Version': '2012-10-17',
  'Statement': [{
    'Effect': 'Allow',
    'Principal': {'Service': 's3files.amazonaws.com'},
    'Action': 'sts:AssumeRole'
  }]
}))")

aws iam create-role \
  --role-name "$S3FILES_ROLE_NAME" \
  --assume-role-policy-document "$TRUST_DOC" \
  --profile "$AWS_PROFILE" \
  --output text --query 'Role.Arn'

S3FILES_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/${S3FILES_ROLE_NAME}"

POLICY_DOC=$(python -c "import json; bucket='${BUCKET_NAME}'; print(json.dumps({
  'Version': '2012-10-17',
  'Statement': [
    {
      'Effect': 'Allow',
      'Action': ['s3:GetObject','s3:PutObject','s3:DeleteObject'],
      'Resource': f'arn:aws:s3:::{bucket}/*'
    },
    {
      'Effect': 'Allow',
      'Action': 's3:ListBucket',
      'Resource': f'arn:aws:s3:::{bucket}'
    }
  ]
}))")

aws iam put-role-policy \
  --role-name "$S3FILES_ROLE_NAME" \
  --policy-name "S3FilesAccess" \
  --policy-document "$POLICY_DOC" \
  --profile "$AWS_PROFILE"

echo "==> S3 Files role created: $S3FILES_ROLE_ARN"
```

- [ ] **Step 2: Run and verify**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: `==> S3 Files role created: arn:aws:iam::666386476648:role/agentcore-deepagents-s3files-role`

If `EntityAlreadyExists`: role was created in a prior run — skip (the script will error). Either add `--output ignore` guard or re-run only the new steps. To re-run specific steps, comment out earlier sections temporarily.

---

### Task 3: Create S3 Files file system

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append S3 Files file system creation**

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
S3FILES_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/agentcore-deepagents-s3files-role"
BUCKET_NAME="agentse-harness-storage"
BUCKET_ARN="arn:aws:s3:::${BUCKET_NAME}"

echo "==> Creating S3 Files file system backed by s3://$BUCKET_NAME"
FS_ID=$(aws s3files create-file-system \
  --bucket "$BUCKET_ARN" \
  --role-arn "$S3FILES_ROLE_ARN" \
  --accept-bucket-warning \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --output text --query 'fileSystem.fileSystemId')

echo "==> S3 Files file system created: $FS_ID"
echo "    ARN: arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/${FS_ID}"

# Wait for available
echo "==> Waiting for file system to become available..."
until [ "$(aws s3files describe-file-system --file-system-id "$FS_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --output text --query 'fileSystem.status')" = "available" ]; do sleep 5; done
echo "==> File system available: $FS_ID"
```

- [ ] **Step 2: Run and note the file system ID**

```bash
bash scripts/06-setup-s3files.sh
```

Expected output contains: `==> File system available: fs-0...`

Record the `fs-<id>` value — needed in later steps.

---

### Task 4: Create security groups for NFS (port 2049)

S3 Files mounts over NFSv4.2 on TCP port 2049. The AgentCore runtime microVM needs outbound access to the mount target security group.

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append security group creation**

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
VPC_ID="vpc-01734e6a"
AGENT_SG_NAME="agentcore-deepagents-runtime-sg"
MOUNT_SG_NAME="agentcore-deepagents-s3files-mt-sg"

echo "==> Creating agent runtime security group: $AGENT_SG_NAME"
AGENT_SG_ID=$(aws ec2 create-security-group \
  --group-name "$AGENT_SG_NAME" \
  --description "AgentCore deepagents runtime — outbound NFS to S3 Files" \
  --vpc-id "$VPC_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --output text --query 'GroupId')
echo "    Agent SG: $AGENT_SG_ID"

echo "==> Creating S3 Files mount target security group: $MOUNT_SG_NAME"
MOUNT_SG_ID=$(aws ec2 create-security-group \
  --group-name "$MOUNT_SG_NAME" \
  --description "S3 Files mount targets for agentcore-deepagents — inbound NFS" \
  --vpc-id "$VPC_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --output text --query 'GroupId')
echo "    Mount SG: $MOUNT_SG_ID"

echo "==> Adding outbound NFS rule: $AGENT_SG_ID -> $MOUNT_SG_ID:2049"
aws ec2 authorize-security-group-egress \
  --group-id "$AGENT_SG_ID" \
  --ip-permissions "[{\"IpProtocol\":\"tcp\",\"FromPort\":2049,\"ToPort\":2049,\"UserIdGroupPairs\":[{\"GroupId\":\"$MOUNT_SG_ID\"}]}]" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"

echo "==> Adding inbound NFS rule: $MOUNT_SG_ID <- $AGENT_SG_ID:2049"
aws ec2 authorize-security-group-ingress \
  --group-id "$MOUNT_SG_ID" \
  --ip-permissions "[{\"IpProtocol\":\"tcp\",\"FromPort\":2049,\"ToPort\":2049,\"UserIdGroupPairs\":[{\"GroupId\":\"$AGENT_SG_ID\"}]}]" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"

echo "==> Security groups ready: agent=$AGENT_SG_ID  mount=$MOUNT_SG_ID"
```

- [ ] **Step 2: Run and record the two security group IDs**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: Two SG IDs printed, e.g. `agent=sg-0abc123  mount=sg-0def456`

---

### Task 5: Create S3 Files mount targets in all 3 AZs

Mount targets must be in the same AZs as the AgentCore runtime subnets.

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append mount target creation**

Replace `FS_ID_HERE` and `MOUNT_SG_ID_HERE` with the actual values from Tasks 3 and 4 before running.

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
# Replace with values from Task 3 and Task 4 outputs
FS_ID="FS_ID_HERE"
MOUNT_SG_ID="MOUNT_SG_ID_HERE"

SUBNETS=("subnet-e0da8a9d" "subnet-3f35d055" "subnet-b8c7e0f5")

for SUBNET in "${SUBNETS[@]}"; do
  echo "==> Creating mount target in subnet $SUBNET"
  MT_ID=$(aws s3files create-mount-target \
    --file-system-id "$FS_ID" \
    --subnet-id "$SUBNET" \
    --security-groups "[\"$MOUNT_SG_ID\"]" \
    --region "$AWS_REGION" --profile "$AWS_PROFILE" \
    --output text --query 'mountTarget.mountTargetId')
  echo "    Mount target created: $MT_ID (subnet $SUBNET)"
done

echo "==> Waiting for all mount targets to become available..."
until [ "$(aws s3files list-mount-targets --file-system-id "$FS_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'length(mountTargets[?status!=`available`])' --output text)" = "0" ]; do sleep 10; done
echo "==> All mount targets available"
```

- [ ] **Step 2: Run and verify all mount targets are available**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: `==> All mount targets available`

- [ ] **Step 3: Verify**

```bash
aws s3files list-mount-targets --file-system-id "FS_ID_HERE" \
  --region eu-central-1 --profile agentcore-sandbox \
  --query 'mountTargets[*].{Subnet:subnetId,Status:status,AZ:availabilityZoneId}' --output table
```

Expected: 3 rows, all status `available`, one per AZ (euc1-az1, euc1-az2, euc1-az3).

---

### Task 6: Create S3 Files access point

The access point specifies the POSIX identity (UID/GID 1000:1000 — matches the container user from Dockerfile line 61) and root directory inside the file system.

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append access point creation**

Replace `FS_ID_HERE` with the actual file system ID.

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
FS_ID="FS_ID_HERE"

echo "==> Creating S3 Files access point (UID/GID 1000:1000, root=/)"
AP_ARN=$(aws s3files create-access-point \
  --file-system-id "$FS_ID" \
  --posix-user '{"uid":1000,"gid":1000}' \
  --root-directory '{"path":"/"}' \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --output text --query 'accessPoint.accessPointArn')

echo "==> Access point created: $AP_ARN"
```

- [ ] **Step 2: Run and record the access point ARN**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: `==> Access point created: arn:aws:s3files:eu-central-1:666386476648:file-system/fs-.../access-point/fsap-...`

Record the full ARN — needed in Tasks 7, 8, and 9.

---

### Task 7: Add S3 Files IAM permissions to execution role

The AgentCore execution role needs `s3files:ClientMount`, `s3files:ClientWrite`, and `s3files:GetAccessPoint` scoped to the new access point.

**Files:**
- Modify: `scripts/06-setup-s3files.sh` (append)

- [ ] **Step 1: Append IAM policy update**

Replace `FS_ID_HERE` and `AP_ID_HERE` with actual values.

Add the following to the END of `scripts/06-setup-s3files.sh`:

```bash
FS_ID="FS_ID_HERE"
AP_ID="AP_ID_HERE"   # just the fsap-... part, no full ARN
FS_ARN="arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/${FS_ID}"
AP_ARN="arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/${FS_ID}/access-point/${AP_ID}"

POLICY_DOC=$(python -c "import json; print(json.dumps({
  'Version': '2012-10-17',
  'Statement': [{
    'Sid': 'S3FilesMount',
    'Effect': 'Allow',
    'Action': [
      's3files:ClientMount',
      's3files:ClientWrite',
      's3files:GetAccessPoint'
    ],
    'Resource': '${FS_ARN}',
    'Condition': {
      'ArnEquals': {
        's3files:AccessPointArn': '${AP_ARN}'
      }
    }
  }]
}))")

aws iam put-role-policy \
  --role-name "agentcore-deepagents-exec-role" \
  --policy-name "S3FilesClientMount" \
  --policy-document "$POLICY_DOC" \
  --profile "$AWS_PROFILE"

echo "==> IAM policy S3FilesClientMount added to agentcore-deepagents-exec-role"
```

- [ ] **Step 2: Run and verify**

```bash
bash scripts/06-setup-s3files.sh
```

Expected: `==> IAM policy S3FilesClientMount added to agentcore-deepagents-exec-role`

- [ ] **Step 3: Confirm policy was attached**

```bash
aws iam get-role-policy \
  --role-name agentcore-deepagents-exec-role \
  --policy-name S3FilesClientMount \
  --profile agentcore-sandbox \
  --query 'PolicyDocument' --output json
```

Expected: JSON with `s3files:ClientMount`, `s3files:ClientWrite`, `s3files:GetAccessPoint`.

---

### Task 8: Write tests for session-scoped path helper

TDD first: write and run the tests before touching `entrypoint.py`.

**Files:**
- Create: `tests/test_session_paths.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_session_paths.py`:

```python
"""Tests for _session_paths helper in entrypoint.py."""
import pytest
from agentse_deepagent.config import PathsCfg


def _make_paths(base: str = "/mnt/work") -> PathsCfg:
    return PathsCfg(
        home=base,
        uploads=f"{base}/uploads",
        outputs=f"{base}/outputs",
        tool_results=f"{base}/tool_results",
        artifact_root=base,
        skills_shared="/skills",
        skills_agent="/skills",
        skills_scratchpad=f"{base}/skills-scratchpad",
    )


def test_session_paths_scopes_home():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.home == "/mnt/work/abc-123"


def test_session_paths_scopes_uploads():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.uploads == "/mnt/work/abc-123/uploads"


def test_session_paths_scopes_outputs():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.outputs == "/mnt/work/abc-123/outputs"


def test_session_paths_scopes_tool_results():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.tool_results == "/mnt/work/abc-123/tool_results"


def test_session_paths_scopes_artifact_root():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.artifact_root == "/mnt/work/abc-123"


def test_session_paths_scopes_scratchpad():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp.skills_scratchpad == "/mnt/work/abc-123/skills-scratchpad"


def test_session_paths_does_not_scope_shared_skills():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    # skills_shared and skills_agent are read-only shared mounts — not session-scoped
    assert sp.skills_shared == "/skills"
    assert sp.skills_agent == "/skills"


def test_session_paths_returns_new_instance():
    from agentse_deepagent.entrypoint import _session_paths
    paths = _make_paths()
    sp = _session_paths(paths, "abc-123")
    assert sp is not paths
    assert paths.home == "/mnt/work"  # original unchanged
```

- [ ] **Step 2: Run to confirm failure**

```bash
uv run pytest tests/test_session_paths.py -v
```

Expected: `ImportError` — `_session_paths` does not exist yet.

---

### Task 9: Add `_session_paths` to entrypoint.py and wire it in

**Files:**
- Modify: `src/agentse_deepagent/entrypoint.py`

- [ ] **Step 1: Add the `_session_paths` helper function**

After the import block (after line `from .uploads import write_inline_files`), add:

```python
from .config import PathsCfg


def _session_paths(paths: PathsCfg, session_id: str) -> PathsCfg:
    """Return a copy of paths where writable dirs are scoped under <home>/<session_id>.

    skills_shared and skills_agent are read-only shared mounts — kept unchanged.
    """
    base = paths.home
    sid = session_id
    return paths.model_copy(update={
        "home": f"{base}/{sid}",
        "uploads": f"{base}/{sid}/uploads",
        "outputs": f"{base}/{sid}/outputs",
        "tool_results": f"{base}/{sid}/tool_results",
        "artifact_root": f"{base}/{sid}",
        "skills_scratchpad": f"{base}/{sid}/skills-scratchpad",
    })
```

- [ ] **Step 2: Wire session_paths into `invoke_impl`**

In `invoke_impl`, immediately after `sid_in = resolve_session_id(payload)` (line ~53), add:

```python
    session_paths = _session_paths(cfg.paths, sid_in or request_id)
```

Then replace the two uses of `cfg.paths` with `session_paths`:

Line ~72: change
```python
        upload_paths = write_inline_files(cfg.paths, files)
```
to
```python
        upload_paths = write_inline_files(session_paths, files)
```

Line ~139: change
```python
            async for event in stream_agent_response(
                session_agent,
                session["messages"],
                session["seen_ids"],
                cfg.paths,
                request_id=request_id,
            ):
```
to
```python
            async for event in stream_agent_response(
                session_agent,
                session["messages"],
                session["seen_ids"],
                session_paths,
                request_id=request_id,
            ):
```

Also replace the `cfg` passed to `store.get_or_create` with a session-scoped copy so the agent's system prompt shows the correct paths. Change line ~85:

```python
    sid, session, build_timings = store.get_or_create(
        sid_in,
        cfg=cfg,
        model_override=model_override,
        history=history if not existed else None,
    )
```
to
```python
    session_cfg = cfg.model_copy(update={"paths": session_paths})
    sid, session, build_timings = store.get_or_create(
        sid_in,
        cfg=session_cfg,
        model_override=model_override,
        history=history if not existed else None,
    )
```

- [ ] **Step 3: Run tests to confirm they pass**

```bash
uv run pytest tests/test_session_paths.py -v
```

Expected: All 8 tests PASS.

- [ ] **Step 4: Run the full test suite to check for regressions**

```bash
uv run pytest -v
```

Expected: all existing tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/agentse_deepagent/entrypoint.py tests/test_session_paths.py
git commit -m "feat: session-scoped paths for S3 Files per-session isolation"
```

---

### Task 10: Update deepagents.toml paths and scripts config vars

**Files:**
- Modify: `deepagents.toml`
- Modify: `scripts/00-config.sh`

- [ ] **Step 1: Update deepagents.toml paths from `/work` to `/mnt/work`**

In `deepagents.toml`, change the `[paths]` section from:

```toml
[paths]
home              = "/work"
uploads           = "/work/uploads"
outputs           = "/work/outputs"
tool_results      = "/work/tool_results"
artifact_root     = "/work"
skills_shared     = "/skills"
skills_agent      = "/skills"
skills_scratchpad = "/work/skills-scratchpad"
```

to:

```toml
[paths]
home              = "/mnt/work"
uploads           = "/mnt/work/uploads"
outputs           = "/mnt/work/outputs"
tool_results      = "/mnt/work/tool_results"
artifact_root     = "/mnt/work"
skills_shared     = "/skills"
skills_agent      = "/skills"
skills_scratchpad = "/mnt/work/skills-scratchpad"
```

- [ ] **Step 2: Add S3 Files config vars to `scripts/00-config.sh`**

Append the following to `scripts/00-config.sh` (replace placeholder values with actuals from Tasks 3–5):

```bash
# S3 Files / VPC configuration (set after running scripts/06-setup-s3files.sh)
export S3FILES_FS_ID="FS_ID_HERE"
export S3FILES_AP_ARN="arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/FS_ID_HERE/access-point/AP_ID_HERE"
export AGENT_RUNTIME_SG_ID="AGENT_SG_ID_HERE"
export VPC_SUBNET_IDS='["subnet-e0da8a9d","subnet-3f35d055","subnet-b8c7e0f5"]'
```

- [ ] **Step 3: Commit**

```bash
git add deepagents.toml scripts/00-config.sh
git commit -m "chore: point paths at /mnt/work S3 Files mount, add VPC/S3Files config vars"
```

---

### Task 11: Update `scripts/04-deploy-agentcore.sh` for VPC mode + S3 Files

**Files:**
- Modify: `scripts/04-deploy-agentcore.sh`

- [ ] **Step 1: Read the current script**

```bash
cat scripts/04-deploy-agentcore.sh
```

- [ ] **Step 2: Replace the `--network-configuration` and add `--filesystem-configurations`**

Find the `aws bedrock-agentcore-control update-agent-runtime` call (or `create-agent-runtime`). Replace:

```bash
  --network-configuration '{"networkMode":"PUBLIC"}' \
```

with:

```bash
  --network-configuration "{\"networkMode\":\"VPC\",\"networkModeConfig\":{\"subnets\":${VPC_SUBNET_IDS},\"securityGroups\":[\"${AGENT_RUNTIME_SG_ID}\"]}}" \
  --filesystem-configurations "[{\"s3FilesAccessPoint\":{\"accessPointArn\":\"${S3FILES_AP_ARN}\",\"mountPath\":\"/mnt/work\"}}]" \
```

Ensure `source scripts/00-config.sh` is at the top so `VPC_SUBNET_IDS`, `AGENT_RUNTIME_SG_ID`, and `S3FILES_AP_ARN` are available.

- [ ] **Step 3: Commit**

```bash
git add scripts/04-deploy-agentcore.sh
git commit -m "feat: switch AgentCore runtime to VPC mode + S3 Files filesystem mount"
```

---

### Task 12: Build arm64 image, push, and deploy runtime v7

**Files:** none (no code change in this task — all changes were in Tasks 9–11)

- [ ] **Step 1: Source config and ECR login**

```bash
source scripts/00-config.sh
aws ecr get-login-password --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  | docker login --username AWS --password-stdin "$ECR_REGISTRY"
```

Expected: `Login Succeeded`

- [ ] **Step 2: Build and push arm64 image**

```bash
FULL_IMAGE="${ECR_REGISTRY}/${ECR_REPO_NAME}:${IMAGE_TAG}"
docker buildx build \
  --builder multiarch-builder \
  --platform linux/arm64 \
  --push \
  -t "$FULL_IMAGE" \
  .
```

Expected: `pushing manifest ... done`

- [ ] **Step 3: Run `scripts/04-deploy-agentcore.sh`**

```bash
bash scripts/04-deploy-agentcore.sh
```

Expected: `UPDATING v7` (or next version number), then `READY` after polling.

---

### Task 13: Test end-to-end and verify S3 files appear

- [ ] **Step 1: Invoke with a known session ID**

```bash
source scripts/00-config.sh
SESSION_ID="test-session-$(python -c 'import uuid; print(str(uuid.uuid4()))')"
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'write a file called hello.txt with the content \"hello from agentcore\" to your outputs directory'}).encode()).decode())")
RESP_FWD=$(cygpath -m /tmp/agentcore-response.json)

aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"

cat /tmp/agentcore-response.json
echo "Session ID used: $SESSION_ID"
```

- [ ] **Step 2: Verify session folder appeared in S3**

```bash
aws s3 ls "s3://agentse-harness-storage/${SESSION_ID}/" \
  --region eu-central-1 --profile agentcore-sandbox --recursive
```

Expected: one or more objects listed under the session-id prefix, including `outputs/hello.txt` or similar.

- [ ] **Step 3: Read the file to confirm content**

```bash
aws s3 cp "s3://agentse-harness-storage/${SESSION_ID}/outputs/hello.txt" - \
  --region eu-central-1 --profile agentcore-sandbox
```

Expected: `hello from agentcore`

- [ ] **Step 4: Second invocation same session — verify persistence**

```bash
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'list the files in your outputs directory'}).encode()).decode())")

aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"

cat /tmp/agentcore-response.json
```

Expected: agent lists `hello.txt` (file created in Step 1 persisted in S3).

- [ ] **Step 5: Different session — verify isolation**

```bash
SESSION_ID_2="test-session-$(python -c 'import uuid; print(str(uuid.uuid4()))')"
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'list the files in your outputs directory'}).encode()).decode())")

aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID_2" \
  --payload "$PAYLOAD_B64" \
  "$RESP_FWD"

cat /tmp/agentcore-response.json
```

Expected: agent reports empty or no outputs directory (session 2 cannot see session 1's files).

- [ ] **Step 6: Commit test script update**

```bash
# Update scripts/05-invoke-test.sh if needed, then:
git add scripts/05-invoke-test.sh
git commit -m "test: verify S3 Files session-scoped storage end-to-end"
```

---

## Self-Review

**Spec coverage:**
| Requirement | Task(s) |
|---|---|
| Create S3 bucket `agentse-harness-storage` | Task 1 |
| Create S3 file system | Tasks 2–3 |
| Add S3 file system to AgentCore runtime file config | Tasks 4–7, 11–12 |
| Files created are saved in S3 bucket | S3 Files bidirectional sync (inherent to the service) |
| New invocation → new folder `<session-id>/` | Tasks 8–9 |
| Everything during session stored in session folder | Tasks 8–10 |

**Known constraint:**
- S3 Files requires VPC mode. The runtime switches from PUBLIC to VPC. Bifrost (`llmproxy.digital-finance.mosaic-dev.siemens-energy.cloud` → `100.64.1.26`) is unreachable from AgentCore regardless of network mode, so the ChatBedrock path remains active. No Bifrost regression.
- S3 Files mount has eventual consistency from the S3 side (bucket reads). Agent-side file operations are POSIX-consistent (close-to-open).
- Session data persists permanently in S3 (unlike managed sessionStorage which expires after 14 days). Manual cleanup needed if required.
