#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# Load .env from repo root if present — picks up secrets (e.g. JIRA_PAT) that
# are intentionally kept out of git. No-op if the file doesn't exist.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a; source "${REPO_ROOT}/.env"; set +a
fi

FULL_IMAGE="${ECR_REGISTRY}/${ECR_REPO_NAME}:${IMAGE_TAG}"

echo "==> Pre-creating runtime log group (idempotent)"
aws logs create-log-group \
  --log-group-name "/aws/bedrock-agentcore/runtimes/${AGENT_RUNTIME_ID}" \
  --region "${AWS_REGION}" \
  --profile "${AWS_PROFILE}" 2>/dev/null || true

echo "==> Updating AgentCore agent runtime: $AGENT_RUNTIME_ID"
echo "    Image: $FULL_IMAGE"
echo "    Role:  $EXECUTION_ROLE_ARN"

# containerConfiguration only accepts containerUri (port/env are top-level flags).
ARTIFACT_JSON=$(FULL_IMAGE="$FULL_IMAGE" python -c "
import json, os
print(json.dumps({'containerConfiguration': {'containerUri': os.environ['FULL_IMAGE']}}))")

# Environment variables passed as a separate --environment-variables JSON map.
# BIFROST_* are intentionally NOT forwarded: the AgentCore runtime is in VPC
# mode, and Bifrost (llmproxy.digital-finance.mosaic-dev.siemens-energy.cloud)
# resolves to RFC 6598 100.64.1.26 — unreachable from this VPC. With these
# vars absent, deepagents.toml's env?: scheme leaves model.api_base empty and
# model.py routes to ChatBedrock via the execution role IAM credentials.
#
# Strategy: read the current runtime's env vars first, then overlay the base
# vars. This preserves any vars set manually via the AWS console (e.g. Jira
# credentials) across redeployments without committing secrets to git.
CURRENT_ENV_JSON=$(aws bedrock-agentcore-control get-agent-runtime \
  --agent-runtime-id "$AGENT_RUNTIME_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'environmentVariables' --output json 2>/dev/null || echo '{}')

ENV_JSON=$(AGENT_NAME="$AGENT_NAME" \
  AGENT_RUNTIME_ID="$AGENT_RUNTIME_ID" \
  AWS_REGION="$AWS_REGION" \
  CURRENT_ENV="$CURRENT_ENV_JSON" \
  JIRA_BASE_URL="${JIRA_BASE_URL:-}" \
  JIRA_PROJECT_KEY="${JIRA_PROJECT_KEY:-}" \
  JIRA_PAT="${JIRA_PAT:-}" \
  python - <<'PYEOF'
import json, os
# Start from the existing runtime vars (preserves console-set secrets)
env = json.loads(os.environ.get('CURRENT_ENV', '{}') or '{}')
# Overlay the script-managed base vars
env.update({
  'AGENT_NAME':       os.environ['AGENT_NAME'],
  'LOG_FORMAT':       'json',
  'DOCKER_CONTAINER': '1',
  'OTEL_PYTHON_DISTRO':               'aws_distro',
  'OTEL_PYTHON_CONFIGURATOR':         'aws_configurator',
  'OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED': 'true',
  # aws.log.group.names links X-Ray spans to the runtime's CloudWatch logs in
  # the console. AgentCore suffixes the runtime log group with the endpoint
  # name ("-DEFAULT" for the default endpoint), so it must match exactly.
  'OTEL_RESOURCE_ATTRIBUTES':         f"service.name={os.environ['AGENT_NAME']},deployment.environment=production,aws.log.group.names=/aws/bedrock-agentcore/runtimes/{os.environ['AGENT_RUNTIME_ID']}-DEFAULT",
  'OTEL_TRACES_EXPORTER':             'otlp',
  'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': f"https://xray.{os.environ['AWS_REGION']}.amazonaws.com/v1/traces",
  'OTEL_EXPORTER_OTLP_TRACES_PROTOCOL': 'http/protobuf',
  # OTLP log export is intentionally OFF. The container's stdout is already
  # captured into the runtime log group by AgentCore, and every structlog line
  # carries trace_id/span_id for log-trace correlation. Exporting logs over
  # OTLP as well would double-write to the same group (extra ingest cost) and,
  # if the x-aws-log-group header is even slightly off, fails every batch with
  # "400 The specified log group does not exist".
  'OTEL_LOGS_EXPORTER':               'none',
  'OTEL_TRACES_SAMPLER':              'parentbased_always_on',
  'AGENT_OBSERVABILITY_ENABLED':      'true',
})
# Remove any stale OTLP-logs vars left on the runtime from earlier deploys —
# env is seeded from the current runtime config, so unset keys would persist.
for _stale in ('OTEL_EXPORTER_OTLP_LOGS_ENDPOINT',
               'OTEL_EXPORTER_OTLP_LOGS_PROTOCOL',
               'OTEL_EXPORTER_OTLP_LOGS_HEADERS'):
    env.pop(_stale, None)
# Include Jira vars if present in shell env (sourced from .env)
for key in ('JIRA_BASE_URL', 'JIRA_PROJECT_KEY', 'JIRA_PAT'):
    v = os.environ.get(key, '')
    if v:
        env[key] = v
print(json.dumps(env))
PYEOF
)

RESPONSE=$(aws bedrock-agentcore-control update-agent-runtime \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --agent-runtime-id "$AGENT_RUNTIME_ID" \
  --role-arn "$EXECUTION_ROLE_ARN" \
  --network-configuration "{\"networkMode\":\"VPC\",\"networkModeConfig\":{\"subnets\":${VPC_SUBNET_IDS},\"securityGroups\":[\"${AGENT_RUNTIME_SG_ID}\"]}}" \
  --filesystem-configurations "[{\"s3FilesAccessPoint\":{\"accessPointArn\":\"${S3FILES_AP_ARN}\",\"mountPath\":\"/mnt/work\"}},{\"s3FilesAccessPoint\":{\"accessPointArn\":\"${S3FILES_SKILLS_AP_ARN}\",\"mountPath\":\"/mnt/skills\"}}]" \
  --agent-runtime-artifact "$ARTIFACT_JSON" \
  --environment-variables "$ENV_JSON" \
  --output json)

AGENT_VERSION=$(echo "$RESPONSE" | python -c \
  "import json,sys; d=json.load(sys.stdin); print(d.get('agentRuntimeVersion','<unknown>'))")

echo ""
echo "Agent Runtime ID:      $AGENT_RUNTIME_ID"
echo "Agent Runtime ARN:     $AGENT_RUNTIME_ARN"
echo "Agent Runtime Version: $AGENT_VERSION"

echo ""
echo "==> Polling until status is READY..."
until [ "$(aws bedrock-agentcore-control get-agent-runtime \
  --agent-runtime-id "$AGENT_RUNTIME_ID" \
  --region "$AWS_REGION" --profile "$AWS_PROFILE" \
  --query 'status' --output text 2>&1)" = "READY" ]; do sleep 15; done
echo "==> Runtime READY"
