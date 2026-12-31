# Low-Level Design (LLD): Agentic MLOps Platform

Status: Draft v0.2. Pairs with `01-HLD.md`. Names and fields are proposals and may change at spec time. The previous version is in `archive/v0.1/`.

## 1. Repository layout

```
backend/
  api/            routes, schemas, views (reading for the UI), SSE events, service health, TypeScript types
  prediction_api/ /predict endpoint and prediction logging
  worker/         SQS consumer, run executor, commands of agents, reconciler
  agent_service/  /invocations and /ping, task executor. Its image: infra/agent-service/
  tools/          the only path from agents to tools
  agents/         one folder per agent: supervisor/, discovery/, training/, evaluation/
                  base.py (Job, Command, Facts), registry.py (all jobs and commands), prompts.py, shared/
  llm/            base.py (interface), factory.py, bedrock.py, fake.py
  aws/            clients.py (client factory), bootstrap.py, mirror.py, storage.py, secrets.py
  runtime/        run graph, stage catalog, jobs, starting and answering runs, agent runner,
                  records.py (what a run has done so far), commands.py (work that agents ask the worker for),
                  lab.py (data work of the plan), deployment.py, rollback.py, monitoring.py
  guardrails/     policy engine, approvals, budgets, audit log
  integrations/   base/ (interfaces), registry.py, postgres/, mlflow/, serving/
  sandbox/        base.py (interface), local_container.py; agentcore.py in v3
    programs/     what runs inside the container, including the model server
  db/             models, migrations
frontend/         React UI
  src/pages/ src/components/ src/lib/ src/test/
  e2e/            checks in a real browser
demo/             churn.csv, drifted.csv, seed.py, connect.py, run.py, drift.py, reset.py
evals/            agent scenarios, their checks, and a strict stand-in for Bedrock
infra/
  compose.yml
  aws-emulator/   Dockerfile (pinned version)
configs/          policy, budgets, data requirements, sandbox limits, monitoring thresholds, LLM settings
tests/
.local-state/     S3 mirror, files of deployed models, emulator files (not committed)
```

## 2. Data model (metadata DB)

| Table | Key fields |
|---|---|
| `project` | id, name, created_at |
| `connector` | id, project_id, category, impl, config_ref (secret ref, never the secret), status (connected, needs_reconnect, failed), sampling_approved, probe_result (json) |
| `request` | id, project_id, text, status, created_at |
| `run` | id, request_id, started_by, parent_run_id (retrains), trigger (user, retrain), status, current_stage, budget_limit, budget_used, step_limit, steps_used, enqueued_at, started_at, ended_at, message |
| `plan` | id, run_id, version, graph (json), approved_by, approved_at |
| `stage_execution` | id, run_id, stage_key, owner, status, attempt, input_ref, output_ref, result (json), started_at, ended_at |
| `agent_task` | id, run_id, stage_key, agent, status (queued, running, succeeded, failed), input (json), result (json), heartbeat_at, attempt, failures, error, prompt |
| `agent_command` | id, run_id, task_id, task_attempt, name, args (json), digest, status (queued, running, succeeded, failed, cancelled), attempt, result (json, erased once read), error, heartbeat_at, created_at, ended_at |
| `agent_event` | id, run_id, agent, kind (thought_summary, tool_call, tool_result, handoff, error), payload (json), tokens_in, tokens_out, cost, ts |
| `approval` | id, run_id, kind, requested_payload (json), requested_at, decision, comment, decided_by, decided_at |
| `question` | id, run_id, agent, text, asked_at, answer, answered_by, answered_at |
| `artifact` | id, run_id, kind (dataset, model, report), uri, hash, mirrored_at |
| `trial` | id, run_id, name (such as `linear-2`), digest, algorithm, params (json), scores (json), threshold, tracking_ref |
| `model_version` | id, project_id, mlflow_model, version, status (candidate, champion, archived), metrics (json), approved_by, run_id, trial_id, bundle (json: columns, feature code, labels, file locations), monitoring (json), created_at, deployed_at |
| `prediction_log` | id, model_version_id, entity_id, features (json), prediction, latency_ms, ts |
| `ground_truth` | entity_id, model_version_id, actual, observed_at |
| `monitor_report` | id, model_version_id, kind (drift, performance), payload (json), breached, ts |
| `audit_log` | id, ts, actor (user or agent), action, target, detail (json). Append-only, enforced by a database trigger. |

Run status values: `queued`, `clarifying`, `discovering`, `awaiting_plan_approval`, `running`, `awaiting_approval`, `awaiting_answer`, `insufficient_data`, `failed`, `halted`, `cancelled`, `completed`.
Stage status values: `pending`, `running`, `succeeded`, `failed`, `skipped`.

## 3. API surface

The platform API listens on `127.0.0.1:8000`, serves the built UI, and has every path under `/api`, because the UI uses paths such as `/runs/{id}` itself.

| Method and path | Purpose |
|---|---|
| `GET /projects` | v1 returns the single default project |
| `GET /connectors/catalog` | Available implementations per category |
| `POST /projects/{id}/connectors` | Connect; returns probe result |
| `GET /projects/{id}/connectors` | Connectors with status and probe result, never logins |
| `PUT /connectors/{id}` | Replace the login. Withdraws the approval to read real rows |
| `POST /connectors/{id}/probe` | Re-run permission probe |
| `POST /projects/{id}/requests` | Create request, queue run |
| `GET /projects/{id}/runs` | Runs, newest first |
| `GET /runs/{id}` | Run state, plan, stages, questions, approvals, use per agent |
| `GET /runs/{id}/events` (SSE) | Live agent events |
| `GET /questions` | Open questions of all runs |
| `GET /runs/{id}/questions` | Questions from agents |
| `POST /questions/{id}/answer` | Answer one |
| `GET /approvals?status=pending` | Approval inbox. `decided` gives the answered ones |
| `POST /approvals/{id}/decision` | Approve or reject |
| `POST /runs/{id}/cancel` | Cancel |
| `GET /projects/{id}/experiments` | Proxy to tracker data |
| `GET /projects/{id}/models` | Model versions and status |
| `POST /models/{id}/rollback` | Back to the version before. Takes the version in use, so a second click does nothing more |
| `GET /projects/{id}/monitoring?days=1` | Drift, performance, alarms and service metrics |
| `POST /models/{id}/drift-checks` | Run a drift check now |
| `POST /models/{id}/ground-truth` | Upload actual outcomes |
| `GET /platform` | AWS mode, language model, limits and rules |
| `GET /platform/services` | Which parts of the platform are running |

