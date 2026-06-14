# agentse-deepagents-agentcore: Refined Deployment Plan

## Context

The current harness (`agentse-deepagents-harness`) deploys as an EKS pod via the AgentSE operator — build is Kaniko (single-arch amd64), deploy is a cross-project bump of `values-dev-eks.yaml`. AWS Bedrock AgentCore runs on Graviton (arm64), so a multi-arch image is required. This plan creates a **new sibling repo** (`agentse-deepagents-agentcore`) that:
- Carries an identical copy of the Python app source (harness repo untouched)
- Builds a multi-arch (amd64 + arm64) image via `docker buildx` + QEMU
- Deploys directly to AgentCore via Terraform — no operator, no EKS

The `bedrock-agentcore>=1.9.1` SDK is already a runtime dependency (`pyproject.toml:14`); `entrypoint.py` already speaks the `/invocations` contract. The Dockerfile already exposes 8080, runs as UID 1000, and sets `DOCKER_CONTAINER=1`. No app-level changes are needed.

---

## Architecture

```mermaid
flowchart LR
    subgraph New repo: agentse-deepagents-agentcore
        A[.gitlab-ci.yml] -->|lint + test| B[pytest / ruff]
        A -->|build stage| C[docker buildx\nlinux/amd64 + arm64\npush to ECR]
        A -->|deploy stage| D[terraform apply\ninfra/main.tf]
        D -->|awscc resource| E[AWS Bedrock AgentCore\nagent resource]
    end

    C -->|image URI| D
    E -->|pulls image| C
```

**Key design decisions vs. the draft:**
1. **Build: `docker:27` + `docker:27-dind` replaces Kaniko** — Kaniko can't do multi-arch manifests. Docker buildx + QEMU is the standard path.
2. **Deploy: `awscc` provider** — The classic `aws` provider (hashicorp/aws) does not yet have a stable `aws_bedrockagentcore_*` resource. The `awscc` (Cloud Control) provider exposes these resources faster. Both providers are declared in `backend.tf` so the `awscc_bedrockagentcore_agent` resource is available. The plan includes a validation step (Task 2 Step 5) to confirm the exact resource name after `terraform init`.
3. **Image tag is passed through CI artifact** — The build job writes `$TAG` to `build.env` (dotenv artifact), so the deploy job receives the exact tag without re-computing it.

---

## New Repo Layout

```
agentse-deepagents-agentcore/
├── .gitlab-ci.yml          ← new (draft is the right structure; refined below)
├── Dockerfile              ← copy from harness (no changes)
├── pyproject.toml          ← copy from harness
├── uv.lock                 ← copy from harness
├── deepagents.toml         ← copy from harness
├── AGENTS.md               ← copy from harness
├── src/                    ← copy from harness
├── tests/                  ← copy from harness
├── .env.example            ← copy from harness
├── .dockerignore           ← copy from harness
└── infra/
    ├── backend.tf          ← both aws + awscc providers
    ├── variables.tf
    ├── main.tf             ← awscc_bedrockagentcore_agent resource
    └── outputs.tf
```

---

## Task 1: Initialize repo

```bash
mkdir agentse-deepagents-agentcore && cd agentse-deepagents-agentcore
git init && git checkout -b main
# Copy from harness root:
cp ../agentse-deepagents-harness/{Dockerfile,pyproject.toml,uv.lock,deepagents.toml,AGENTS.md,.env.example,.dockerignore} .
cp -r ../agentse-deepagents-harness/{src,tests} .
mkdir infra
touch .gitlab-ci.yml
git add . && git commit -m "chore: initialize from harness source"
# Create GitLab project first, then:
git remote add origin https://code.siemens-energy.com/<group>/agentse-deepagents-agentcore.git
git push -u origin main
```

---

## Task 2: Terraform infra (`infra/`)

### `infra/backend.tf`

```hcl
terraform {
  required_version = ">= 1.7"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.50"
    }
    awscc = {
      source  = "hashicorp/awscc"
      version = ">= 1.0"
    }
  }
  backend "s3" {
    bucket = "<state-bucket>"           # set via -backend-config in CI
    key    = "agentse-deepagents-agentcore/terraform.tfstate"
    region = "eu-central-1"
  }
}
provider "aws"   { region = var.aws_region }
provider "awscc" { region = var.aws_region }
```

### `infra/variables.tf`

Variables: `image_tag`, `agent_name` (default `"agentse-deepagents"`), `ecr_registry`, `ecr_repo`, `bifrost_base_url`, `bifrost_api_key_secret_arn`, `execution_role_arn`, `aws_region` (default `"eu-central-1"`).

### `infra/main.tf`

