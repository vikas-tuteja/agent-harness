#!/usr/bin/env bash
# 10-setup-observability.sh — One-time setup for CloudWatch Transaction Search and X-Ray span routing.
# Idempotent: safe to re-run.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# Build resource policy with variable interpolation
RESOURCE_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "TransactionSearchXRayAccess",
    "Effect": "Allow",
    "Principal": { "Service": "xray.amazonaws.com" },
    "Action": "logs:PutLogEvents",
    "Resource": [
      "arn:aws:logs:${AWS_REGION}:${AWS_ACCOUNT_ID}:log-group:aws/spans:*",
      "arn:aws:logs:${AWS_REGION}:${AWS_ACCOUNT_ID}:log-group:/aws/application-signals/data:*"
    ]
  }]
}
EOF
)

echo "==> Enabling CloudWatch Transaction Search for X-Ray spans"
aws logs put-resource-policy \
  --policy-name AgentCoreXRayAccess \
  --policy-document "$RESOURCE_POLICY" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}"

echo "==> Routing X-Ray trace segments to CloudWatch Logs"
aws xray update-trace-segment-destination \
  --destination CloudWatchLogs \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}"

echo "==> Creating aws/spans log group (idempotent)"
aws logs create-log-group \
  --log-group-name "aws/spans" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>/dev/null || true

aws logs put-retention-policy \
  --log-group-name "aws/spans" \
  --retention-in-days 30 \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>/dev/null || true

echo "==> Creating /aws/application-signals/data log group (idempotent)"
aws logs create-log-group \
  --log-group-name "/aws/application-signals/data" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>/dev/null || true

aws logs put-retention-policy \
  --log-group-name "/aws/application-signals/data" \
  --retention-in-days 30 \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>/dev/null || true

echo ""
echo "Observability infrastructure configured."
echo "View spans at: CloudWatch > Application Signals > Transaction Search"