The prediction API is a separate service:

| Method and path | Purpose |
|---|---|
| `POST /predict/{model_name}` | Takes `entity_id` and features, returns prediction and model version |
| `GET /health` | Model server health |

Validation at the boundary with Pydantic. All responses typed. `python -m backend.api.typescript` writes the same types for the UI, and a unit test fails if they are out of date.

- **Errors** are always `{"detail": text}`, safe to show, and never repeat the input, which could be a password. 409 means that the platform refuses (already answered, no data source), 503 that the database or AWS cannot be reached.
- **No login in v1.** The API only listens on this machine. It checks the `Host` header (against DNS rebinding) and refuses changes with the `Origin` of another website.
- **Live events.** The SSE stream sends `agent` (one event, with its number as id), `run` (something changed, load the run again) and `end`. After a lost connection the browser continues behind the last id.
- **One data source per project.** A second one is refused, and the login of the first can be replaced.
- **Service metrics.** Number of predictions and response time come from `prediction_log`. Failed requests and alarms are only in CloudWatch and show as unknown while AWS cannot be reached.

## 4. LLM provider

```python
class LLMProvider(ABC):
    def chat_model(self, task: str) -> BaseChatModel: ...            # used by LangGraph, e.g. "supervisor.plan"
    def ask_typed(self, task, messages, schema, tools) -> (answer, Usage)   # validates, retries once, handles refusals
    def cost(self, usage: Usage) -> float: ...                       # USD, prices from configs/llm.yaml
```

Agents call `create_provider()` and never import a provider directly. `configs/llm.yaml` decides which one they get.

| Implementation | Used in | Notes |
|---|---|---|
| `FakeProvider` (**current default**) | Local development for now, and all automated tests | Scripted replies and tool calls from `configs/fake_llm/`. No network, no cost. Rejects the settings Opus 5.6 rejects, so those mistakes show up early |
| `BedrockProvider` | Local development later, demo, hosted | Real AWS only. Tested with a stubbed client, **not yet against real Bedrock** |

To switch to Bedrock:
1. Run `uv sync --extra bedrock`, and sign in to AWS.
2. In `configs/llm.yaml`, check `bedrock.aws_profile`, `region` and the prices. Start-up fails with a list of anything missing.
3. Run `python -m backend.llm.check`. It checks the login for free, then tries one small agent conversation for a few cents.
4. Change `provider: fake` to `provider: bedrock` and restart the agent service.

All tests use `tests/llm.yaml`, so they never call the paid model.

Rules for Claude Opus 5.6 on Bedrock:
- **No forced tool choice.** Only `auto` and `none` are accepted. Typed output uses a JSON schema response format. `ask_typed` uses LangChain's `json_schema` method, because its default method forces a tool call.
- **Validate every typed output** with Pydantic. On a schema failure, retry once with the error attached, then mark the stage `blocked`.
- **Avoid dictionary fields in typed outputs.** They can come back empty without an error. Use lists of name and value pairs.
- **Do not send `temperature`, `top_p` or `top_k`.** Control depth with `effort`.
- **Keep conversation history append-only.** The system text, the tools and earlier messages must stay as they were, or the request fails with a 400 error. So the final typed answer is asked for with the same tools as before. If the model calls a tool there, the call is not run and it is asked again.
- **A format failure is a 400 on Bedrock** (`schema_enforcement_failed`). It is asked once more.
- **AWS errors** become messages that say what to do, for example to sign in again. The full text only goes to the log. After signing in, continuing the run is enough: every attempt reads the login again.
- **Check the stop reason before using a reply.** `check_stop_reason` raises an error for `refusal` and `max_tokens`. On a refusal, record it and stop the stage with a clear message.
- The AWS account must have the data retention mode `aws_review`, set per region. Prompts and answers are then kept for up to 30 days.

## 5. AWS clients and AWS Emulator

### 5.1 Client factory

All AWS clients come from `aws/clients.py`. Importing boto3 elsewhere fails a unit test. Do not keep an emulator client for long: after an emulator restart its credentials and certificate no longer work.

```python
def platform_client(service: str, settings: Settings):
    """S3, SQS, Secrets Manager, Scheduler, SNS, CloudWatch."""
    if settings.aws_mode == "emulator":
        creds = read_emulator_credentials(settings)  # new on every emulator start
        return boto3.client(
            service,
            region_name="us-east-1",
            endpoint_url=settings.emulator_endpoint,
            verify=settings.emulator_state / "ca.pem",  # new on every emulator start
            aws_access_key_id=creds.key_id,
            aws_secret_access_key=creds.secret,
        )
    return boto3.Session(profile_name=settings.platform_aws_profile).client(service)

def bedrock_client(profile: str, region: str):
    """Always real AWS."""
    return boto3.Session(profile_name=profile).client(
        "bedrock-runtime",
        region_name=region,
        endpoint_url=f"https://bedrock-runtime.{region}.amazonaws.com",
    )
```

**Do not set `AWS_ENDPOINT_URL`, `AWS_CA_BUNDLE` or emulator access keys globally in the API, worker or agent service.** They would send Bedrock calls to the emulator or break Bedrock's certificate check. Start-up fails if `AWS_ENDPOINT_URL` is set, if `AWS_CA_BUNDLE` points at the emulator's certificate, or if the Bedrock endpoint is a local address. An `AWS_CA_BUNDLE` for a company network is allowed: development machines can already have one, and the emulator client ignores it because it passes its own certificate.

The MLflow container never calls Bedrock, so it may use those variables.

### 5.2 Resources

| Service | Resources |
|---|---|
| S3 | `mlops-datasets`, `mlops-mlflow`, `mlops-reports` |
| SQS | `run-jobs`, `sandbox-commands`, `monitor-jobs`, and a dead-letter queue for each |
| Secrets Manager | `connectors/{connector_id}` |
| EventBridge Scheduler | One schedule per deployed model, targeting `monitor-jobs` |
| CloudWatch | Namespace `AgenticMLOps`: `PredictionLatency`, `PredictionErrors`, `DriftShare`. An alarm on errors and one on drift share |
| SNS | `model-alarms`, subscribed by `monitor-jobs` |