```hcl
locals {
  image_uri = "${var.ecr_registry}/${var.ecr_repo}:${var.image_tag}"
}

resource "awscc_bedrockagentcore_agent" "deepagents" {
  agent_name         = var.agent_name
  execution_role_arn = var.execution_role_arn

  container_configuration = {
    container_uri = local.image_uri
    port          = 8080
    environment = [
      { name = "AGENT_NAME",       value = var.agent_name },
      { name = "BIFROST_BASE_URL", value = var.bifrost_base_url },
      { name = "LOG_FORMAT",       value = "json" },
    ]
    secrets = [
      { name = "BIFROST_API_KEY", secret_arn = var.bifrost_api_key_secret_arn }
    ]
  }
}
```

> **Note:** After `terraform init`, verify the resource name:
> ```bash
> terraform providers schema -json | python3 -c \
>   "import json,sys; [print(k) for k in json.load(sys.stdin)['provider_schemas'] \
>   .get('registry.terraform.io/hashicorp/awscc',{}).get('resource_schemas',{}).keys() \
>   if 'bedrock' in k.lower() and 'agent' in k.lower()]"
> ```
> Substitute the printed name into `main.tf` if it differs.

### `infra/outputs.tf`

Outputs: `agent_id`, `agent_arn`, `image_uri`.

### Validation

```bash
cd infra && terraform init && terraform validate
# Expected: "Success! The configuration is valid."
```

---

## Task 3: `.gitlab-ci.yml`

Key differences from the existing harness pipeline (which uses Kaniko + EKS bump):

| Harness pipeline | AgentCore pipeline |
|---|---|
| `kaniko` for single-arch build | `docker:27` + `docker:27-dind` + QEMU for multi-arch |
| Deploy: git clone + sed bump on `values-dev-eks.yaml` | Deploy: `terraform apply` on `infra/` |
| No Terraform stage | `hashicorp/terraform:1.9` deploy stage |

**Structural differences to the draft:**
- Add a **dotenv artifact** on `build:image` so the exact `$TAG` flows into `deploy:agentcore` without re-computation.
- Preserve the existing **proxy pattern** (`CODE_PROXY` + upper/lower case vars) exactly as in the harness CI — the draft had this right.
- Drop the `--junitxml` artifact upload (same GitLab 403 behaviour observed in harness; comment explains why, identical to `test:pytest` in harness).

