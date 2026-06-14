#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# On Windows (Git Bash / MSYS2), AWS CLI is a native Windows binary and cannot
# resolve POSIX /tmp paths. cygpath -m converts them to forward-slash Windows
# paths safe for file:// URIs; on Linux/macOS it is a no-op.
_winpath() { command -v cygpath &>/dev/null && cygpath -m "$1" || echo "$1"; }

TRUST_POLICY=$(_winpath /tmp/agentcore-trust-policy.json)
EXEC_POLICY=$(_winpath /tmp/agentcore-exec-policy.json)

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
      "Sid": "XRayOTLP",
      "Effect": "Allow",
      "Action": [
        "xray:PutTraceSegments",
        "xray:PutSpans",
        "xray:GetSamplingRules",
        "xray:GetSamplingTargets"
      ],
      "Resource": "*"
    },
    {
      "Sid": "BedrockInvoke",
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream"
      ],
      "Resource": [
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
        "arn:aws:bedrock:*:666386476648:inference-profile/*.anthropic.claude-*"
      ]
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

echo "==> Creating execution role: $EXECUTION_ROLE_NAME"

EXEC_ROLE_ARN=$(
  aws iam create-role \
    --role-name "$EXECUTION_ROLE_NAME" \
    --assume-role-policy-document "file://$TRUST_POLICY" \
    --profile "$AWS_PROFILE" \
    --query 'Role.Arn' --output text 2>/dev/null \
  || aws iam get-role \
    --role-name "$EXECUTION_ROLE_NAME" \
    --profile "$AWS_PROFILE" \
    --query 'Role.Arn' --output text
)

aws iam put-role-policy \
  --role-name "$EXECUTION_ROLE_NAME" \
  --policy-name "agentcore-exec-permissions" \
  --policy-document "file://$EXEC_POLICY" \
  --profile "$AWS_PROFILE"

echo ""
echo "Execution role ARN: $EXEC_ROLE_ARN"
echo "Uncomment and set in 00-config.sh:"
echo "  export EXECUTION_ROLE_ARN=\"$EXEC_ROLE_ARN\""