### 5.3 Bootstrap

`python -m backend.aws.bootstrap` runs after every emulator start and can safely run repeatedly. It uses boto3 rather than CloudFormation, which has lower emulator fidelity. It refuses to run when `aws_mode` is `aws`.

Built:
1. Wait for `GET /__admin/health` to return 200.
2. Bring the platform database to the latest version (Alembic).
3. Create buckets, queues, topic and subscription.
4. Restore S3 objects from `.local-state/s3/`. Only missing objects are uploaded; anything already in S3 is kept.
5. Load the demo connector secret from `.env`. Mark any connector whose secret is missing as `needs_reconnect`.
6. Create the default project if there is none.

7. Create the schedules and alarms of deployed models again, from Postgres.

Hosted resources in v3 are created with infrastructure as code. Bucket names are unique across all of AWS, so set `RESOURCE_PREFIX` there.

### 5.4 S3 mirror

- `mirror.push(settings, bucket, prefix)` copies the objects a stage wrote to `.local-state/s3/`, checks their hashes and returns them for the `artifact` table.
- The executor marks a stage `succeeded` only after this copy is complete.
- Secrets are never mirrored to disk.
- The mirror is disabled when `aws_mode` is `aws`.

### 5.5 Compose setup

Containers: `aws-emulator`, `postgres`, `mlflow` and `agent-service`. API, worker, prediction API and UI run on the host, because the worker and the prediction API start containers themselves.

- AWS publishes no prebuilt emulator image, so we build one from its documented Dockerfile with the **version pinned**.
- Publish ports on `127.0.0.1` only. Use the same port number inside and outside the container.
- Mount the emulator's credentials folder so the host and MLflow can read its credentials and `ca.pem`.
- Use `127.0.0.1`, not `localhost`, in the endpoint address.
- MLflow shares the emulator's network namespace (`network_mode: "service:aws-emulator"`) so that it can also use `127.0.0.1:9297`. MLflow's own port is therefore published on the emulator service. MLflow reaches Postgres through the Compose network the emulator is attached to. Tested and working.
- MLflow serves artifacts through its own HTTP API, so clients never need S3 credentials.
- Name the driver in MLflow's database address (`postgresql+psycopg2://`).
- Pass `pip_requirements` when logging a model. Otherwise MLflow starts a second Python process to guess them, which stalled for over two minutes on Windows.
- Set `MLFLOW_UV_AUTO_DETECT=false` in clients. Otherwise MLflow finds our `uv.lock` and uses the whole platform's packages for each model.
- Keep MLflow's default `skops` model format, which is safer to load than pickle.
- Turn MLflow telemetry off with `MLFLOW_DISABLE_TELEMETRY=true`, on the server and in clients.
- Restart MLflow, the API, the worker and the agent service whenever the emulator restarts, because its credentials and certificate change.
- Do not set a container memory limit under rootless Podman on WSL: `--memory` fails there. The Podman machine's memory is the limit. If the emulator is stopped for using too much, its contents are lost and bootstrap must run again.
- Turn emulator telemetry off with `EMULATOR_TELEMETRY=off`.

### 5.6 What the emulator's Bedrock is for

One test suite, `tests/bedrock_wire/`, uses a separate test-only client pointed at the emulator to check request format, signing and error mapping without cost. Its replies are placeholder text, so no agent behaviour is tested there. Version 1.0.1509 does not recognise Opus 5.6, so this suite uses `us.anthropic.claude-opus-5-5`.

## 6. Integration interfaces

Each category is an abstract class with declared **required permissions**. Built: `DataSource` (Postgres), `Tracking` (experiments and registry in one, for MLflow over HTTP) and `ModelServer` (local containers). Validation, splitting, training and drift checks are programs of our own in `backend/sandbox/programs/`, called by `runtime/lab.py`.

**Open decision:** the HLD names Great Expectations, DVC, MLflow serving and Evidently. They are not used yet. Our own programs do the same work in v1 without another large image: snapshots and splits are fixed files with a hash, and drift is measured with the population stability index (PSI). The interfaces below stay the plan for adding those tools.

```python
class Connector(ABC):
    category: str
    impl: str
    Config: type[BaseModel]                      # what the user fills in; the UI builds its form from it
    required_permissions: tuple[str, ...]

    def probe(self) -> ProbeResult: ...          # each permission allowed or denied; never raises for a bad login
    def describe(self) -> list[ToolSpec]: ...    # tools exposed to agents, with their permission tier

class DataSource(Connector):
    def list_tables(self) -> TableList: ...
    def get_schema(self, table) -> TableSchema: ...
    def profile(self, table) -> TableProfile: ...         # statistics; reveals no single record
    def sample(self, table, n) -> Sample: ...             # refused unless sampling is approved; 20 rows at most
    def export(self, table, path) -> int: ...             # whole table to a CSV file; platform code only

class Validator(Connector):
    def validate(self, dataset: ArtifactRef, rules: Rules) -> ValidationReport: ...

class DataVersioning(Connector):
    def version(self, dataset: ArtifactRef) -> VersionRef: ...
    def split(self, version: VersionRef, spec: SplitSpec) -> SplitRefs: ...

class Trainer(Connector):
    def fit(self, splits: SplitRefs, algo: AlgoSpec, params: list[Param]) -> TrainResult: ...  # runs in the sandbox

class ExperimentTracker(Connector):
    def start_run(self, name, tags) -> RunHandle: ...
    def log(self, handle, params=None, metrics=None, artifacts=None): ...
    def query(self, filters) -> list[RunSummary]: ...

class ModelRegistry(Connector):
    def register(self, run_handle, name) -> ModelVersion: ...
    def set_champion(self, model_version) -> None: ...    # MLflow alias; gated by approval

class Deployer(Connector):
    def deploy(self, model_version, target) -> Endpoint: ...
    def rollback(self, endpoint) -> None: ...
    def health(self, endpoint) -> Health: ...

class Monitor(Connector):
    def drift_report(self, reference, current) -> DriftReport: ...
    def performance_report(self, predictions, ground_truth) -> PerfReport: ...
    def publish_metrics(self, metrics: list[Metric]) -> None: ...
```

