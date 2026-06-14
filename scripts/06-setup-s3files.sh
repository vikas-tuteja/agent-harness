#!/usr/bin/env bash
# 06-setup-s3files.sh — Create S3 Files filesystem integration resources
# Idempotent: safe to re-run; existing resources are detected and reused.
#
# Service principal: elasticfilesystem.amazonaws.com (per AWS docs)
# S3 Files is backed by EFS; the bucket role trust and condition use the
# arn:aws:s3files:region:accountId:file-system/* ARN pattern.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# On Windows (Git Bash / MSYS2), AWS CLI is a native Windows binary and cannot
# resolve POSIX /tmp paths. cygpath -m converts them to forward-slash Windows
# paths safe for file:// URIs; on Linux/macOS it is a no-op.
_winpath() { command -v cygpath &>/dev/null && cygpath -m "$1" || echo "$1"; }

# ---------------------------------------------------------------------------
# Configuration — env-specific values come from 00-config.sh
# ---------------------------------------------------------------------------
S3_BUCKET="${S3FILES_BUCKET_NAME}"          # sourced from 00-config.sh
S3_BUCKET_ARN="arn:aws:s3:::${S3_BUCKET}"
S3FILES_ROLE_NAME="agentcore-deepagents-s3files-role"
RUNTIME_SG_NAME="agentcore-deepagents-runtime-sg"
MT_SG_NAME="agentcore-deepagents-s3files-mt-sg"
# VPC_ID is exported from 00-config.sh; keep bash array here for this script's loops
SUBNETS=("subnet-e0da8a9d" "subnet-3f35d055" "subnet-b8c7e0f5")

# Temp files — unique per run; Windows AWS CLI needs forward-slash paths via _winpath
_TRUST_TMP=$(mktemp /tmp/s3files-trust-XXXXXX.json)
_S3_TMP=$(mktemp /tmp/s3files-s3-XXXXXX.json)
_CM_TMP=$(mktemp /tmp/s3files-cm-XXXXXX.json)
_EGRESS_ERR=$(mktemp /tmp/s3files-egress-XXXXXX.txt)
_INGRESS_ERR=$(mktemp /tmp/s3files-ingress-XXXXXX.txt)
trap 'rm -f "$_TRUST_TMP" "$_S3_TMP" "$_CM_TMP" "$_EGRESS_ERR" "$_INGRESS_ERR"' EXIT
TRUST_POLICY=$(_winpath "$_TRUST_TMP")
S3_POLICY=$(_winpath "$_S3_TMP")
CLIENT_MOUNT_POLICY=$(_winpath "$_CM_TMP")

# ---------------------------------------------------------------------------
# Step 1: Create S3 bucket + enable versioning (required by S3 Files)
# ---------------------------------------------------------------------------
echo "==> [1/7] S3 bucket: ${S3_BUCKET}"

if aws s3api head-bucket --bucket "${S3_BUCKET}" --profile "${AWS_PROFILE}" 2>/dev/null; then
  echo "    (bucket already exists — skipping create)"
else
  aws s3api create-bucket \
    --bucket "${S3_BUCKET}" \
    --region "${AWS_REGION}" \
    --create-bucket-configuration "LocationConstraint=${AWS_REGION}" \
    --profile "${AWS_PROFILE}"
  echo "    Created bucket: ${S3_BUCKET}"
fi

# Block all public access (idempotent)
aws s3api put-public-access-block \
  --bucket "${S3_BUCKET}" \
  --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true" \
  --profile "${AWS_PROFILE}"
echo "    Public access blocked."

# Enable versioning — required by S3 Files
aws s3api put-bucket-versioning \
  --bucket "${S3_BUCKET}" \
  --versioning-configuration Status=Enabled \
  --profile "${AWS_PROFILE}"
echo "    Versioning enabled."

