#!/usr/bin/env bash
# Creates a NAT Gateway so AgentCore containers can reach the internet (e.g. Jira).
#
# Layout:
#   Public subnet  (subnet-e0da8a9d, eu-central-1b): NAT GW lives here; keeps IGW route.
#   Private subnets (subnet-3f35d055, subnet-b8c7e0f5): new RT with 0.0.0.0/0 → NAT GW.
#
# After this script, update 00-config.sh VPC_SUBNET_IDS to remove subnet-e0da8a9d
# and redeploy via 04-deploy-agentcore.sh.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

NAT_SUBNET="subnet-e0da8a9d"          # public subnet; NAT GW placed here
PRIVATE_SUBNETS=("subnet-3f35d055" "subnet-b8c7e0f5")  # AgentCore will use these
IGW_ID="igw-777e4e1f"

echo "==> Allocating Elastic IP for NAT Gateway..."
EIP_ALLOC=$(aws ec2 allocate-address \
  --domain vpc \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'AllocationId' --output text)
echo "    EIP allocation: $EIP_ALLOC"

echo "==> Creating NAT Gateway in $NAT_SUBNET..."
NAT_GW_ID=$(aws ec2 create-nat-gateway \
  --subnet-id "$NAT_SUBNET" \
  --allocation-id "$EIP_ALLOC" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'NatGateway.NatGatewayId' --output text)
echo "    NAT Gateway: $NAT_GW_ID"

echo "==> Waiting for NAT Gateway to become available (may take 1-2 min)..."
aws ec2 wait nat-gateway-available \
  --nat-gateway-ids "$NAT_GW_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
echo "    NAT Gateway AVAILABLE"

echo "==> Creating private route table..."
PRIVATE_RT_ID=$(aws ec2 create-route-table \
  --vpc-id "$VPC_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'RouteTable.RouteTableId' --output text)
aws ec2 create-tags \
  --resources "$PRIVATE_RT_ID" \
  --tags Key=Name,Value=agentcore-private-rt \
  --region "$AWS_REGION" --profile "$AWS_PROFILE"
echo "    Route table: $PRIVATE_RT_ID"

echo "==> Adding 0.0.0.0/0 → NAT Gateway route..."
aws ec2 create-route \
  --route-table-id "$PRIVATE_RT_ID" \
  --destination-cidr-block "0.0.0.0/0" \
  --nat-gateway-id "$NAT_GW_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" > /dev/null

echo "==> Adding S3 gateway endpoint to private route table..."
aws ec2 modify-vpc-endpoint \
  --vpc-endpoint-id "$S3_GATEWAY_VPCE_ID" \
  --add-route-table-ids "$PRIVATE_RT_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" > /dev/null

echo "==> Associating private subnets with private route table..."
for SUBNET in "${PRIVATE_SUBNETS[@]}"; do
  ASSOC_ID=$(aws ec2 associate-route-table \
    --subnet-id "$SUBNET" \
    --route-table-id "$PRIVATE_RT_ID" \
    --region "$AWS_REGION" --profile "$AWS_PROFILE" \
    --query 'AssociationId' --output text)
  echo "    $SUBNET → $PRIVATE_RT_ID (assoc: $ASSOC_ID)"
done

echo ""
echo "==> NAT Gateway setup complete."
echo "    NAT Gateway ID:     $NAT_GW_ID"
echo "    EIP Allocation ID:  $EIP_ALLOC"
echo "    Private Route Table: $PRIVATE_RT_ID"
echo ""
echo "==> NEXT STEP: Update 00-config.sh VPC_SUBNET_IDS to:"
echo '    export VPC_SUBNET_IDS='"'"'["subnet-3f35d055","subnet-b8c7e0f5"]'"'"
echo "    Then run: bash scripts/04-deploy-agentcore.sh"
echo ""
echo "==> Saving NAT GW ID for config..."
echo "export NAT_GW_ID=\"$NAT_GW_ID\"" >> "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"
echo "export PRIVATE_RT_ID=\"$PRIVATE_RT_ID\"" >> "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"
echo "    Appended NAT_GW_ID and PRIVATE_RT_ID to 00-config.sh"