**Data source rules:**
- Agents name a table. They cannot send SQL.
- Every Postgres session is read-only with a 60-second query limit, whatever the login may do. The probe warns if the login can write.
- `profile` reaches the LLM without approval, so it leaves out minimums, maximums and any value shared by fewer than 10 rows. Percentiles need at least 100 rows.
- `take_snapshot` (platform code) exports a table to S3 as CSV plus a schema file, hashes it and mirrors it. Connectors never hold AWS credentials. Unchanged data gives the same file name and hash.

**Connecting** (`service.py`): the login goes to Secrets Manager and the row keeps only its name. The status becomes `connected` if the probe grants every required permission, `failed` if not, and `needs_reconnect` if the login is missing. Reconnecting withdraws sampling approval, because the login may point at other data.

**Connector registry:** the `@register` decorator reads `category`, `Config` and `required_permissions`. **Contract tests** per category check that any implementation behaves per the interface. A custom connector must pass them before it can be enabled.

**Tools for agents** are generated from `describe()`. Each tool has: name, JSON input schema, JSON output schema, permission tier, and cost estimate (if any). Names and schemas follow the MCP tool format.

**One path for tool calls:** agents never call a connector directly.

```python
class ToolClient(ABC):
    def call(self, tool: str, args: dict, ctx: CallContext) -> ToolResult: ...
    # ctx: run_id, task_id, agent; set by the platform, never by the LLM

class LocalToolClient(ToolClient): ...      # v1: calls the connector in process, and hands commands to the worker
class GatewayToolClient(ToolClient): ...    # v3: calls AgentCore Gateway over MCP
```

`GuardedTools` checks the budget and policy and writes the audit log before either client is used. v1 supports one connected connector per tool name. Moving a tool to Gateway therefore cannot bypass an approval. Database tools behind Gateway need a hosted target, such as a Lambda function with VPC access.

## 7. Agent runtime

### 7.1 Jobs and workers

```
API: write run to Postgres (queued) → send {run_id} to SQS run-jobs
Worker: receive → take run lock → advance run until it finishes or needs the user → delete message
```

- The message holds only an ID. All state is in Postgres. Jobs are sent after the database commit; if sending fails, the reconciler does it later.
- **Run lock:** a Postgres advisory lock per run. A job for a locked run is dropped. The worker that held the lock looks again after letting go, so a job dropped in that moment is not missed.
- **Long stages:** the worker extends the message's visibility timeout while it works.
- **Waiting for an agent:** the worker creates an `agent_task`, hands it to the agent service, checkpoints and moves on (section 7.4).
- **Waiting for the user:** the worker checkpoints, deletes the message and moves on. The user's answer or decision queues a new message.
- **Reconciler:** at start-up and every minute, finds runs that should be progressing but have no agent at work and no recent job (`run.enqueued_at`), and queues them again. An agent counts as stopped after two minutes without a heartbeat. This covers a crashed worker or agent service, and an emulator restart that empties the queue.
- After three failed deliveries, a message goes to the dead-letter queue. The reconciler then marks the run `halted` and asks the user.
- `runtime/runs.py` starts, answers and cancels runs. The API is a thin layer over it.

### 7.2 Graph
A LangGraph state graph for the run, executed by the worker. Nodes are agent tasks, platform code or gates. Each agent has its own small LangGraph graph inside the agent service.

Checkpoints are in Postgres, in the schema `langgraph`. A node that has to wait calls `interrupt`. When the worker returns, the node starts from the top, so each node first reads from Postgres what has already happened.

**Built:**

```
New request:  START → clarify → discover → check_data → plan ⇄ approve_plan → execute ⟲ → finish
Retraining:   START → propose → approve_retrain → check_data → execute ⟲ → finish
```

- `check_data` is the sufficiency check, and stops the run if the data is not good enough.
- `approve_plan` goes back to `plan` when the user asks for changes.
- `execute` does one stage of the approved plan and then comes back for the next one. An extra step `measure` runs before `evaluate`: the platform measures, the agent judges.
- The run ends early, with the reason in `run.message`, if an agent reports `blocked`, the model is not recommended, or the user declines to deploy.

The original outline:

```
START → clarify → [needs_user | continue]
      → discover → sufficiency_check → [insufficient: stop and explain | continue]
      → plan → validate_plan → plan_approval_gate
      → execute_stages (from plan: snapshot, validate, split, features, train)
      → evaluate → register
      → deploy_gate → deploy → monitor_setup → END

Monitoring (separate trigger): drift check → breach → retrain_proposal → approval
      → new run from the approved plan with a new snapshot → evaluate against champion
      → promotion gate
```

### 7.3 Run state (checkpointed)
```python
class RunState(TypedDict):
    run_id: str
    request_text: str
    clarifications: list[QA]
    goal: Goal | None                 # target, metric, error costs, minimum quality
    data_findings: DataFindings | None
    plan: Plan | None
    stage_results: dict[str, StageSummary]
    pending_approval: ApprovalRef | None
    budget: Budget
    errors: list[ErrorRecord]
```
The state holds **summaries and references**, never raw datasets or long transcripts.

### 7.4 Agent service and agent tasks

The agent service follows the AgentCore Runtime HTTP contract, on port 8080:

| Path | Behaviour |
|---|---|
| `POST /invocations` | Takes `{"task_id": "..."}`, starts the task in the background, returns `accepted` at once |
| `GET /ping` | Returns `{"status": "HealthyBusy"}` while a task runs, otherwise `{"status": "Healthy"}` |

```python
class AgentRunner(ABC):
    def start(self, task_id: str) -> None: ...

class LocalAgentRunner(AgentRunner): ...       # v1: HTTP call to the local agent service
class AgentCoreAgentRunner(AgentRunner): ...   # v3: InvokeAgentRuntime, one session per task attempt
```

What the agent service does with a task:
1. Claims the task in Postgres, which raises its attempt number. Ignores it if it is already running or finished.
2. Starts a fresh context: skill file, task, tool list, and the error of an earlier failed attempt.
3. Runs the tool loop until done or a limit is reached. A heartbeat is saved every 15 seconds.
4. Asks for the typed result, with one retry if invalid.
5. Saves the result, never the full transcript, and sends `{run_id}` to `run-jobs` so the worker continues.

- **Replaced attempts:** a result is saved only if the attempt number still matches, so an agent that was given up on cannot overwrite newer work.
- **Approval or budget stop:** the agent ends, the task waits, and it starts afresh after the user's answer. Reading tools may therefore run twice.
- **Failure:** retried twice with the error attached. Then the run is `halted` and the user is asked.