# ---------------------------------------------------------------------------
# Step 2: Create IAM role for S3 Files service
# Correct service principal: elasticfilesystem.amazonaws.com
# (per https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-files-prereq-policies.html)
# ---------------------------------------------------------------------------
echo ""
echo "==> [2/7] IAM role: ${S3FILES_ROLE_NAME}"

python -c "
import json
policy = {
  'Version': '2012-10-17',
  'Statement': [
    {
      'Sid': 'AllowS3FilesAssumeRole',
      'Effect': 'Allow',
      'Principal': {'Service': 'elasticfilesystem.amazonaws.com'},
      'Action': 'sts:AssumeRole',
      'Condition': {
        'StringEquals': {
          'aws:SourceAccount': '${AWS_ACCOUNT_ID}'
        },
        'ArnLike': {
          'aws:SourceArn': 'arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/*'
        }
      }
    }
  ]
}
print(json.dumps(policy, indent=2))
" > "$_TRUST_TMP"

_IAM_ERR=$(mktemp)
S3FILES_ROLE_ARN=$(aws iam create-role \
  --role-name "${S3FILES_ROLE_NAME}" \
  --assume-role-policy-document "file://${TRUST_POLICY}" \
  --profile "${AWS_PROFILE}" \
  --query 'Role.Arn' --output text 2>"$_IAM_ERR") || {
    if grep -q "EntityAlreadyExists" "$_IAM_ERR"; then
      S3FILES_ROLE_ARN=$(aws iam get-role \
        --role-name "${S3FILES_ROLE_NAME}" \
        --profile "${AWS_PROFILE}" \
        --query 'Role.Arn' --output text)
    else
      cat "$_IAM_ERR" >&2; rm -f "$_IAM_ERR"; exit 1
    fi
  }
rm -f "$_IAM_ERR"
echo "    Role ARN: ${S3FILES_ROLE_ARN}"

# Inline policy per AWS docs: bucket-level list + versioning, object-level ops, EventBridge
python -c "
import json
policy = {
  'Version': '2012-10-17',
  'Statement': [
    {
      'Sid': 'S3BucketPermissions',
      'Effect': 'Allow',
      'Action': ['s3:ListBucket', 's3:ListBucketVersions'],
      'Resource': 'arn:aws:s3:::${S3_BUCKET}',
      'Condition': {'StringEquals': {'aws:ResourceAccount': '${AWS_ACCOUNT_ID}'}}
    },
    {
      'Sid': 'S3ObjectPermissions',
      'Effect': 'Allow',
      'Action': [
        's3:AbortMultipartUpload',
        's3:DeleteObject',
        's3:DeleteObjectVersion',
        's3:GetObject',
        's3:GetObjectVersion',
        's3:List*',
        's3:PutObject'
      ],
      'Resource': 'arn:aws:s3:::${S3_BUCKET}/*',
      'Condition': {'StringEquals': {'aws:ResourceAccount': '${AWS_ACCOUNT_ID}'}}
    },
    {
      'Sid': 'EventBridgeManage',
      'Effect': 'Allow',
      'Action': [
        'events:DeleteRule',
        'events:DisableRule',
        'events:EnableRule',
        'events:PutRule',
        'events:PutTargets',
        'events:RemoveTargets'
      ],
      'Condition': {
        'StringEquals': {'events:ManagedBy': 'elasticfilesystem.amazonaws.com'}
      },
      'Resource': ['arn:aws:events:*:*:rule/DO-NOT-DELETE-S3-Files*']
    },
    {
      'Sid': 'EventBridgeRead',
      'Effect': 'Allow',
      'Action': [
        'events:DescribeRule',
        'events:ListRuleNamesByTarget',
        'events:ListRules',
        'events:ListTargetsByRule'
      ],
      'Resource': ['arn:aws:events:${AWS_REGION}:${AWS_ACCOUNT_ID}:rule/*']
    }
  ]
}
print(json.dumps(policy, indent=2))
" > "$_S3_TMP"

