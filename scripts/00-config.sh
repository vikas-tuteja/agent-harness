#!/usr/bin/env bash
# Source before every other script: source scripts/00-config.sh

# .env sourced first — provides BIFROST_* credentials only.
# Explicit exports below override any .env values, keeping sandbox config intact.
# shellcheck disable=SC1091
[ -f "$(dirname "${BASH_SOURCE[0]}")/../.env" ] && source "$(dirname "${BASH_SOURCE[0]}")/../.env" || true

export AWS_PROFILE="agentcore-sandbox"
export AWS_REGION="eu-central-1"
export AWS_ACCOUNT_ID="666386476648"

export ECR_REPO_NAME="agentse-deepagents"
export ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
export IMAGE_TAG="sandbox-local"

export AGENT_NAME="agentse_deepagents_sandbox"
export EXECUTION_ROLE_NAME="agentcore-deepagents-exec-role"

# Populated after Task 2 and Task 5:
export EXECUTION_ROLE_ARN="arn:aws:iam::666386476648:role/agentcore-deepagents-exec-role"
export AGENT_RUNTIME_ID="agentse_deepagents_sandbox-LmQTjuBET1"
export AGENT_RUNTIME_ARN="arn:aws:bedrock-agentcore:${AWS_REGION}:${AWS_ACCOUNT_ID}:runtime/${AGENT_RUNTIME_ID}"

# S3 Files configuration (used by 06-setup-s3files.sh)
export S3FILES_BUCKET_NAME="agentse-harness-storage"
export VPC_ID="vpc-01734e6a"
# JSON string for external consumers; 06-setup-s3files.sh keeps its own bash array
export VPC_SUBNET_IDS='["subnet-3f35d055","subnet-b8c7e0f5"]'

# S3 Files / VPC configuration (provisioned by scripts/06-setup-s3files.sh)
export S3FILES_FS_ID="fs-04921b4c831148e3f"
export S3FILES_AP_ARN="arn:aws:s3files:eu-central-1:666386476648:file-system/fs-04921b4c831148e3f/access-point/fsap-02491326dd415cd46"
export S3FILES_SKILLS_AP_ARN="arn:aws:s3files:eu-central-1:666386476648:file-system/fs-04921b4c831148e3f/access-point/fsap-005687f6b08fa5fee"
export AGENT_RUNTIME_SG_ID="sg-015c2fa4691437f46"

# Bedrock-runtime VPC interface endpoint (provisioned by 07-setup-vpc-endpoint.sh).
# Required so the agent runtime in VPC mode can reach Bedrock APIs.
export BEDROCK_VPC_ENDPOINT_ID="vpce-0dffc7862f812f0c7"
export BEDROCK_VPCE_SG_ID="sg-0b7ecde19c75dd956"

# Additional VPC endpoints required for AgentCore VPC mode (provisioned by 07-setup-vpc-endpoint.sh).
# ECR (ecr.api + ecr.dkr) — container image pull; Logs — CloudWatch log delivery; S3 — S3 Files mount.
export ECR_API_VPCE_ID="vpce-03e48e4cdf58a3211"
export ECR_DKR_VPCE_ID="vpce-0eb9909675ad052a3"
export LOGS_VPCE_ID="vpce-0966680b06515f18e"
export S3_GATEWAY_VPCE_ID="vpce-0fd0262acc7e05949"
export NAT_GW_ID="nat-003685fde3fdbe941"
export PRIVATE_RT_ID="rtb-01fff7cfe14335752"
