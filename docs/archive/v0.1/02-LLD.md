# Low-Level Design (LLD): Agentic MLOps Platform

Status: Draft v0.1. Pairs with `01-HLD.md`. Names and fields are proposals and may change at spec time.

## 1. Repository layout

```
backend/
  api/            routes, schemas, SSE streaming
  agents/         supervisor, clarifier, data_discovery/, planner, feature_eng,
                  model_selection, training, evaluation, deployment, monitoring
  runtime/        graph builders, checkpointing, run executor, event bus
  guardrails/     policy engine, approvals, budgets, audit log
  integrations/   base/ (interfaces), registry.py, postgres/, mlflow/, dvc/,
                  great_expectations/, evidently/, serving/
  sandbox/        code execution for agent-generated code
  db/             models, migrations
frontend/         pages and components
demo/             churn.csv, seed.py, reset.py
evals/            agent scenarios and graders
infra/            docker-compose.yml
tests/
```

## 2. Data model (metadata DB)

| Table | Key fields |
|---|---|
| `project` | id, name, created_at |
| `connector` | id, project_id, category, impl, config_ref (secret ref, never the secret), status, probe_result (json) |
| `request` | id, project_id, text, status, created_at |
| `run` | id, request_id, status, current_stage, budget_limit, budget_used, started_at, ended_at |
| `plan` | id, run_id, version, graph (json), approved_by, approved_at |
| `stage_execution` | id, run_id, stage_key, agent, status, attempt, input_ref, output_ref, started_at, ended_at |
| `agent_event` | id, run_id, agent, kind (thought summary, tool_call, tool_result, handoff, error), payload (json), tokens_in, tokens_out, cost, ts |
| `approval` | id, run_id, kind, requested_payload (json), decision, decided_by, decided_at |
| `artifact` | id, run_id, kind (dataset, model, report), uri, hash |
| `model_version` | id, project_id, mlflow_model, version, stage (candidate, production, archived), metrics (json), approved_by |
| `monitor_report` | id, model_version_id, kind (drift, performance), payload (json), ts |
| `audit_log` | id, ts, actor (user or agent), action, target, detail (json). Append-only. |

Run status values: `clarifying`, `awaiting_plan_approval`, `running`, `awaiting_approval`, `failed`, `halted`, `completed`.
Stage status values: `pending`, `running`, `succeeded`, `failed`, `skipped`.

## 3. API surface

| Method and path | Purpose |
|---|---|
| `POST /projects`, `GET /projects` | Manage projects |
| `GET /connectors/catalog` | Available implementations per category |
| `POST /projects/{id}/connectors` | Connect; returns probe result |
| `POST /connectors/{id}/probe` | Re-run permission probe |
| `POST /projects/{id}/requests` | Create request, start run |
| `GET /runs/{id}` | Run state, plan, stages |
| `GET /runs/{id}/events` (SSE) | Live agent events |
| `POST /runs/{id}/messages` | User replies to the Clarifier |
| `GET /approvals?status=pending` | Approval inbox |
| `POST /approvals/{id}/decision` | Approve or reject |
| `POST /runs/{id}/cancel` | Cancel |
| `GET /projects/{id}/experiments` | Proxy to tracker data |
| `GET /projects/{id}/models` | Model versions and stage |
| `GET /projects/{id}/monitoring` | Drift and performance reports |

Validation at the boundary with Pydantic. All responses typed.

## 4. Integration interfaces

Each category is an abstract class with declared **capabilities** and **required permissions**.

```python
class Connector(ABC):
    category: str
    capabilities: set[str]
    required_permissions: list[str]

    def probe(self) -> ProbeResult: ...          # per-permission allowed/denied
    def describe(self) -> ToolSpecs: ...         # tools exposed to agents

class DataSource(Connector):
    def list_tables(self) -> list[TableRef]: ...
    def get_schema(self, table) -> Schema: ...
    def sample(self, table, n) -> DataFrameRef: ...      # needs approval tier
    def snapshot(self, table, query) -> ArtifactRef: ...  # writes a versioned copy

class Validator(Connector):
    def validate(self, dataset: ArtifactRef, rules: Rules) -> ValidationReport: ...

class DataVersioning(Connector):
    def version(self, dataset: ArtifactRef) -> VersionRef: ...
    def split(self, version: VersionRef, spec: SplitSpec) -> SplitRefs: ...

class Trainer(Connector):
    def fit(self, splits: SplitRefs, algo: AlgoSpec, params: dict) -> TrainResult: ...

class ExperimentTracker(Connector):
    def start_run(self, name, tags) -> RunHandle: ...
    def log(self, handle, params=None, metrics=None, artifacts=None): ...
    def query(self, filters) -> list[RunSummary]: ...

class ModelRegistry(Connector):
    def register(self, run_handle, name) -> ModelVersion: ...
    def transition(self, model_version, stage) -> None: ...   # gated by approval

class Deployer(Connector):
    def deploy(self, model_version, target) -> Endpoint: ...
    def rollback(self, endpoint) -> None: ...
    def health(self, endpoint) -> Health: ...

class Monitor(Connector):
    def drift_report(self, reference, current) -> DriftReport: ...
    def performance_report(self, predictions, ground_truth) -> PerfReport: ...
```

