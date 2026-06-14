"""
Invoke AWS Bedrock AgentCore Runtime using STS profile credentials.

Usage:
    python invoke/invoke_agent.py "your prompt here"

Optional env vars (defaults match scripts/00-config.sh):
    AGENT_RUNTIME_ARN  - full ARN of the runtime
                         (default derived from AWS_ACCOUNT_ID + AWS_REGION
                         + AGENT_RUNTIME_ID below)
    AGENT_RUNTIME_ID   - default 'agentse_deepagents_sandbox-LmQTjuBET1'
    AWS_REGION         - default 'eu-central-1'
    AWS_ACCOUNT_ID     - default '666386476648'
    AWS_PROFILE        - default 'agentcore-sandbox'
"""
import json
import os
import sys
import uuid
from typing import Iterator

import boto3
from botocore.config import Config


# Defaults mirror scripts/00-config.sh so the script runs in PowerShell
# without sourcing the bash config.
_DEFAULT_AWS_PROFILE = "agentcore-sandbox"
_DEFAULT_AWS_REGION = "eu-central-1"
_DEFAULT_AWS_ACCOUNT_ID = "666386476648"
_DEFAULT_AGENT_RUNTIME_ID = "agentse_deepagents_sandbox-LmQTjuBET1"


def _resolve_runtime_arn() -> str:
    arn = os.environ.get("AGENT_RUNTIME_ARN")
    if arn:
        return arn
    region = os.environ.get("AWS_REGION", _DEFAULT_AWS_REGION)
    account = os.environ.get("AWS_ACCOUNT_ID", _DEFAULT_AWS_ACCOUNT_ID)
    runtime_id = os.environ.get("AGENT_RUNTIME_ID", _DEFAULT_AGENT_RUNTIME_ID)
    return f"arn:aws:bedrock-agentcore:{region}:{account}:runtime/{runtime_id}"


def _iter_sse_events(stream) -> Iterator[dict]:
    """Yield decoded JSON objects from a text/event-stream HTTP body.

    The runtime emits one SSE event per agent step (status / answer chunk /
    tool_call / tool_result / artifact / done). We split on blank-line event
    boundaries and parse each ``data:`` payload as JSON.
    """
    buf = b""
    for chunk in stream.iter_chunks():
        if not chunk:
            continue
        buf += chunk
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            for line in block.splitlines():
                if line.startswith(b"data:"):
                    payload = line[len(b"data:"):].strip()
                    if not payload:
                        continue
                    try:
                        yield json.loads(payload)
                    except json.JSONDecodeError:
                        continue


def invoke(prompt: str, session_id: str | None = None) -> dict:
    # runtimeSessionId has a minimum length of 33; uuid4 strings are 36 chars.
    session_id = session_id or str(uuid.uuid4())
    profile = os.environ.get("AWS_PROFILE", _DEFAULT_AWS_PROFILE)
    region = os.environ.get("AWS_REGION", _DEFAULT_AWS_REGION)
    agent_runtime_arn = _resolve_runtime_arn()

    boto_session = boto3.Session(profile_name=profile, region_name=region)
    client = boto_session.client(
        "bedrock-agentcore",
        config=Config(read_timeout=300, connect_timeout=10),
    )

    response = client.invoke_agent_runtime(
        agentRuntimeArn=agent_runtime_arn,
        runtimeSessionId=session_id,
        payload=json.dumps({"prompt": prompt}).encode(),
    )

    answer_parts: list[str] = []
    final_content = ""
    events: list[dict] = []
    for event in _iter_sse_events(response["response"]):
        events.append(event)
        etype = event.get("type")
        if etype == "answer":
            answer_parts.append(event.get("content", ""))
        elif etype == "done":
            final_content = event.get("content", "") or "".join(answer_parts)
            break

    return {
        "session_id": session_id,
        "content": final_content or "".join(answer_parts),
        "events": events,
    }


if __name__ == "__main__":
    prompt = " ".join(sys.argv[1:]) or "say hello"
    result = invoke(prompt)
    print(json.dumps(result, indent=2))
