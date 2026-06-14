#!/usr/bin/env bash
# 07-setup-vpc-endpoint.sh — Create Interface VPC endpoint for bedrock-runtime
# Idempotent: safe to re-run; existing resources are detected and reused.
#
# Fixes 502 errors when AgentCore runtime (VPC mode) calls bedrock-runtime:
# the runtime ENIs have no public IP, so without a VPC endpoint the API call
# has no egress path and hangs until AgentCore returns HTTP 502 (~67 s).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VPCE_SG_NAME="agentcore-deepagents-bedrock-vpce-sg"
VPCE_SG_DESC="AgentCore deepagents - inbound HTTPS from runtime SG to bedrock-runtime VPCE"
BEDROCK_SERVICE="com.amazonaws.${AWS_REGION}.bedrock-runtime"

# Temp files for stderr capture
_SG_ERR=$(mktemp /tmp/vpce-sg-err-XXXXXX.txt)
_INGRESS_ERR=$(mktemp /tmp/vpce-ingress-err-XXXXXX.txt)
trap 'rm -f "$_SG_ERR" "$_INGRESS_ERR"' EXIT

# ---------------------------------------------------------------------------
# Step 1: Create VPCE security group (skip if already exists)
# ---------------------------------------------------------------------------
echo "==> [1/8] Security group: ${VPCE_SG_NAME}"