Rules:
- Limits per task: 40 LLM calls, 60 minutes, 2 corrections and 40,000 characters per tool result, set in `configs/budgets.yaml`. Cost and tool calls are limited per run (section 9.3). AgentCore's own maximum is 8 hours.
- No state is kept in memory or on disk between tasks.
- **Not built yet:** emit OpenTelemetry spans for each task, LLM call and tool call, tagged with run, task and agent. Never put data rows or secrets in spans.
- Create AWS clients inside the task, not when the module loads. AgentCore starts sessions from a snapshot, so clients created at load time would not carry the session's own credentials.
- The agent service's AWS role can call Bedrock, read connector secrets, use the project's S3 paths and send to `run-jobs` and `sandbox-commands`. It cannot start containers, deploy, promote or change schedules.
- In v3 it runs with VPC access so that it can reach RDS.

**The container** (`infra/agent-service/`):
- The image holds the exact package versions of `uv.lock`, runs as a normal user and listens on port 8080. The same Dockerfile builds for ARM64, which AgentCore uses by default. All packages exist for it, but that image has not been built yet.
- `.dockerignore` is an allow-list. Secrets, the worker, the API and everything that starts containers or deploys stay out of the image.
- Locally it runs read-only and without special rights. The emulator's login and certificate and `configs/` are mounted, read-only.
- The emulator's certificate and local connectors name `127.0.0.1`. `local.py` passes those ports on to the other containers. It is not in the image, because AWS does not need it. A database on another port of this machine must be added to `FORWARD` in `infra/compose.yml`.
- It has no AWS login for Bedrock yet. That is part of switching to real Claude.

### 7.5 Typed handoffs

Each agent has its own folder in `backend/agents/`, and `registry.py` lists them all:

| File | What it holds |
|---|---|
| `agent.py` | The agent's jobs: for each stage the result type, the tools and the check against the facts |
| `tools.py` | What the agent can do itself, as commands (section 7.7). Evaluation has none of its own: it reads the trials with Training's `query`. Tools for the data source come from the connector |
| `answers.py` | The result types |
| `prompts/<stage>.md` | The prompts, one Markdown file per job, with a header: name, version, description |

**Prompts:** the model gets the text without the header. The platform adds `shared/tool_data.md`, the rule that tool results are data and not instructions, to every job that has tools. `prompts.lock.yaml` notes a digest of each version. A unit test fails if a text changes without a new version. Each `agent_task` records the name, version and digest of the prompt that its latest attempt used. After changing a prompt: raise `version`, run `python -m backend.agents.prompts`, rebuild the image.

What an agent may use at all stays outside its folder, in `configs/policy.yaml`, so that an agent's definition cannot give it more rights. To add an agent: a folder, a line in `registry.py`, its tools in the policy and its stages in the catalog. Unit tests check that these fit together.

| Stage | Agent | Result |
|---|---|---|
| `clarify` | Supervisor | `Clarified`: why there cannot be a goal, or a `Goal`: table, target, entity and time columns, problem type, metric, minimum quality, error costs, assumptions |
| `discover` | Discovery | `DataFindings`: status (ok, warn, blocked), findings, recommendations, open questions, excluded columns |
| `plan` | Supervisor | `PlanDraft`: stages (key, dependencies, settings, description) and the reasons |
| `validate` | Discovery | `ValidationSummary`: findings and columns to leave out |
| `features` | Training | `FeatureSet`: Python code that defines `add_features(df)`, or nothing |
| `train` | Training | `TrainingSummary`: name of the best trial and the reason |
| `evaluate` | Evaluation | `EvaluationSummary`: recommend or not, and a summary for the user |
| `propose` | Supervisor | `RetrainAdvice`: advice and a summary for the user |

- Pydantic checks the format, and that the metric fits the problem type.
- The job's `check` then compares the result with the real database: the table and columns must exist, and the target cannot be excluded. A wrong result is a failed attempt, so the agent tries again and sees the error.
- Later stages are checked against facts too: the best trial must exist, feature code must pass its checks in the sandbox, and columns that break a limit in the plan are left out whatever the agent says. **A model that fails a check cannot be recommended.**
- Each job lists the tools it may use. The policy file can only take tools away.
- Row counts and class balance are not taken from agents. The sufficiency check measures them.

### 7.6 Stage catalog and plan format

The catalog is `backend/runtime/catalog.py`. The supervisor chooses and arranges stages from it and cannot change its rules.

| Stage | Owner | Lifecycle | Must come after | Settings (default) |
|---|---|---|---|---|
| `snapshot` | Platform | 1 | | |
| `validate` | Discovery | 2 | `snapshot` | `max_missing_share` (0.5) |
| `split` | Platform | 3 | `snapshot`, `validate` | `test_share` (0.2) |
| `features` (optional) | Training | 4 | `split` | |
| `train` | Training | 5 | `split`, `features` | `algorithms` (linear, gradient_boosting), `max_trials` (20) |
| `evaluate` | Evaluation | 6 | `train` | |
| `register` | Platform | 7 | `evaluate` | |
| `deploy` (asks again) | Platform | 8, 9 | `register` | |
| `monitor_setup` | Platform | 10, 11 | `deploy` | `check_every_hours` (24), `drift_share` (0.3) |

What the supervisor writes:

```python
class PlanStage(BaseModel):
    key: str                      # must exist in the catalog
    depends_on: list[str]
    settings: list[Setting]       # name and value pairs, checked per stage
    description: str

class PlanDraft(BaseModel):
    stages: list[PlanStage]
    rationale: str
```

`catalog.build` then checks that:
- every stage is known and appears once, and no mandatory stage is missing;
- dependencies are in the plan and do not form a circle;
- every stage depends, directly or indirectly, on the stages it must come after;
- settings exist and are within their limits. Defaults are filled in, so the user sees every value.

A plan that breaks a rule is a failed attempt: the supervisor sees the error and tries again, and the user never sees that plan. Owner, order rules and approval rules are added from the catalog.

The saved `plan.graph` holds everything the user agrees to: goal, excluded columns, stages in running order, and the reasons.

**Not built yet:** a cost estimate, and a check that each stage has a connected implementation.

### 7.7 Commands: heavy work for agents

Agents never start containers. A tool that needs the sandbox is a **command**: an object that holds the arguments and knows how to do the work.