aws iam put-role-policy \
  --role-name "${S3FILES_ROLE_NAME}" \
  --policy-name "S3FilesAccess" \
  --policy-document "file://${S3_POLICY}" \
  --profile "${AWS_PROFILE}"
echo "    Inline policy S3FilesAccess applied."

# ---------------------------------------------------------------------------
# Step 3: Create S3 Files file system (or reuse existing)
# ---------------------------------------------------------------------------
echo ""
echo "==> [3/7] S3 Files file system"

S3FILES_FS_ID=$(
  aws s3files list-file-systems \
    --bucket "${S3_BUCKET_ARN}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --no-paginate \
    --query 'fileSystems[0].fileSystemId' \
    --output text 2>/dev/null || echo "None"
)

if [ "${S3FILES_FS_ID}" = "None" ] || [ -z "${S3FILES_FS_ID}" ]; then
  echo "    Creating new file system..."
  S3FILES_FS_ID=$(aws s3files create-file-system \
    --bucket "${S3_BUCKET_ARN}" \
    --role-arn "${S3FILES_ROLE_ARN}" \
    --accept-bucket-warning \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'fileSystemId' \
    --output text)
  echo "    Created file system: ${S3FILES_FS_ID}"
else
  echo "    (file system already exists: ${S3FILES_FS_ID})"
fi