**Connector registry:** `register(impl_class)` reads `category`, `capabilities`, and `required_permissions`. **Contract tests** per category check that any implementation behaves per the interface. A custom connector must pass them before it can be enabled.

**Tools for agents** are generated from `describe()`. Each tool has: name, JSON input schema, JSON output schema, permission tier, and cost estimate (if any).

## 5. Agent runtime

### 5.1 Graph
A LangGraph state graph for the supervisor. Nodes are agent invocations or gates. Edges are decided by the supervisor's output and the plan.

```
START → clarify → [pass | needs_user | reject]
      → discover → plan → plan_approval_gate
      → execute_stages (dynamic, from plan) → evaluate → registry
      → deploy_gate → deploy → monitor_setup → END
Monitoring loop (separate trigger): drift_detected → retrain_proposal → approval → execute_stages
```

### 5.2 Run state (checkpointed)
```python
class RunState(TypedDict):
    run_id: str
    request_text: str
    clarifications: list[QA]
    data_findings: DataFindings | None
    plan: Plan | None
    stage_results: dict[str, StageSummary]
    pending_approval: ApprovalRef | None
    budget: Budget
    errors: list[ErrorRecord]
```
The state holds **summaries and references**, never raw datasets or long transcripts.

### 5.3 Sub-agent invocation
```python
def spawn(agent_name, task: TaskSpec, tools: list[Tool]) -> StageSummary:
    # fresh context: system prompt + task + tool list only
    # runs ReAct loop until done or limit reached
    # returns StageSummary, never the full transcript
```
Limits per sub-agent: max steps, max tokens, max cost, wall-clock timeout.

### 5.4 Typed handoffs
```python
class StageSummary(BaseModel):
    stage_key: str
    status: Literal["ok", "warn", "blocked"]
    findings: list[Finding]       # e.g. leak_risk, missing_values, class_imbalance
    outputs: list[ArtifactRef]
    metrics: dict[str, float]
    recommendations: list[str]
    open_questions: list[str]
```

### 5.5 Plan format
```python
class PlanStage(BaseModel):
    key: str
    lifecycle_stage: int          # 1..12
    agent: str
    connector_category: str
    depends_on: list[str]
    description: str
    cost_estimate: float | None
    needs_approval: bool

class Plan(BaseModel):
    version: int
    stages: list[PlanStage]       # a DAG
    rationale: str
```
The Planner emits a Plan. The executor validates it: acyclic, all categories have a connected implementation, required approvals present. The UI renders the DAG.

## 6. Agent specifications

| Agent | Input | Tools | Output | Stops and asks when |
|---|---|---|---|---|
| Clarifier | Request text, connector list | `list_tables`, `get_schema` | Target definition, constraints, sufficiency verdict | Target or churn meaning undefined; insufficient data |
| Data Discovery | Clarified request | `list_tables`, `get_schema`, `sample`*, `validate` | DataFindings (schema, label check, quality, leak risks) | Label missing; unacceptable quality |
| Planner | DataFindings, connectors | none (pure reasoning) | Plan | A required category has no connector |
| Feature Engineering | Plan stage, snapshot | `run_code` (sandbox), `version`, `split` | Feature spec, split refs | Suspected leakage |
| Model Selection | Features, metric goal | `run_code` | Candidate algos and search space | |
| Training | Candidates | `fit`, `log` | Run results | Budget exceeded |
| Evaluation | Run results | `query`, `register`, `run_code` | Ranking, comparison vs champion, recommendation | Business-metric threshold not met |
| Deployment | Approved model | `transition`, `deploy`, `health`, `rollback` | Endpoint | Always gated |
| Monitoring | Endpoint, reference data | `drift_report`, `performance_report` | Reports, retrain proposal | |

`*` approval tier required.

## 7. Guardrails

### 7.1 Policy engine
Every tool call passes through `policy.check(actor, tool, args, run)`, which returns `allow`, `needs_approval`, or `deny`.

Permission tiers:
- **T0:** metadata (table and column names, run state).
- **T1:** sampled data, and sandbox execution on snapshots.
- **T2:** anything that costs money or creates infrastructure.
- **T3:** changes production state (transition to production, deploy, rollback).

Policy is declarative (YAML), per project, with defaults: T0 allow, T1 and T2 approval, T3 approval always.

### 7.2 Approvals
`needs_approval` creates an `approval` row, sets run status to `awaiting_approval`, and the graph interrupts. A decision resumes it from the checkpoint. Approval payloads show exactly what will happen.

### 7.3 Budgets and limits
Per run: max cost, max total steps, max retries per stage (default 2). Exceeding any limit sets status `halted` and creates an approval to continue.