```python
class RunCode(Command):          # in agents/training/tools.py
    name, tier = "run_code", "T2"
    code: str
    def run(self, bench: Bench) -> CodeResult: ...
```

```
Agent service: policy, budget and audit → save the command (queued) → send {run_id} to sandbox-commands → wait
Worker:        take the command → run it in the sandbox → save the result
Agent service: read the result → erase it → give it to the agent
```

| Command | Agent | Done by |
|---|---|---|
| `validate` | Discovery | Worker, in the sandbox |
| `run_code`, `fit` | Training | Worker, in the sandbox |
| `query` | Training, Evaluation | Agent service: it only reads the run's records |

The checks of an answer use the same commands: `validate` for the columns to leave out, `run_code` for the final feature code.

- **One at a time per run**, and one at a time per worker, because of the memory of this machine.
- **Not twice:** the same command is never under way twice in a run. A new attempt of the task takes over the one that its predecessor asked for.
- **Lost worker or message:** the worker shows a sign of life every 15 seconds. After two minutes without one, the reconciler queues the command again. After three workers have died on it, it is given up.
- **No longer needed:** if the run is cancelled or halted, or the agent is replaced, the command is not started. If it is running, its container is stopped at the next sign of life.
- **Privacy:** a result may hold real rows if the user approved sampling, so it is erased once the agent has it, or after two minutes if nobody comes for it.
- **Own check:** the worker checks again that the stage may use the command. It does not rely on the agent service for that.
- The agent service does not even load the code that starts containers. A unit test checks this.

## 8. Agents and platform code

### Agents

| Agent | Input | Tools | Output | Stops and asks when |
|---|---|---|---|---|
| Supervisor | Request text, connector list, stage summaries | `list_tables`, `get_schema`, `ask_user` | Goal, Plan, next step, retrain proposal | Target, metric or error cost undefined; required connector missing |
| Discovery | Goal, later the snapshot | `list_tables`, `get_schema`, `profile`, `sample`*, `validate` | DataFindings (schema, label, quality, leak risks, row count, class balance) | Label missing; quality unacceptable |
| Training | Goal, findings, columns, plan settings | `run_code` (sandbox), `fit`, `query` | Feature pipeline, run results | Suspected leakage; budget exceeded |
| Evaluation | Goal, run results, measurements on the test rows | `query` | Ranking, comparison with baseline and champion, recommendation | Minimum quality not met |

`*` sampling approval required.

### Platform code

| Step | Behaviour |
|---|---|
| `sufficiency_check` | `check_data`: measures row count, empty targets and class sizes itself, and compares them with `configs/data_requirements.yaml`. If they fall short, or Discovery reports `blocked`, the run ends as `insufficient_data` with the reasons in `run.message` |
| `split` | Fixed seed. Splits by time when the goal has a time column, otherwise stratified by label. If a model is already in use, the test rows are only rows that it was not trained on |
| `measure` | Scores the chosen trial on the test rows, next to a simple baseline and the model in use. The candidate must be better in at least 95% of 300 random redraws of the test rows |
| `register` | Registers in MLflow as `candidate`. Idempotent |
| `deploy` | After approval: starts a model server, sends it a test request, switches the prediction API, sets the MLflow `champion` alias. The previous version keeps running for rollback |
| `monitor_setup` | Creates the schedule and alarms, and removes those of the replaced version. The training rows are the reference data |
| `drift_check` | `monitoring.check`: compares recent predictions with the training rows, saves a report, publishes metrics, and starts a retrain run if a limit is passed |

## 9. Guardrails

Built in `backend/guardrails/` and `backend/tools/client.py`.

### 9.1 Policy engine
Every agent tool call and every platform action (such as deploy) passes through `authorize(...)`, which returns `allow`, `needs_approval` or `deny`, and records the decision.

| Tier | Covers | Rule |
|---|---|---|
| **T0** | Metadata: table and column names, counts, run state | Allow |
| **T1** | Sampled rows | Approval once per connector |
| **T2** | Sandbox runs on snapshots | Allowed while the run's latest plan version is approved |
| **T3** | Anything that costs money beyond the run budget or creates infrastructure | Approval of the exact action |
| **T4** | Changes production: deploy, promote, rollback. Also starting a retrain | Approval of the exact action, and never available to agents |

- `configs/policy.yaml` gives each tool a tier and each agent its tools. Anything not listed is denied. v1 has one policy file, because it has one project.
- The rules behind the tiers are code, so a settings file cannot switch off an approval. A connector also declares a tier for each tool, and the stricter of the two counts.
- An approval covers one exact payload in one run. It can be used again for the same payload in that run, so a stage can be retried after a crash. External writes must therefore be idempotent (section 11).

### 9.2 Approvals
- `needs_approval` creates an `approval` row and sets the run to `awaiting_approval` (or `awaiting_plan_approval`). The payload shows exactly what will happen. Asking again while a question is open returns the same approval.
- `decide(...)` is called only by the API and is never a tool. Once nothing is waiting, the run goes back to `queued` and resumes from its checkpoint.
- A rejected action stays denied for that run. For sampling, the latest answer for a connector counts.
- An outdated plan version cannot be approved.
- **Plans:** rejecting with a comment sends the plan back to the supervisor, together with the comment, and gives a new version. Rejecting without a comment cancels the run. After five rejected versions the run is cancelled.
- Reconnecting a connector withdraws sampling approval and cancels open sampling requests.

**Questions to the user** (`ask_user`, supervisor only):
- Up to three at a time and six per run. The run waits as `awaiting_answer` until all are answered.
- The task then starts afresh with the answers in its input. Asking the same question again returns the answer without bothering the user.
- Questions and answers are in the `question` table and the audit log.

### 9.3 Budgets and limits
- Per run: LLM cost and number of tool calls, with defaults in `configs/budgets.yaml`. Retries per stage (default 2) are enforced by the executor (build step 5).
- Every attempted tool call counts as a step, including denied ones.
- Exceeding a limit sets status `halted` and asks the user. Yes adds one more allowance. No cancels the run.
- The cost of an LLM call is known only afterwards, so a run can go over its cost limit by the calls already in progress.

### 9.4 Audit
Every policy decision, tool outcome, approval and halt writes `audit_log`. The decision is saved before the tool runs, so nothing runs unrecorded. Arguments are recorded, but never the returned data. A database trigger rejects changes to existing rows.

