# OpenTelemetry End-to-End Observability Design

**Date:** 2026-06-12  
**Status:** Approved — ready for implementation

---

## Problem

The system is blind across its full call chain. No distributed tracing, no span hierarchy, no GenAI metrics, no log correlation. When a user reports a bad response there is no way to find the exact request in CloudWatch, see which tools the agent called, or measure where latency was spent.

---

## Call Chain

```
User → OpenWebUI Docker (Python function)
     → AgentCore Runtime Container (Python/LangChain/Bedrock)
     → LLM (Bedrock / Bifrost proxy) + Tools
```

---

## Chosen Approach: ADOT Collector-less, End-to-End

Full OpenTelemetry observability using AWS-native tooling:
- **ADOT Python SDK** (`aws-opentelemetry-distro`) on both OpenWebUI function and AgentCore harness
- **Collector-less** OTLP export directly to X-Ray OTLP + CloudWatch OTLP endpoints (SigV4 auth)
- **W3C `traceparent` header** propagates trace context from OpenWebUI → AgentCore
- **GenAI semantic conventions** via ADOT LangChain auto-instrumentation (`gen_ai.*` span attributes)
- **structlog → stdlib logging → OTel log bridge** for log-trace correlation

---

## Architecture

```
OpenWebUI Docker (has AWS creds)
  openwebui_function.py / openwebui_function_agentcore.py
  │  OTel root span: "agentse.openwebui.pipe"
  │    attributes: session.id, gen_ai.request.model, messaging.message_count
  │  → propagates W3C traceparent header
  │  → exports spans → X-Ray OTLP (SigV4, collector-less)
  │
  │ HTTP POST /invocations + traceparent header (local pipe)
  │ OR boto3 invoke_agent_runtime + botocore before-sign hook (cloud pipe)
  ▼
AgentCore Runtime Container
  CMD: .venv/bin/opentelemetry-instrument .venv/bin/python -m agentse_deepagent
  │  ADOT picks up traceparent → child span tree:
  │  "agentse.invoke"
  │    ├─ "agentse.memory.recall"
  │    ├─ "langchain.chat_model" (auto: gen_ai.*, input/output tokens, model)
  │    ├─ "agentse.stream" + span events per tool call
  │    └─ "agentse.memory.commit"
  │  structlog → stdlib logging → OTel log bridge
  │    trace_id + span_id injected into every log record
  │
  ├─ X-Ray OTLP → aws/spans (CloudWatch Transaction Search)
  └─ CW Logs OTLP → /aws/bedrock-agentcore/runtimes/<agent-id>

Visualization:
  CloudWatch GenAI Observability dashboard (Bedrock AgentCore tab, Preview)
  X-Ray trace waterfall
  CloudWatch Logs Insights: filter by trace_id
```

---

## Span Taxonomy

| Span Name | Service | Key Attributes |
|---|---|---|
| `agentse.openwebui.pipe` | openwebui-pipe | `session.id`, `gen_ai.request.model`, `messaging.message_count` |
| `agentse.invoke` | agentse-deepagent | `session.id`, `agent.name`, `agent.team`, `input.message_count`, `timing.ttfb_ms`, `timing.total_ms` |
| `agentse.memory.recall` | agentse-deepagent | duration implicit |
| `langchain.chat_model` | agentse-deepagent (auto) | `gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` |
| `agentse.stream` | agentse-deepagent | span events: `tool.start`, `tool.end` per tool invocation |
| `agentse.memory.commit` | agentse-deepagent | duration implicit |

---

## Files to Modify

| File | Change |
|---|---|
| `pyproject.toml` | Add `aws-opentelemetry-distro>=0.10.0` |
| `Dockerfile` | Change CMD to use `.venv/bin/opentelemetry-instrument` launcher |
| `scripts/04-deploy-agentcore.sh` | Add OTEL env vars; pre-create log group |
| `scripts/01-iam-exec-role.sh` | Add X-Ray IAM permissions |
| `src/agentse_deepagent/logging_config.py` | structlog stdlib backend + `_inject_trace_context` processor |
| `src/agentse_deepagent/entrypoint.py` | Custom spans: invoke, memory.recall, stream, memory.commit |
| `src/agentse_deepagent/streaming.py` | OTel span events in ToolTracer |
| `invoke/openwebui_function.py` | OTel singleton + root span + traceparent header injection |
| `invoke/openwebui_function_agentcore.py` | Same + botocore before-sign event hook |

