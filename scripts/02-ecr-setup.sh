#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

echo "==> Creating ECR repository: $ECR_REPO_NAME"
if ! aws ecr create-repository \
  --repository-name "$ECR_REPO_NAME" \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --image-scanning-configuration scanOnPush=false \
  2>/tmp/ecr_create_err.txt; then
  if grep -q "RepositoryAlreadyExistsException" /tmp/ecr_create_err.txt; then
    echo "(repository already exists — continuing)"
  else
    cat /tmp/ecr_create_err.txt >&2
    exit 1
  fi
fi

echo "==> Authenticating Docker to ECR"
aws ecr get-login-password --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  | docker login --username AWS --password-stdin "$ECR_REGISTRY"

echo ""
echo "ECR ready: ${ECR_REGISTRY}/${ECR_REPO_NAME}"