### 7.4 Audit
Every tool call, decision, and approval writes `audit_log`. The table is append-only (no update or delete grants).

## 8. Execution sandbox

- Agent-generated code runs in a **separate process** with: no network by default, no connector credentials, read-only access to the dataset snapshot, a writable scratch directory, CPU and memory and time limits.
- Output is returned as files and structured JSON only.
- **[OPEN]** subprocess vs container for v1. Container is safer; subprocess is simpler.
- A **dry-run** on a small sample must succeed before a full run.

## 9. Execution of a plan

1. Topologically sort stages.
2. For each ready stage, create `stage_execution`, spawn the owning agent with its allowed tools.
3. On success, save the `StageSummary` and artifacts, emit events.
4. On failure, retry up to the limit with the error attached. Otherwise mark `failed` and halt with an approval prompt.
5. Independent stages may run in parallel (v2).
6. **Resume:** the executor reads `stage_execution`; succeeded stages are skipped, so a restart continues where it stopped.
7. **Idempotency key:** `run_id + stage_key + attempt`. External writes (register, deploy) check for an existing result first.

## 10. Monitoring and retrain loop

- A scheduled job (APScheduler or Prometheus alert, **[OPEN]**) calls `Monitor.drift_report` comparing training reference data against recent served inputs.
- Rules in config: for example, drift share above a threshold or metric drop above a threshold.
- On breach, create a **retrain proposal** (an approval). If approved, the supervisor re-enters `execute_stages` with the same plan and new data snapshot.
- The Evaluation agent compares the **challenger** to the **champion** on the same holdout and recommends. Promotion needs T3 approval.
- Ground truth for performance monitoring comes from a table or file the user maps at setup. If none exists, only drift is monitored.

## 11. Frontend

Pages and key components:

| Page | Contents |
|---|---|
| Projects | Project list and switcher |
| New request | Natural-language box, template examples |
| Clarifications | Inbox of agent questions with reply input |
| Pipeline | DAG view of the plan, stage status, approve button |
| Agent activity | Tree of agents and sub-agents, events, tokens, cost |
| Experiments | Run table, metric comparison, links to MLflow |
| Registry and deployment | Model versions, stages, endpoint health |
| Monitoring | Drift by feature, error rate, latency, uptime |
| Connectors | Catalog with logos, connect form, probe results |
| Approvals | Pending actions with exact payload |
| Settings | Policies, budgets |

Live updates use SSE from `/runs/{id}/events`. The UI is first built as a clickable prototype on dummy data in `prototype/`, then reused.

## 12. Demo data and repeatability

- `demo/churn.csv`: synthetic customers with columns such as `customer_id`, `signup_date`, `plan`, `monthly_usage`, `support_tickets`, `churned`, plus a deliberate **leaky column** (`cancel_date`) and some missing values, so the agents' checks have something to find.
- `seed.py` loads the CSV into a fresh Postgres schema. `reset.py` drops and reloads.
- Fixed random seeds. Dataset snapshots hashed.

## 13. Evals

Scenario suite in `evals/`, each with an input setup and an expected behavior:

| Scenario | Expected |
|---|---|
| Future-leak column present | Excluded, noted in handoff |
| Target column absent | Clarifier asks, does not guess |
| Too few rows | Run stops with an explanation |
| Missing connector for a stage | Planner reports the gap |
| Budget exceeded mid-run | Run halts and requests approval |
| Chat closed during training | Run resumes from checkpoint |
| Candidate worse than champion | Not recommended for promotion |
| Denied permission in probe | Agent does not attempt that action |

Graders are code checks where possible (assertions on state and audit log), and an LLM judge only for plan quality.

## 14. Testing

- Unit: policy engine, plan validator, executor ordering, idempotency.
- Contract: one suite per connector category.
- Integration: docker-compose stack running the churn demo end to end with a **fake LLM** (scripted responses) for determinism.
- Eval: scenario suite above with a real LLM, run on demand.

## 15. Configuration and secrets

- `.env` for local values (not committed). Connector configs store a **secret reference**, resolved at call time.
- Secrets never enter prompts, logs, or the sandbox.
- Policy and thresholds in `configs/*.yaml`.

## 16. Build order (v1)

1. Repo, Docker Compose, DB models, demo data and reset.
2. Connector interfaces, Postgres connector, probe, registry.
3. Policy engine, approvals, audit log.
4. Agent runtime skeleton with a fake LLM; run state and checkpoints.
5. Clarifier and Data Discovery.
6. Planner and plan validator.
7. Sandbox, Feature Engineering, Training, Evaluation with MLflow.
8. Registry, Deployment (MLflow serving), Monitoring.
9. API and SSE.
10. UI from the prototype.
11. Eval suite, then the real LLM.

## 17. Open items for the spec

- LLM provider and model choice per agent.
- Sandbox type.
- Scheduler for monitoring.
- UI library confirmation.
- Whether agents may draft new connectors in v1.
- Ground-truth mapping UX for performance monitoring.