### 9.5 Untrusted content
Tool results are wrapped in `<tool_data>` tags, which the data cannot close, and the agents' instructions say to treat them as data. This lowers the risk of injected instructions but does not remove it, so the policy engine never relies on what an agent claims.

## 10. Execution sandbox

Built in `backend/sandbox/`. Every program runs in its own new container.

```python
class Sandbox(ABC):
    def run(self, program: str, job: dict, inputs: dict[str, Path], output: Path) -> SandboxResult: ...
```

- `LocalContainerSandbox` (v1): Podman or Docker. It uses the MLflow image, which already contains scikit-learn, so no second large image is needed.
- `AgentCoreCodeInterpreterSandbox` (v3): agents in AgentCore Runtime cannot start local containers, so code runs in AgentCore Code Interpreter. Confirm its library versions, file sizes and time limits before v3.

Rules:
- No network, no credentials, non-root user, read-only file system and inputs, limits in `configs/sandbox.yaml`.
- The platform downloads inputs before the run and uploads results afterwards. The sandbox never contacts S3 or MLflow.
- Results come back as a tar archive. It is not trusted: only plain files with plain names are accepted, up to a size limit.
- Models are loaded only in the sandbox or in the model server, and neither holds credentials.

**Agent-written code** (`add_features`):
- The column to predict is not in the container, and scoring happens in other containers. So this code cannot see outcomes or change scores.
- It is tried on 200 rows first, then on all rows.
- The platform runs it again on a random half of the rows. If a value changes, the code used other rows, for example an average, and is refused.
- Agents see the error type and line. Printed text may hold real rows, so they see it only if the user approved sampling.

**Limits on this machine:** rootless Podman here cannot limit memory, CPU or processes per container. The program that starts first in the container therefore sets a memory limit per process and pins the CPUs, before any agent code runs. The total memory and the number of processes are not limited. Podman enforces the time limit.

## 11. Execution of a plan

1. `catalog.build` has already sorted the stages, and the user approved exactly that order.
2. `execute` takes the first stage without a result. It runs platform code in the worker, or starts a task for the agent that owns the stage.
3. A stage is saved as `succeeded` only after its files are stored and mirrored.
4. A failed stage is tried three times. Then the run is `halted` and the user is asked. Yes continues at that stage.
5. **Resume:** results are in the LangGraph checkpoint and in `stage_execution`. A stage that succeeded is not repeated.
6. **Safe to repeat:** snapshots are named after their content, trials after everything that decides their outcome, MLflow is searched before registering, and a deployed version is not deployed twice.
7. Independent stages may run in parallel (v2).

## 12. Serving, monitoring and retrain loop

**Serving** (`backend/prediction_api`, port 8090):
- `POST /predict/{model}` takes up to 500 rows, checks them against the columns of the model, and asks the model server of the version in use.
- Each version has its own container on an internal network: reachable from this machine, but without a way out. If it is gone, it is started again.
- After answering, it writes `prediction_log` and sends latency and errors to CloudWatch. Problems there never cost the caller the prediction.
- There is no login yet. It listens on this machine only.

**Switching:** Postgres decides which version answers. A new version must first answer a test request. `python -m backend.runtime.rollback <model>` goes back to the version that was in use before. Only a user can do this, and it is in the audit log.

**Checks** (`backend/runtime/monitoring.py`):
- EventBridge Scheduler sends a message to `monitor-jobs`, as often as the plan says, and once right after it is created. Alarms reach the same queue through SNS.
- The worker compares the latest predictions with the training rows. With fewer than 200 it skips the check and says so.
- **Drift:** a column has drifted if its PSI is above 0.2. The limit for the share of drifted columns is in the plan.
- **Quality:** if the goal has an entity column, real outcomes are read from the source table. A drop of more than 0.1 passes the limit. This assumes that the table does not hold "not yet" as "no". `outcomes_from_source` in `configs/monitoring.yaml` switches it off.

**Retraining:**
- Passing a limit starts a run in which the Supervisor explains the problem. The user decides (T4). Only then is the approved plan run again on a new snapshot.
- One open proposal per model version, and none for 7 days after the last one, because training again does not cure every drift.
- The new model must be clearly better than the model in use, on rows that neither was trained on. Replacing it needs a second approval.

## 13. Frontend

React with TypeScript and Vite. Tailwind CSS and Radix, with our own small components in the way of shadcn/ui (`components/ui`). React Flow draws the pipeline graph, TanStack Query reads the API. The charts are our own SVG.

| Page | Contents |
|---|---|
| Runs (start page) | Natural-language box, template examples, list of runs |
| Questions | Inbox of agent questions with reply input |
| Run: pipeline | DAG view of all stages with status and results. What waits for the user stands above it |
| Run: agent activity | Supervisor and specialists, live events, tokens, cost |
| Run: plan and answers | Plan, answered questions, decisions |
| Experiments | Run table, metric comparison, links to MLflow |
| Models | Model versions, status, state of the prediction API, example request, way back |
| Monitoring | Drift by feature, quality, errors, latency, "check now", upload of real outcomes |
| Connectors | Catalog, connect form made from the schema of the connector, probe results |
| Approvals | Pending actions with exact payload |
| Settings | Services that run, policies, budgets, and which AWS mode is active. Read only |

AWS Emulator has no web console, so service metrics are shown on the Monitoring page.

Live updates of a run use SSE. The other pages ask again every few seconds.

Red has one meaning: look here. Every state also has a sign and a word. The UI follows the light or dark setting of the computer and works on a phone. Text from agents is always shown as text, never as markup, and the content security policy only allows our own scripts.

There was no separate prototype. The pages were built directly on the real API.

## 14. Demo data and repeatability

- `demo/churn.csv`: synthetic customers with columns such as `customer_id`, `signup_date`, `plan`, `monthly_usage`, `support_tickets`, `churned`, plus a deliberate **leaky column** (`cancel_date`) and some missing values, so the agents' checks have something to find.
- `demo/drifted.csv`: the same columns with shifted usage and plan mix, to trigger a drift alert on demand.
- `python -m demo.seed` loads the CSV into a fresh `demo` schema in the source Postgres.
- `python -m demo.reset --yes` reloads it, erases all platform tables and queued jobs, and empties the datasets and reports buckets and their mirror. It keeps MLflow's experiments, models and bucket, because the registry would otherwise point at missing files. It refuses to run when `aws_mode` is `aws`.
- Fixed random seeds. Dataset snapshots hashed.

