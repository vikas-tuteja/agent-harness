#!/usr/bin/env bash
# 08-setup-skills-ap.sh — Create agent-skills S3 prefix, S3 Files access point,
# and update the exec-role IAM policy to allow mounting both access points.
# Idempotent: safe to re-run.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# On Windows (Git Bash / MSYS2), AWS CLI is a native Windows binary and cannot
# resolve POSIX /tmp paths. cygpath -m converts them to forward-slash Windows
# paths safe for file:// URIs; on Linux/macOS it is a no-op.
_winpath() { command -v cygpath &>/dev/null && cygpath -m "$1" || echo "$1"; }

S3_BUCKET="${S3FILES_BUCKET_NAME}"
S3FILES_FS_ARN="arn:aws:s3files:${AWS_REGION}:${AWS_ACCOUNT_ID}:file-system/${S3FILES_FS_ID}"
_CM_TMP=$(mktemp /tmp/s3files-skills-cm-XXXXXX.json)
trap 'rm -f "$_CM_TMP"' EXIT
CLIENT_MOUNT_POLICY=$(_winpath "$_CM_TMP")

# ---------------------------------------------------------------------------
# Step 1: Create agent-skills/ folder marker in S3
# ---------------------------------------------------------------------------
echo "==> [1/3] S3 prefix: s3://${S3_BUCKET}/agent-skills/"

if aws s3api head-object \
     --bucket "${S3_BUCKET}" \
     --key "agent-skills/" \
     --profile "${AWS_PROFILE}" 2>/dev/null; then
  echo "    (prefix marker already exists — skipping)"
else
  aws s3api put-object \
    --bucket "${S3_BUCKET}" \
    --key "agent-skills/" \
    --profile "${AWS_PROFILE}"
  echo "    Created prefix marker agent-skills/"
fi

# ---------------------------------------------------------------------------
# Step 2: Create S3 Files access point with root /agent-skills
# ---------------------------------------------------------------------------
echo ""
echo "==> [2/3] S3 Files access point for /agent-skills"

# Check if an access point with root /agent-skills already exists
EXISTING_SKILLS_AP=$(aws s3files list-access-points \
  --file-system-id "${S3FILES_FS_ID}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --no-paginate \
  --output json 2>/dev/null \
  | python -c "
import json, sys
data = json.load(sys.stdin)
aps = data.get('accessPoints', [])
matches = [ap['accessPointArn'] for ap in aps if ap.get('rootDirectory', {}).get('path') == '/agent-skills']
print(matches[0] if matches else '')
")

if [ -n "${EXISTING_SKILLS_AP}" ]; then
  S3FILES_SKILLS_AP_ARN="${EXISTING_SKILLS_AP}"
  echo "    (access point already exists: ${S3FILES_SKILLS_AP_ARN})"
else
  POSIX_USER=$(python -c "import json; print(json.dumps({'uid': 1000, 'gid': 1000}))")
  ROOT_DIR=$(python -c "import json; print(json.dumps({'path': '/agent-skills'}))")
  S3FILES_SKILLS_AP_ARN=$(aws s3files create-access-point \
    --file-system-id "${S3FILES_FS_ID}" \
    --posix-user "${POSIX_USER}" \
    --root-directory "${ROOT_DIR}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'accessPointArn' \
    --output text)
  echo "    Created access point: ${S3FILES_SKILLS_AP_ARN}"
fi

# ---------------------------------------------------------------------------
# Step 3: Update S3FilesClientMount IAM policy — ClientMount/ClientWrite per AP
# (ArnEquals conditions), plus wildcard read-only metadata ops required by
# AgentCore's pre-flight IAM simulation when validating multiple FS mounts.
# ---------------------------------------------------------------------------
echo ""
echo "==> [3/3] IAM policy S3FilesClientMount on ${EXECUTION_ROLE_NAME}"

python -c "
import json
FS_ARN  = '${S3FILES_FS_ARN}'
WORK_AP = '${S3FILES_AP_ARN}'
SKILLS_AP = '${S3FILES_SKILLS_AP_ARN}'
policy = {
  'Version': '2012-10-17',
  'Statement': [
    {
      'Sid': 'S3FilesClientMountWork',
      'Effect': 'Allow',
      'Action': ['s3files:ClientMount', 's3files:ClientWrite'],
      'Resource': FS_ARN,
      'Condition': {'ArnEquals': {'s3files:AccessPointArn': WORK_AP}}
    },
    {
      'Sid': 'S3FilesClientMountSkills',
      'Effect': 'Allow',
      'Action': ['s3files:ClientMount', 's3files:ClientWrite'],
      'Resource': FS_ARN,
      'Condition': {'ArnEquals': {'s3files:AccessPointArn': SKILLS_AP}}
    },
    {
      'Sid': 'S3FilesReadOps',
      'Effect': 'Allow',
      'Action': [
        's3files:GetAccessPoint',
        's3files:GetFileSystem',
        's3files:GetMountTarget',
        's3files:ListMountTargets',
        's3files:ListAccessPoints'
      ],
      'Resource': '*'
    }
  ]
}
print(json.dumps(policy, indent=2))
" > "\$_CM_TMP"

aws iam put-role-policy \
  --role-name "${EXECUTION_ROLE_NAME}" \
  --policy-name "S3FilesClientMount" \
  --policy-document "file://${CLIENT_MOUNT_POLICY}" \
  --profile "${AWS_PROFILE}"
echo "    Policy S3FilesClientMount updated (two mount statements + read-only metadata wildcard)."

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
echo "==> SUMMARY"
echo "S3_BUCKET=${S3_BUCKET}"
echo "S3FILES_FS_ID=${S3FILES_FS_ID}"
echo "S3FILES_SKILLS_AP_ARN=${S3FILES_SKILLS_AP_ARN}"
echo ""
echo "Next: add to scripts/00-config.sh:"
echo "  export S3FILES_SKILLS_AP_ARN=\"${S3FILES_SKILLS_AP_ARN}\""
