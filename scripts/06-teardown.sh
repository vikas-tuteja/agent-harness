#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

echo "==> WARNING: Deletes AgentCore runtime, ECR image+repo, and IAM role. Ctrl-C to abort."
echo "    Note: CloudWatch log groups under /aws/bedrock-agentcore/runtimes/ are NOT deleted."
sleep 5

if [ -n "${AGENT_RUNTIME_ID:-}" ]; then
  echo "==> Deleting AgentCore agent runtime: $AGENT_RUNTIME_ID"
  aws bedrock-agentcore-control delete-agent-runtime \
    --agent-runtime-id "$AGENT_RUNTIME_ID" \
    --region "$AWS_REGION" \
    --profile "$AWS_PROFILE" || true
else
  echo "==> Skipping AgentCore runtime deletion (AGENT_RUNTIME_ID not set in 00-config.sh)"
fi

echo "==> Deleting ECR image tag: $IMAGE_TAG"
aws ecr batch-delete-image \
  --repository-name "$ECR_REPO_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --image-ids imageTag="$IMAGE_TAG" || true

echo "==> Deleting ECR repository: $ECR_REPO_NAME"
aws ecr delete-repository \
  --repository-name "$ECR_REPO_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --force || true

echo "==> Deleting IAM execution role: $EXECUTION_ROLE_NAME"
aws iam delete-role-policy \
  --role-name "$EXECUTION_ROLE_NAME" \
  --policy-name "agentcore-exec-permissions" \
  --profile "$AWS_PROFILE" || true
aws iam delete-role \
  --role-name "$EXECUTION_ROLE_NAME" \
  --profile "$AWS_PROFILE" || true

echo "Teardown complete."
