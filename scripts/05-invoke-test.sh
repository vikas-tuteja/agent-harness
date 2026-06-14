#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/00-config.sh"

# --runtime-session-id requires min length 33; uuid4 gives 36.
SESSION_ID=$(python -c "import uuid; print(str(uuid.uuid4()))")

# AWS CLI treats --payload as a blob type and expects base64-encoded input.
# Pre-encode the JSON payload as base64 and pass it as a string (no file://, no --content-type).
PAYLOAD_B64=$(python -c "import base64, json; print(base64.b64encode(json.dumps({'prompt': 'say hello and tell me your agent name'}).encode()).decode())")

# cygpath -m converts /tmp/... to a Windows-style path the CLI can write to.
RESPONSE_FILE=$(cygpath -m /tmp/agentcore-response.json)

echo "==> Invoking: $AGENT_RUNTIME_ARN  session: $SESSION_ID"

aws bedrock-agentcore invoke-agent-runtime \
  --region "$AWS_REGION" \
  --profile "$AWS_PROFILE" \
  --agent-runtime-arn "$AGENT_RUNTIME_ARN" \
  --runtime-session-id "$SESSION_ID" \
  --payload "$PAYLOAD_B64" \
  "$RESPONSE_FILE"

echo "==> Response:"
cat /tmp/agentcore-response.json