# Wait for available
echo "    Waiting for file system ${S3FILES_FS_ID} to become available..."
for i in $(seq 1 60); do
  FS_STATUS=$(aws s3files get-file-system \
    --file-system-id "${S3FILES_FS_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'status' \
    --output text 2>/dev/null || echo "unknown")
  if [ "${FS_STATUS}" = "available" ]; then
    echo "    File system is available."
    break
  fi
  echo "    Status: ${FS_STATUS} (attempt ${i}/60)..."
  sleep 10
  if [ "${i}" -eq 60 ]; then
    echo "ERROR: File system did not become available after 600 seconds." >&2
    exit 1
  fi
done

# Get file system ARN
S3FILES_FS_ARN=$(aws s3files get-file-system \
  --file-system-id "${S3FILES_FS_ID}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --query 'fileSystemArn' \
  --output text)
echo "    File system ARN: ${S3FILES_FS_ARN}"

# ---------------------------------------------------------------------------
# Step 4: Create security groups (both first, then add cross-referencing rules)
# ---------------------------------------------------------------------------
echo ""
echo "==> [4/7] Security groups"

# Helper: get SG ID by name, returns empty string if not found
get_sg_id() {
  local name="$1"
  local result
  result=$(aws ec2 describe-security-groups \
    --filters "Name=group-name,Values=${name}" "Name=vpc-id,Values=${VPC_ID}" \
    --profile "${AWS_PROFILE}" \
    --region "${AWS_REGION}" \
    --query 'SecurityGroups[0].GroupId' \
    --output text 2>/dev/null)
  [ "${result}" = "None" ] && echo "" || echo "${result}"
}

# Create runtime SG
RUNTIME_SG_ID=$(get_sg_id "${RUNTIME_SG_NAME}")
if [ -z "${RUNTIME_SG_ID}" ]; then
  RUNTIME_SG_ID=$(aws ec2 create-security-group \
    --group-name "${RUNTIME_SG_NAME}" \
    --description "AgentCore runtime SG - egress to S3 Files mount targets" \
    --vpc-id "${VPC_ID}" \
    --profile "${AWS_PROFILE}" \
    --region "${AWS_REGION}" \
    --query 'GroupId' --output text)
  echo "    Created runtime SG: ${RUNTIME_SG_ID}"
else
  echo "    (runtime SG already exists: ${RUNTIME_SG_ID})"
fi

# Create mount target SG
MT_SG_ID=$(get_sg_id "${MT_SG_NAME}")
if [ -z "${MT_SG_ID}" ]; then
  MT_SG_ID=$(aws ec2 create-security-group \
    --group-name "${MT_SG_NAME}" \
    --description "AgentCore S3 Files mount target SG - inbound NFS from runtime" \
    --vpc-id "${VPC_ID}" \
    --profile "${AWS_PROFILE}" \
    --region "${AWS_REGION}" \
    --query 'GroupId' --output text)
  echo "    Created mount target SG: ${MT_SG_ID}"
else
  echo "    (mount target SG already exists: ${MT_SG_ID})"
fi

echo "    Runtime SG: ${RUNTIME_SG_ID}"
echo "    Mount target SG: ${MT_SG_ID}"

# Add egress rule to runtime SG: TCP 2049 to MT SG (catch duplicate gracefully)
EGRESS_RULE=$(python -c "
import json
print(json.dumps([{
  'IpProtocol': 'tcp',
  'FromPort': 2049,
  'ToPort': 2049,
  'UserIdGroupPairs': [{'GroupId': '${MT_SG_ID}'}]
}]))
")
aws ec2 authorize-security-group-egress \
  --group-id "${RUNTIME_SG_ID}" \
  --ip-permissions "${EGRESS_RULE}" \
  --profile "${AWS_PROFILE}" \
  --region "${AWS_REGION}" 2>"$_EGRESS_ERR" \
  || { grep -q "InvalidPermission.Duplicate" "$_EGRESS_ERR" \
       && echo "    (egress rule already exists — skipping)" \
       || { cat "$_EGRESS_ERR" >&2; exit 1; }; }

# Add ingress rule to MT SG: TCP 2049 from runtime SG (catch duplicate gracefully)
INGRESS_RULE=$(python -c "
import json
print(json.dumps([{
  'IpProtocol': 'tcp',
  'FromPort': 2049,
  'ToPort': 2049,
  'UserIdGroupPairs': [{'GroupId': '${RUNTIME_SG_ID}'}]
}]))
")
aws ec2 authorize-security-group-ingress \
  --group-id "${MT_SG_ID}" \
  --ip-permissions "${INGRESS_RULE}" \
  --profile "${AWS_PROFILE}" \
  --region "${AWS_REGION}" 2>"$_INGRESS_ERR" \
  || { grep -q "InvalidPermission.Duplicate" "$_INGRESS_ERR" \
       && echo "    (ingress rule already exists — skipping)" \
       || { cat "$_INGRESS_ERR" >&2; exit 1; }; }

echo "    Security group rules configured."

# ---------------------------------------------------------------------------
# Step 5: Create mount targets (one per subnet), wait for all to be available
# ---------------------------------------------------------------------------
echo ""
echo "==> [5/7] Mount targets"

# Get existing mount target subnet IDs for this FS
EXISTING_MT_JSON=$(aws s3files list-mount-targets \
  --file-system-id "${S3FILES_FS_ID}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --no-paginate \
  --output json 2>/dev/null || echo '{"mountTargets":[]}')

MT_IDS=()
for SUBNET in "${SUBNETS[@]}"; do
  EXISTING_MT_ID=$(echo "${EXISTING_MT_JSON}" | python -c "
import json, sys
data = json.load(sys.stdin)
matches = [m['mountTargetId'] for m in data.get('mountTargets', []) if m.get('subnetId') == '${SUBNET}']
print(matches[0] if matches else '')
")
  if [ -n "${EXISTING_MT_ID}" ]; then
    echo "    (mount target in ${SUBNET} already exists: ${EXISTING_MT_ID})"
    MT_IDS+=("${EXISTING_MT_ID}")
  else
    # --security-groups takes space-separated IDs (not a JSON array)
    MT_ID=$(aws s3files create-mount-target \
      --file-system-id "${S3FILES_FS_ID}" \
      --subnet-id "${SUBNET}" \
      --security-groups "${MT_SG_ID}" \
      --region "${AWS_REGION}" \
      --profile "${AWS_PROFILE}" \
      --query 'mountTargetId' \
      --output text)
    echo "    Created mount target in ${SUBNET}: ${MT_ID}"
    MT_IDS+=("${MT_ID}")
  fi
done

# Wait for all mount targets to be available
echo "    Waiting for all mount targets to become available..."
for MT_ID in "${MT_IDS[@]}"; do
  for i in $(seq 1 60); do
    MT_STATUS=$(aws s3files get-mount-target \
      --mount-target-id "${MT_ID}" \
      --region "${AWS_REGION}" \
      --profile "${AWS_PROFILE}" \
      --query 'status' \
      --output text 2>/dev/null || echo "unknown")
    if [ "${MT_STATUS}" = "available" ]; then
      echo "    Mount target ${MT_ID} is available."
      break
    fi
    echo "    ${MT_ID} status: ${MT_STATUS} (attempt ${i}/60)..."
    sleep 10
    if [ "${i}" -eq 60 ]; then
      echo "ERROR: Mount target ${MT_ID} did not become available after 600 seconds." >&2
      exit 1
    fi
  done
done

# ---------------------------------------------------------------------------
# Step 6: Create S3 Files access point
# ---------------------------------------------------------------------------
echo ""
echo "==> [6/7] S3 Files access point"

# Check if an access point already exists for this FS
EXISTING_AP=$(aws s3files list-access-points \
  --file-system-id "${S3FILES_FS_ID}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --no-paginate \
  --query 'accessPoints[0].accessPointArn' \
  --output text 2>/dev/null || echo "None")

if [ "${EXISTING_AP}" = "None" ] || [ -z "${EXISTING_AP}" ]; then
  POSIX_USER=$(python -c "import json; print(json.dumps({'uid': 1000, 'gid': 1000}))")
  ROOT_DIR=$(python -c "import json; print(json.dumps({'path': '/'}))")
  S3FILES_AP_ARN=$(aws s3files create-access-point \
    --file-system-id "${S3FILES_FS_ID}" \
    --posix-user "${POSIX_USER}" \
    --root-directory "${ROOT_DIR}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'accessPointArn' \
    --output text)
  echo "    Created access point: ${S3FILES_AP_ARN}"
else
  S3FILES_AP_ARN="${EXISTING_AP}"
  echo "    (access point already exists: ${S3FILES_AP_ARN})"
fi

# ---------------------------------------------------------------------------
# Step 7: Add S3FilesClientMount inline policy to exec role
# ---------------------------------------------------------------------------
echo ""
echo "==> [7/7] IAM policy S3FilesClientMount on ${EXECUTION_ROLE_NAME}"

python -c "
import json
policy = {
  'Version': '2012-10-17',
  'Statement': [
    {
      'Sid': 'S3FilesClientMount',
      'Effect': 'Allow',
      'Action': [
        's3files:ClientMount',
        's3files:ClientWrite',
        's3files:GetAccessPoint'
      ],
      'Resource': '${S3FILES_FS_ARN}',
      'Condition': {
        'ArnEquals': {
          's3files:AccessPointArn': '${S3FILES_AP_ARN}'
        }
      }
    }
  ]
}
print(json.dumps(policy, indent=2))
" > "$_CM_TMP"

aws iam put-role-policy \
  --role-name "${EXECUTION_ROLE_NAME}" \
  --policy-name "S3FilesClientMount" \
  --policy-document "file://${CLIENT_MOUNT_POLICY}" \
  --profile "${AWS_PROFILE}"
echo "    Policy S3FilesClientMount applied to ${EXECUTION_ROLE_NAME}."

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
echo "==> SUMMARY"
echo "S3_BUCKET=${S3_BUCKET}"
echo "S3FILES_FS_ID=${S3FILES_FS_ID}"
echo "S3FILES_AP_ARN=${S3FILES_AP_ARN}"
echo "AGENT_RUNTIME_SG_ID=${RUNTIME_SG_ID}"