# Helper: get SG ID by name in the VPC, returns empty if not found
get_sg_id() {
  local name="$1"
  local result
  result=$(aws ec2 describe-security-groups \
    --filters "Name=group-name,Values=${name}" "Name=vpc-id,Values=${VPC_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'SecurityGroups[0].GroupId' \
    --output text 2>/dev/null)
  [ "${result}" = "None" ] && echo "" || echo "${result}"
}

VPCE_SG_ID=$(get_sg_id "${VPCE_SG_NAME}")
if [ -z "${VPCE_SG_ID}" ]; then
  VPCE_SG_ID=$(aws ec2 create-security-group \
    --group-name "${VPCE_SG_NAME}" \
    --description "${VPCE_SG_DESC}" \
    --vpc-id "${VPC_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'GroupId' --output text 2>"$_SG_ERR") || {
      if grep -q "InvalidGroup.Duplicate" "$_SG_ERR"; then
        # Race: created between the check and the create — fetch it
        VPCE_SG_ID=$(get_sg_id "${VPCE_SG_NAME}")
        echo "    (SG appeared concurrently — reusing: ${VPCE_SG_ID})"
      else
        cat "$_SG_ERR" >&2; exit 1
      fi
    }
  [ -n "${VPCE_SG_ID}" ] && echo "    Created VPCE SG: ${VPCE_SG_ID}"
else
  echo "    (VPCE SG already exists: ${VPCE_SG_ID})"
fi

# ---------------------------------------------------------------------------
# Step 2: Add inbound TCP 443 rule from AgentCore runtime SG
# ---------------------------------------------------------------------------
echo ""
echo "==> [2/8] Inbound rule TCP 443 from ${AGENT_RUNTIME_SG_ID} → ${VPCE_SG_ID}"

INGRESS_RULE=$(python -c "
import json
print(json.dumps([{
  'IpProtocol': 'tcp',
  'FromPort': 443,
  'ToPort': 443,
  'UserIdGroupPairs': [{'GroupId': '${AGENT_RUNTIME_SG_ID}'}]
}]))
")

aws ec2 authorize-security-group-ingress \
  --group-id "${VPCE_SG_ID}" \
  --ip-permissions "${INGRESS_RULE}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>"$_INGRESS_ERR" \
  || { grep -q "InvalidPermission.Duplicate" "$_INGRESS_ERR" \
       && echo "    (ingress rule already exists — skipping)" \
       || { cat "$_INGRESS_ERR" >&2; exit 1; }; }

echo "    Inbound TCP 443 rule configured."

# ---------------------------------------------------------------------------
# Step 3: Create Interface VPC endpoint for bedrock-runtime (or reuse)
# ---------------------------------------------------------------------------
echo ""
echo "==> [3/8] VPC endpoint: ${BEDROCK_SERVICE}"

# Check if an endpoint for this service already exists in the VPC
EXISTING_VPCE_ID=$(aws ec2 describe-vpc-endpoints \
  --filters \
    "Name=service-name,Values=${BEDROCK_SERVICE}" \
    "Name=vpc-id,Values=${VPC_ID}" \
    "Name=vpc-endpoint-state,Values=pending,available" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --query 'VpcEndpoints[0].VpcEndpointId' \
  --output text 2>/dev/null)

if [ "${EXISTING_VPCE_ID}" != "None" ] && [ -n "${EXISTING_VPCE_ID}" ]; then
  VPCE_ID="${EXISTING_VPCE_ID}"
  echo "    (endpoint already exists: ${VPCE_ID} — reusing)"
else
  # Convert JSON array of subnet IDs to space-separated string
  SUBNET_LIST=$(python -c "
import json, sys
subnets = json.loads('${VPC_SUBNET_IDS}')
print(' '.join(subnets))
")

  VPCE_ID=$(aws ec2 create-vpc-endpoint \
    --vpc-id "${VPC_ID}" \
    --service-name "${BEDROCK_SERVICE}" \
    --vpc-endpoint-type Interface \
    --subnet-ids ${SUBNET_LIST} \
    --security-group-ids "${VPCE_SG_ID}" \
    --private-dns-enabled \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'VpcEndpoint.VpcEndpointId' \
    --output text)
  echo "    Created endpoint: ${VPCE_ID}"
fi

# ---------------------------------------------------------------------------
# Step 4: Poll until endpoint is available (10 min timeout, 10 s poll)
# ---------------------------------------------------------------------------
echo ""
echo "==> [4/8] Waiting for bedrock-runtime endpoint ${VPCE_ID} to become available..."

for i in $(seq 1 60); do
  VPCE_STATE=$(aws ec2 describe-vpc-endpoints \
    --vpc-endpoint-ids "${VPCE_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'VpcEndpoints[0].State' \
    --output text 2>/dev/null || echo "unknown")

  if [ "${VPCE_STATE}" = "available" ]; then
    echo "    Endpoint is available."
    break
  fi

  echo "    State: ${VPCE_STATE} (attempt ${i}/60)..."
  sleep 10

  if [ "${i}" -eq 60 ]; then
    echo "ERROR: Endpoint ${VPCE_ID} did not reach 'available' after 600 seconds." >&2
    exit 1
  fi
done

# ---------------------------------------------------------------------------
# Step 5: Create Interface VPC endpoints for ECR API, ECR DKR, and CloudWatch Logs
# ---------------------------------------------------------------------------
echo ""
echo "==> [5/8] Interface endpoints: ECR API, ECR DKR, CloudWatch Logs"

SUBNET_LIST=$(python -c "
import json
subnets = json.loads('${VPC_SUBNET_IDS}')
print(' '.join(subnets))
")

create_interface_endpoint() {
  local label="$1"
  local service="$2"
  local existing
  existing=$(aws ec2 describe-vpc-endpoints \
    --filters \
      "Name=service-name,Values=${service}" \
      "Name=vpc-id,Values=${VPC_ID}" \
      "Name=vpc-endpoint-state,Values=pending,available" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'VpcEndpoints[0].VpcEndpointId' \
    --output text 2>/dev/null)

  if [ "${existing}" != "None" ] && [ -n "${existing}" ]; then
    echo "    ${label}: already exists (${existing}) — reusing"
    echo "${existing}"
  else
    local new_id
    new_id=$(aws ec2 create-vpc-endpoint \
      --vpc-id "${VPC_ID}" \
      --service-name "${service}" \
      --vpc-endpoint-type Interface \
      --subnet-ids ${SUBNET_LIST} \
      --security-group-ids "${BEDROCK_VPCE_SG_ID}" \
      --private-dns-enabled \
      --region "${AWS_REGION}" \
      --profile "${AWS_PROFILE}" \
      --query 'VpcEndpoint.VpcEndpointId' \
      --output text)
    echo "    ${label}: created ${new_id}"
    echo "${new_id}"
  fi
}

# Each call prints one status line then the ID on stdout; capture only the ID (last line).
ECR_API_VPCE_ID=$(create_interface_endpoint "ECR API" "com.amazonaws.${AWS_REGION}.ecr.api" | tail -1)
ECR_DKR_VPCE_ID=$(create_interface_endpoint "ECR DKR" "com.amazonaws.${AWS_REGION}.ecr.dkr" | tail -1)
LOGS_VPCE_ID=$(create_interface_endpoint "CloudWatch Logs" "com.amazonaws.${AWS_REGION}.logs" | tail -1)

echo "    ECR_API_VPCE_ID=${ECR_API_VPCE_ID}"
echo "    ECR_DKR_VPCE_ID=${ECR_DKR_VPCE_ID}"
echo "    LOGS_VPCE_ID=${LOGS_VPCE_ID}"

# ---------------------------------------------------------------------------
# Step 6: Create Gateway endpoint for S3
# ---------------------------------------------------------------------------
echo ""
echo "==> [6/8] Gateway endpoint: com.amazonaws.${AWS_REGION}.s3"

# Find the main route table for the VPC
MAIN_RTB_ID=$(aws ec2 describe-route-tables \
  --filters "Name=vpc-id,Values=${VPC_ID}" "Name=association.main,Values=true" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --query 'RouteTables[0].RouteTableId' \
  --output text)
echo "    Main route table: ${MAIN_RTB_ID}"

S3_SERVICE="com.amazonaws.${AWS_REGION}.s3"
EXISTING_S3_VPCE=$(aws ec2 describe-vpc-endpoints \
  --filters \
    "Name=service-name,Values=${S3_SERVICE}" \
    "Name=vpc-id,Values=${VPC_ID}" \
    "Name=vpc-endpoint-state,Values=pending,available" \
    "Name=vpc-endpoint-type,Values=Gateway" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" \
  --query 'VpcEndpoints[0].VpcEndpointId' \
  --output text 2>/dev/null)

if [ "${EXISTING_S3_VPCE}" != "None" ] && [ -n "${EXISTING_S3_VPCE}" ]; then
  S3_GATEWAY_VPCE_ID="${EXISTING_S3_VPCE}"
  echo "    S3 Gateway endpoint already exists (${S3_GATEWAY_VPCE_ID}) — reusing"
else
  S3_GATEWAY_VPCE_ID=$(aws ec2 create-vpc-endpoint \
    --vpc-id "${VPC_ID}" \
    --service-name "${S3_SERVICE}" \
    --vpc-endpoint-type Gateway \
    --route-table-ids "${MAIN_RTB_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'VpcEndpoint.VpcEndpointId' \
    --output text)
  echo "    Created S3 Gateway endpoint: ${S3_GATEWAY_VPCE_ID}"
fi

# ---------------------------------------------------------------------------
# Step 7: Wait for Interface endpoints to become available
# ---------------------------------------------------------------------------
echo ""
echo "==> [7/8] Waiting for Interface endpoints to become available..."

wait_for_endpoint() {
  local ep_id="$1"
  local label="$2"
  for i in $(seq 1 60); do
    local state
    state=$(aws ec2 describe-vpc-endpoints \
      --vpc-endpoint-ids "${ep_id}" \
      --region "${AWS_REGION}" \
      --profile "${AWS_PROFILE}" \
      --query 'VpcEndpoints[0].State' \
      --output text 2>/dev/null || echo "unknown")

    if [ "${state}" = "available" ]; then
      echo "    ${label} (${ep_id}): available"
      return 0
    fi

    echo "    ${label} (${ep_id}): ${state} (attempt ${i}/60)..."
    sleep 10

    if [ "${i}" -eq 60 ]; then
      echo "ERROR: Endpoint ${ep_id} (${label}) did not reach 'available' after 600 seconds." >&2
      return 1
    fi
  done
}

# Wait for the new Interface endpoints (bedrock-runtime was already polled in step 4)
wait_for_endpoint "${ECR_API_VPCE_ID}" "ecr.api"
wait_for_endpoint "${ECR_DKR_VPCE_ID}" "ecr.dkr"
wait_for_endpoint "${LOGS_VPCE_ID}" "logs"

# Gateway S3 endpoint: poll with both lowercase and title-case
echo ""
echo "==> [8/8] Verifying S3 Gateway endpoint state..."
for i in $(seq 1 12); do
  S3_STATE=$(aws ec2 describe-vpc-endpoints \
    --vpc-endpoint-ids "${S3_GATEWAY_VPCE_ID}" \
    --region "${AWS_REGION}" \
    --profile "${AWS_PROFILE}" \
    --query 'VpcEndpoints[0].State' \
    --output text 2>/dev/null || echo "unknown")

  if [ "${S3_STATE}" = "available" ] || [ "${S3_STATE}" = "Available" ]; then
    echo "    S3 Gateway (${S3_GATEWAY_VPCE_ID}): ${S3_STATE}"
    break
  fi

  echo "    S3 Gateway (${S3_GATEWAY_VPCE_ID}): ${S3_STATE} (attempt ${i}/12)..."
  sleep 10

  if [ "${i}" -eq 12 ]; then
    echo "ERROR: S3 Gateway endpoint ${S3_GATEWAY_VPCE_ID} did not reach 'available' after 120 seconds." >&2
    exit 1
  fi
done

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo ""
echo "==> SUMMARY"
echo "BEDROCK_VPC_ENDPOINT_ID=${VPCE_ID}"
echo "BEDROCK_VPCE_SG_ID=${VPCE_SG_ID}"
echo "ECR_API_VPCE_ID=${ECR_API_VPCE_ID}"
echo "ECR_DKR_VPCE_ID=${ECR_DKR_VPCE_ID}"
echo "LOGS_VPCE_ID=${LOGS_VPCE_ID}"
echo "S3_GATEWAY_VPCE_ID=${S3_GATEWAY_VPCE_ID}"