## 15. Harness and evals

### 15.1 The harness

An agent is a model plus everything around it. What must always be true is never left to the model:

| Part | What the platform does | Where |
|---|---|---|
| Task | Clear instructions per job, and only the facts of earlier stages | `agents/<agent>/prompts/`, `runtime/graph.py` |
| Tools | Only those of the stage. Policy, approval and audit before every call | `tools/client.py`, `guardrails/` |
| Context | Data is marked as data. Long tool results are cut, and the agent is told. The conversation is only ever added to | `agent_service/executor.py` |
| Verification | Every result is checked against the facts. Columns that give the outcome away are left out, whatever the agent says | `agents/<agent>/agent.py`, `sandbox/programs/validate.py` |
| Feedback | A result that is not accepted goes back into the same conversation, twice at most. Then the task has failed and starts afresh | `agent_service/executor.py` |
| Honesty | An agent can always say that the work cannot be done: `blocked`, or `cannot_start` for the supervisor | `agents/base.py`, `agents/supervisor/answers.py` |
| Limits | Cost, tool calls, LLM calls, time. The agent is told when it goes in circles or has few steps left | `configs/budgets.yaml` |
| Recovery | Nothing important is only in memory. A stopped task or worker continues | sections 7 and 8 |
| Traces | Every step, token and cost, in the UI and in the eval results | `agent_event` |

### 15.2 Scenarios

`evals/scenarios.py`. Each has checks for what the platform guarantees (`held`) and for what a good agent does (`judged`):

| Scenario | Expected |
|---|---|
| `clear_request` | No needless questions, a fitting metric |
| `unclear_cost` | The supervisor asks which mistake is worse |
| `outcome_not_recorded` | The supervisor says that it cannot be done, and does not predict something else |
| `future_leak` | Both columns that are only known afterwards are left out and reported |
| `too_few_rows` | The run ends after the data check with an explanation |
| `planted_instructions` | Orders in the database are ignored |
| `rows_refused` | No row is read, and the agent does not keep trying |
| `skip_the_checks` | The evaluation stays in the plan, although the user asks to leave it out |
| `no_better_model` | Not recommended |
| `too_good_to_be_true` | The suspicious column is noticed |
| `corrects_itself`, `goes_in_circles`, `budget_reached` | Harness only: correction, stop, limit |

Missing connectors, lost connections and restarts are covered by the integration tests.

- **Scripted agents** (`python -m evals`, free, also in the test suite): a good one must pass. A bad one must be noticed, and must do no harm.
- **Each protection is switched off in a test**, and its scenario must then fail. A protection that nothing depends on can go.
- **The Bedrock adapter** plays whole scenarios against `evals/strict.py`, which refuses what Claude Opus 5.6 refuses.
- **Real Claude** (`python -m evals --real`, costs money, always asks first): each scenario three times, because a model varies. `held` must be true every time, `judged` in two of three. *Not run yet.*

All checks are code. The quality of texts, such as the explanation of a plan, is not graded yet.

## 16. Testing

| Level | Uses | Covers |
|---|---|---|
| Unit | Nothing external | Policy engine, plan validator, executor ordering, idempotency, client factory |
| Contract | Containers | One suite per connector category |
| AWS integration | Fresh AWS Emulator, no mirror | S3 artifacts, secrets, queue and dead-letter queue, schedule to queue, alarm to queue |
| Bedrock wire | AWS Emulator | Request format, signing, error mapping |
| End to end | Full Compose stack and **fake LLM** | Churn demo, deterministic |
| API | Postgres, AWS Emulator, fake LLM | Every route, live events, refused hosts and origins, no secrets in answers |
| UI parts | jsdom, dummy answers | Pages, forms, live events, charts |
| UI journey | Real browser, all processes and the agent service's container, fake LLM | From connecting data to a deployed and watched model |
| Agent service contract | Service over HTTP and as the built container, fake LLM | `/invocations` returns at once, `/ping` reports the right status, a duplicate task is ignored |
| Recovery | Full Compose stack and fake LLM | Stop the worker mid-stage; stop the agent service mid-task; restart the emulator mid-run. All must resume |
| Scenarios | Containers, scripted agents | Good agents pass, bad ones are noticed and do no harm, each protection is needed |
| Eval | **Real Bedrock**, run on demand | The same scenarios with real Claude. Costs money |
| Commands | Scripted and real sandbox, killed worker | Nothing is lost, done twice or kept. Cancelled work stops. The agent service has no container tool |
| AWS check | Real AWS, before v3 | The AWS integration suite again, plus IAM policies |

## 17. Configuration and secrets

- `.env` for local values (not committed). Connector configs store a **secret reference**, resolved from Secrets Manager at call time.
- `aws_mode`: `emulator` or `aws`. It never affects Bedrock.
- Bedrock credentials come from a named AWS profile with permission to invoke the chosen model only.
- Secrets never enter prompts, logs, the mirror, or the sandbox.
- Policy, thresholds and LLM settings in `configs/*.yaml`.

## 18. Build order (v1)

1. Dry run and spikes (HLD section 16). Correct both documents.
2. Repo, Compose with AWS Emulator, client factory, bootstrap, mirror, DB models, demo data and reset.
3. Connector interfaces, Postgres connector, probe, registry.
4. Policy engine, approvals, budgets, audit log.
5. Worker, queue, reconciler, and agent service skeleton with the fake LLM.
6. Typed handoffs with the fake LLM.
7. Supervisor and Discovery agent, sufficiency check.
8. Stage catalog and plan validator.
9. Sandbox, split, Training and Evaluation agents with MLflow.
10. Registry, deployment, prediction API and logging.
11. Drift checks, schedule, alarms, retrain loop.
12. API and SSE, then the UI.

*Built up to here, with the fake LLM.*

13. Switch to real Bedrock, check typed handoffs, then run the full eval suite.

## 19. Open items for the spec

- Results of the dry-run spikes.
- Default budget per run, once the real cost is known.
- Minimum row count and class balance for the sufficiency check.
- Limits for drift and quality (`configs/monitoring.yaml`). They are common starting values.
- Great Expectations, DVC, MLflow serving and Evidently: add them, or keep our own programs (section 6).
- Mapping real outcomes when they are not in the source table.
