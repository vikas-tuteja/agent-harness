#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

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