**New files:**

| File | Purpose |
|---|---|
| `scripts/08-setup-observability.sh` | One-time CloudWatch Transaction Search + X-Ray config |

---

## Infrastructure Prerequisites

1. **CloudWatch Transaction Search** enabled (one-time) — required for spans to flow to `aws/spans`
2. **X-Ray IAM permissions** added to AgentCore execution role (`xray:PutTraceSegments`, `xray:PutSpans`, `xray:GetSamplingRules`, `xray:GetSamplingTargets`)
3. **CloudWatch log group** pre-created before first deploy: `/aws/bedrock-agentcore/runtimes/<agent-id>`

---

## Key Environment Variables (AgentCore container)

```bash
OTEL_PYTHON_DISTRO=aws_distro
OTEL_PYTHON_CONFIGURATOR=aws_configurator
OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED=true
OTEL_RESOURCE_ATTRIBUTES=service.name=${AGENT_NAME},deployment.environment=production,aws.log.group.names=/aws/bedrock-agentcore/runtimes/${AGENT_RUNTIME_ID}
OTEL_TRACES_EXPORTER=otlp
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://xray.${AWS_DEFAULT_REGION}.amazonaws.com/v1/traces
OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
OTEL_LOGS_EXPORTER=otlp
OTEL_EXPORTER_OTLP_LOGS_ENDPOINT=https://logs.${AWS_DEFAULT_REGION}.amazonaws.com/v1/logs
OTEL_EXPORTER_OTLP_LOGS_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_LOGS_HEADERS=x-aws-log-group=/aws/bedrock-agentcore/runtimes/${AGENT_RUNTIME_ID},x-aws-log-stream=runtime-logs,x-aws-metric-namespace=bedrock-agentcore
OTEL_TRACES_SAMPLER=parentbased_always_on
AGENT_OBSERVABILITY_ENABLED=true
```

---

## AWS + Anthropic Best Practices Applied

| Practice | How |
|---|---|
| W3C TraceContext propagation | `traceparent` header on all outbound calls |
| Collector-less OTLP (AWS 2026 best practice) | Direct export, no sidecar |
| GenAI semantic conventions | ADOT LangChain auto-instrumentation |
| Sampling via parent | `parentbased_always_on` — OWU root span decides sampling |
| Log-trace correlation | `trace_id`/`span_id` in structlog JSON + `aws.log.group.names` links CW logs to X-Ray traces |
| Session grouping | `session_id` as span attribute + `X-Amzn-Bedrock-AgentCore-Runtime-Session-Id` header |

---

## Verification Steps

1. Run `scripts/08-setup-observability.sh` — must complete without errors
2. Deploy with `scripts/04-deploy-agentcore.sh` — verify OTEL env vars in runtime config
3. Send a request via OpenWebUI that triggers a tool call
4. CloudWatch → Application Signals → Transaction Search: confirm waterfall `openwebui.pipe` → `agentse.invoke` → `langchain.chat_model` → `agentse.tool.*`
5. Logs Insights on `/aws/bedrock-agentcore/runtimes/<id>`: `filter trace_id = "<id-from-span>"` — all log lines for that request
6. CloudWatch GenAI Observability page → verify agent appears with token usage
7. Force an error — confirm `ERROR` status + exception on span

---

## Risks

| Risk | Mitigation |
|---|---|
| `opentelemetry-instrument` not at `.venv/bin/` | ADOT installs there; verify with `docker run ... ls .venv/bin/opentelemetry-instrument` |
| ADOT programmatic API for OWU function | `AwsOpenTelemetryDistro().configure()` less documented than launcher; verify import paths before committing |
| botocore event hook leaks between requests | De-register hook after each `invoke_agent_runtime` call |
| 100% sampling → CloudWatch cost | Set `OTEL_TRACES_SAMPLER_ARG=0.1` if costs are a concern |
| structlog stdlib migration changes log format | `ProcessorFormatter` preserves JSON; test LOG_FORMAT=console path |