```yaml
stages: [lint, test, build, deploy]

variables:
  PYTHON_IMAGE: "python:3.13-slim"
  DOCKER_IMAGE: "docker:27"
  DOCKER_DIND_IMAGE: "docker:27-dind"
  TERRAFORM_IMAGE: "hashicorp/terraform:1.9"
  AWS_REGION: "eu-central-1"
  UV_CACHE_DIR: ".cache/uv"
  PIP_DISABLE_PIP_VERSION_CHECK: "1"
  PIP_NO_CACHE_DIR: "1"
  http_proxy: "$CODE_PROXY"
  https_proxy: "$CODE_PROXY"
  HTTP_PROXY: "$CODE_PROXY"
  HTTPS_PROXY: "$CODE_PROXY"
  no_proxy: "127.0.0.1,localhost,.siemens.de,.siemens.net,.siemens.com,.siemens.io"
  NO_PROXY: "127.0.0.1,localhost,.siemens.de,.siemens.net,.siemens.com,.siemens.io"

workflow:
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
    - if: '$CI_COMMIT_REF_NAME == $CI_DEFAULT_BRANCH'
    - if: '$CI_COMMIT_TAG'

# lint:ruff and test:pytest — identical to harness (same image, uv sync --extra dev, cache key)
# NOTE: no artifacts block (same 403 behaviour as harness)

build:image:
  stage: build
  image: "$DOCKER_IMAGE"
  services:
    - name: "$DOCKER_DIND_IMAGE"
      alias: docker
  variables:
    DOCKER_TLS_CERTDIR: "/certs"
    AWS_DEFAULT_REGION: "$AWS_REGION"
  id_tokens:
    AWS_ID_TOKEN:
      aud: https://code.siemens-energy.com
  before_script:
    - <validate CICD_ROLE_ARN, AWS_ECR_DEEPAGENTS, AWS_ACCOUNT_ID_DEV>
    - apk add --no-cache aws-cli
    - export ECR_REGISTRY="${AWS_ACCOUNT_ID_DEV}.dkr.ecr.${AWS_REGION}.amazonaws.com"
    - <OIDC token → /tmp/web-identity-token, same pattern as harness but using aws-cli>
    - aws ecr get-login-password | docker login --username AWS --password-stdin $ECR_REGISTRY
    - docker run --privileged --rm tonistiigi/binfmt --install all
    - docker buildx create --name multiarch --driver docker-container --use
    - docker buildx inspect --bootstrap
  script:
    - |
      TAG="${CI_COMMIT_TAG:-main-$CI_COMMIT_SHORT_SHA}"
      docker buildx build \
        --platform linux/amd64,linux/arm64 \
        --push \
        --build-arg HTTP_PROXY --build-arg HTTPS_PROXY --build-arg NO_PROXY \
        -t "${ECR_REGISTRY}/${AWS_ECR_DEEPAGENTS}:${TAG}" .
      echo "IMAGE_TAG=${TAG}" >> build.env
  artifacts:
    reports:
      dotenv: build.env
  rules:
    - if: '$CI_COMMIT_REF_NAME == $CI_DEFAULT_BRANCH'
    - if: '$CI_COMMIT_TAG'

deploy:agentcore:
  stage: deploy
  image: "$TERRAFORM_IMAGE"
  needs:
    - job: build:image
      artifacts: true          # pulls IMAGE_TAG from build.env
  variables:
    AWS_DEFAULT_REGION: "$AWS_REGION"
    TF_VAR_image_tag: "$IMAGE_TAG"
    TF_VAR_ecr_registry: "${AWS_ACCOUNT_ID_DEV}.dkr.ecr.${AWS_REGION}.amazonaws.com"
    TF_VAR_ecr_repo: "$AWS_ECR_DEEPAGENTS"
    TF_VAR_bifrost_base_url: "$TF_BIFROST_BASE_URL"
    TF_VAR_bifrost_api_key_secret_arn: "$TF_BIFROST_SECRET_ARN"
    TF_VAR_execution_role_arn: "$TF_EXECUTION_ROLE_ARN"
    TF_VAR_aws_region: "$AWS_REGION"
  id_tokens:
    AWS_ID_TOKEN:
      aud: https://code.siemens-energy.com
  before_script:
    - apk add --no-cache aws-cli python3
    - <OIDC → AssumeRoleWithWebIdentity, same pattern>
    - cd infra
    - terraform init -backend-config="bucket=$TF_STATE_BUCKET" -backend-config="region=$TF_STATE_REGION" -input=false
  script:
    - terraform plan -input=false -out=tfplan
    - terraform apply -input=false -auto-approve tfplan
  rules:
    - if: '$CI_COMMIT_REF_NAME == $CI_DEFAULT_BRANCH'
```

---

## Task 4: GitLab CI/CD Variables

| Variable | Notes | Masked |
|---|---|---|
| `AWS_ACCOUNT_ID_DEV` | e.g. `935743310030` | no |
| `AWS_ECR_DEEPAGENTS` | ECR repo path | no |
| `CICD_ROLE_ARN` | Must add `bedrock-agentcore:*`, `iam:PassRole` to the existing `CPM-AI-DEV-FRA-SE-TERRAFORM-DEV` role, or create new | yes |
| `TF_BIFROST_BASE_URL` | Bifrost proxy URL | no |
| `TF_BIFROST_SECRET_ARN` | Secrets Manager ARN | yes |
| `TF_EXECUTION_ROLE_ARN` | IAM role AgentCore uses at runtime | no |
| `TF_STATE_BUCKET` | S3 bucket for state | no |
| `TF_STATE_REGION` | Region of state bucket | no |
| `CODE_PROXY` | Corporate proxy (if needed) | no |

**Runner requirement:** `docker:27-dind` requires `privileged: true` — confirm with platform team before first pipeline run.

---

## Verification

1. **Local arm64 smoke test** (confirms the image boots on Graviton target arch):
   ```bash
   docker buildx build --platform linux/arm64 --load -t deepagents-ac:local .
   docker run --rm -p 8080:8080 --env-file .env --platform linux/arm64 deepagents-ac:local &
   curl http://localhost:8080/ping   # expect {"status":"Healthy",...}
   ```

2. **Trigger CI pipeline** — push to main, watch lint → test → build → deploy all green.

3. **Verify multi-arch manifest in ECR**:
   ```bash
   docker buildx imagetools inspect <ecr-registry>/<repo>:main-<sha>
   # Expect: manifest list with linux/amd64 and linux/arm64 entries
   ```

4. **Verify AgentCore agent**:
   ```bash
   aws bedrock-agentcore list-agents --region eu-central-1
   # Expect: agentse-deepagents with status ACTIVE
   ```

5. **Invoke the agent**:
   ```bash
   aws bedrock-agentcore invoke-agent \
     --agent-id <id> --session-id test-1 \
     --body '{"prompt":"say hello"}' \
     --region eu-central-1 output.json && cat output.json
   ```