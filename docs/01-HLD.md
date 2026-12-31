# High-Level Design (HLD): Agentic MLOps Platform

Status: Draft v0.2. Items marked **[SPIKE]** must be proven by the dry run (section 16) before the code depends on them. The previous version is in `archive/v0.1/`.

## 1. Purpose

A platform where a user describes an ML goal in plain language (for example, "build a churn model from my Postgres") and a small team of agents carries out the full MLOps lifecycle: ingest, validate, engineer features, train, evaluate, register, deploy, monitor, and retrain. Humans approve the risky steps.

## 2. Goals and non-goals

### Goals (v1)
- Natural-language request in, working registered and served model out.
- The pipeline is **composed by agents from the data**, using a catalog of stages. Safety-critical stages are always included.
- Connectors are **interfaces by category**; concrete tools plug in behind them.
- Every run is visible in a UI: plan, agent activity, experiments, monitoring, approvals.
- Runs are resumable, auditable, and repeatable with dummy data.
- Local development uses the same AWS APIs as the hosted version, through AWS Emulator.

### Non-goals (v1)
- Sign-up, authentication, multi-tenancy.
- Production hosting, enterprise or private-network deployment (v3).
- More than one project in the UI (v2). The database is already keyed by project.
- Multiple simultaneous data sources in one run (design for it, do not build it).
- Batch or streaming inference. v1 serves over HTTP only.
- Real customer data. v1 uses dummy data only.

### Success criteria (v1 churn demo)

Starting targets. Adjust them after the dry run.

| Measure | Target |
|---|---|
| End-to-end run on the demo data | Completes with no manual code changes |
| Model quality | Beats a simple baseline on the held-out test set, on the metric the user approved |
| Leaky column in the demo data | Never used for training |
| LLM cost per run | Stays within the run's budget limit |
| Worker killed mid-run | Run resumes without repeating finished stages |

## 3. Users and primary flow

- **User:** a data or product person with data in a database. Owns the business meaning of the target (what "churn" means) and the acceptable error cost.
- **Platform operator:** installs the platform and adds connectors (v1: the same person).

Primary flow:
1. User connects a data source in the Connectors page.
2. User creates a request in plain language.
3. Supervisor clarifies the goal: target meaning, metric, cost of errors.
4. Discovery agent inspects the data. **Only then** does the platform decide whether the data is sufficient. If not, the run stops and explains why.
5. Supervisor proposes a pipeline from the stage catalog. UI shows it as a graph.
6. User approves the plan.
7. Stages execute. Costly or production-changing actions pause for approval.
8. Model is registered, served, and monitored. Every prediction is logged. The UI shows dashboards.
9. A scheduled or manual drift check that finds a problem creates a retrain proposal. The user approves the retrain, and separately approves promoting the new model.

## 4. The 12 lifecycle stages and who owns them

All 12 are in v1. "Platform code" means ordinary, deterministic code with no LLM.

| # | Stage | Owner | Integration category | Mandatory in every plan |
|---|---|---|---|---|
| 1 | Data ingestion | Discovery agent | `DataSource` | Yes |
| 2 | Data validation | Discovery agent | `Validator` | Yes |
| 3 | Data versioning and splits | Platform code | `DataVersioning` | Yes |
| 4 | Processing and feature engineering | Training agent | `Sandbox` | No |
| 5 | Experimentation | Training agent | `Trainer`, `ExperimentTracker` | Yes |
| 6 | Evaluation | Evaluation agent | `ExperimentTracker` | Yes |
| 7 | Model registry | Platform code | `ModelRegistry` | Yes |
| 8 | Deployment | Platform code | `Deployer` | Yes, after approval |
| 9 | Serving and inference | Platform code | `Deployer` | Yes |
| 10 | Monitoring | Platform code | `Monitor` | Yes |
| 11 | Drift detection | Platform code | `Monitor` | Yes |
| 12 | Continuous training | Supervisor (restarts at stage 1 with a new snapshot) | all of the above | On proposal |

**Splits come before feature engineering.** Encoders, scalers and imputers are fitted on training data only, then applied to validation and test data. The test set is used once, for the final evaluation.

## 5. System context

```mermaid
flowchart LR
    U[User] --> UI[Web UI: React]
    UI --> API[Backend API]
    API --> META[(Postgres: platform state)]
    API --> Q[[SQS: run jobs, agent commands]]
    Q --> W[Worker: run executor]
    W --> AS[Agent service: supervisor and specialists]
    AS --> META
    AS --> Q
    W --> META
    AS --> LLM[(Amazon Bedrock: Claude Opus)]
    W --> SB[Sandbox]
    AS --> SRC[(Source Postgres)]
    AS --> TRK
    AS --> S3
    AS --> SM
    W --> SRC
    W --> TRK[MLflow]
    W --> S3[(S3: datasets, models, reports)]
    W --> SM[Secrets Manager]
    TRK --> S3
    CLIENT[Client app] --> PRED[Prediction API]
    PRED --> MS[Model server]
    PRED --> META
    SCH[EventBridge Scheduler] --> Q
    W --> CW[CloudWatch metrics and alarms]
    PRED --> CW
    CW --> SNS[SNS] --> Q
```

Locally, S3, SQS, Secrets Manager, EventBridge Scheduler, CloudWatch and SNS all run inside **AWS Emulator**. Bedrock is always the real AWS service.

## 6. Major components

| Component | Responsibility |
|---|---|
| **Web UI** | Request box, plan graph, approvals inbox, connectors, agent activity, experiments, monitoring. |
| **Backend API** | HTTP and streaming endpoints for requests, runs, connectors, approvals. Validates input at the boundary. Puts run jobs on the queue. |
| **Worker (run executor)** | Takes jobs from the queue, walks the plan, runs platform-code stages, enforces gates, and hands agent work to the agent service. Does the heavy work that agents ask for, in the sandbox. Holds the permissions to deploy. |
| **Agent service** | Runs the supervisor and specialists. A separate web service from day one, because it moves to **Amazon Bedrock AgentCore Runtime** in v3. Cannot start containers, and has no permission to deploy or promote. |
| **Prediction API** | Public entry point for predictions. Calls the model server and **logs every input, prediction and model version**. Drift detection reads this log. |
| **Guardrails** | Permission tiers, approval gates, cost and retry limits, audit log. Sits between agents and tools. |
| **LLM provider layer** | One interface with a fake implementation (the default for now) and a Bedrock one, chosen by one setting. |
| **Integration layer** | Category interfaces, connector registry, credential handling, permission probes. |
| **AWS client factory** | The only place AWS clients are created. Sends platform services to the emulator or to AWS, and Bedrock always to AWS. |
| **Execution sandbox** | Isolated place where agent-written code runs, without network or credentials. An interface: a local container now, AgentCore Code Interpreter in v3. |
| **Metadata DB** | Projects, requests, plans, runs, events, approvals, connector configs, prediction log. |
| **Artifact store (S3)** | Dataset snapshots, models, reports. |

## 7. Agent architecture

Pattern: **one supervisor and three specialists**. Each specialist gets its own context window and returns only a structured summary, so the supervisor's context stays small. Each agent's instructions live in a markdown skill file, so behaviour can be improved without code changes.

```mermaid
flowchart TD
    SUP[Supervisor: clarify, plan, coordinate] --> DISC[Discovery agent]
    SUP --> TRAIN[Training agent]
    SUP --> EVAL[Evaluation agent]
    SUP --> CODE[Platform code: split, register, deploy, monitor]
    DISC --> GATE{Data sufficient?}
    GATE -- no --> STOP[Stop and explain]
    GATE -- yes --> PLAN[Plan approval]
```

| Agent | Covers |
|---|---|
| **Supervisor** | Clarifying questions, plan, coordination, retrain proposals |
| **Discovery** | Schema, label, quality and leakage checks |
| **Training** | Feature engineering, algorithm choice, training |
| **Evaluation** | Comparison with baseline and champion, recommendation |

Rules:
- Agents act only through tools. Tools are the only path to external systems.
- Agents run in their own service and keep no state between tasks. Everything they need is in Postgres or S3.
- The supervisor builds the plan from the **stage catalog**. It chooses optional stages, their settings and order. Code checks that every mandatory stage and approval is present.
- Deployment and monitoring are code, not agents. They need to be predictable.
- Handoffs use typed summaries (see LLD), for example "column `cancel_date` is a future leak, exclude from training". Each one is validated and retried once if invalid.
- Data sufficiency is decided **after** discovery, from measured facts: row count, label presence, class balance.
- Add another agent only when evals show that an existing one is failing because its job is too broad.

## 8. Human-in-the-loop and guardrails

| Action | Default policy |
|---|---|
| Read schema and column names | Allowed after connect |
| Read sample rows | Needs approval once per connector. The approval states that rows are sent to the LLM on Bedrock |
| Define target, metric and error cost | User decides |
| Approve pipeline plan | Required before execution |
| Run agent-written code in the sandbox | Covered by plan approval |
| Spend money or start paid compute | Required, with cost estimate |
| Register a model | Automatic |
| Deploy or promote a model | Required |
| Start a retrain | Required |
| Exceed retry or cost limits | Run halts and asks |

All decisions and tool calls are written to an append-only audit log.

**Choosing the model:** the Evaluation agent recommends, using the approved metric and the cost of errors the user described. Code enforces the minimum: a model that does not beat the baseline cannot be proposed for deployment.

## 9. Integration strategy

- One **interface per category**: `DataSource`, `Validator`, `DataVersioning`, `Trainer`, `ExperimentTracker`, `ModelRegistry`, `Deployer`, `Monitor`.
- A **connector registry** lists installed implementations and their declared capabilities and required permissions.
- **v1 implementations**: Postgres, Great Expectations (local), DVC (local), scikit-learn, MLflow (tracking and registry), MLflow serving, Evidently, CloudWatch. **Open decision:** Great Expectations, DVC, MLflow serving and Evidently are not used yet. Our own programs do their work for now (LLD section 6).
- Prometheus, Weights & Biases, Kafka and Seldon Core are out of scope for v1. They can be added later behind the same interfaces.
- **Custom integrations** are written against an interface and a contract test suite. v1 ships the interface and tests. Agent-drafted connectors come in v2, with human review.
- Connect is verified by a **permission probe**, not by sign-in alone: list tables, read columns, sample rows, each reported as allowed or denied.

## 10. Data and state

| State | Where | Survives an emulator restart? |
|---|---|---|
| Platform state, agent checkpoints, prediction log | Postgres | Yes |
| MLflow run and registry data | Postgres (own database) | Yes |
| Dataset snapshots, models, reports | S3 | Locally, only through the mirror described below |
| Connector credentials | Secrets Manager | No. Re-seeded from `.env`, or the user reconnects |
| Queued jobs, schedules, alarms | SQS, Scheduler, CloudWatch | No. Rebuilt from Postgres at start-up |

**Rule: AWS Emulator never holds the only copy of anything.** It keeps all data in memory and loses it when it stops. So:
- **Postgres is the source of truth** for runs. SQS only carries a "work on run X" message.
- A stage is marked finished only after its S3 files are copied to a **local mirror folder**. Start-up restores S3 from that folder.
- A **bootstrap script** recreates buckets, queues, secrets, schedules and alarms on each start.

With real AWS, the mirror is switched off because S3 is durable.

## 11. Environments and AWS Emulator

| Concern | Automated tests | Local development and demo | Hosted (v3) |
|---|---|---|---|
| **LLM** | Fake LLM with scripted replies | Fake LLM for now, then **real Bedrock** | Real Bedrock |
| S3, SQS, Secrets Manager | AWS Emulator | AWS Emulator | AWS |
| EventBridge Scheduler, SNS, CloudWatch | AWS Emulator | AWS Emulator | AWS |
| Platform and source Postgres | Postgres container | Postgres container | Amazon RDS for PostgreSQL |
| Agent service | Local container | Local container | AgentCore Runtime |
| Sandbox | Container | Container | AgentCore Code Interpreter |
| API, worker, prediction API | Local process | Local process | ECS Fargate |
| MLflow | Container | Container | SageMaker managed MLflow |
| Model server | Container | Container | ECS or SageMaker endpoint |

### What AWS Emulator is used for

| Service | Use in the platform |
|---|---|
| **S3** | All datasets, models and reports |
| **Secrets Manager** | Connector credentials |
| **SQS** | Run jobs and the agents' commands, with a dead-letter queue for repeated failures |
| **EventBridge Scheduler** | Regular drift checks |
| **CloudWatch** | Prediction latency, error count and drift metrics, with alarms |
| **SNS** | Carries CloudWatch alarms to the queue |
| **Bedrock Runtime** | Connection tests only: request format, signing, error handling |
| **ECR and ECS** | v3 only: rehearse deployment API calls |

### What it is not used for
- **Running Claude.** Its Bedrock returns the placeholder text "No language model runs in this emulator". Agents need real Bedrock, which needs an AWS account and is billed per token.
- **Postgres (RDS).** Users report that `information_schema.tables` is missing, and schema discovery depends on it.
- **SageMaker.** Its endpoints do not run our model containers.
- **AgentCore Runtime.** It does not run agents packaged as container images, which is how we ship ours. Locally the same container runs in Compose.
- **Security testing.** AWS advises against it. IAM policies are tested on real AWS before v3.

### Local topology

Docker Compose or Podman Compose runs the infrastructure: AWS Emulator, Postgres, MLflow. The agent service runs there too, in its own container. The API, worker, prediction API and UI run directly on the developer's machine. Only the worker and the prediction API start containers: sandboxes and model servers. The agent service asks the worker, so its container has no control over the container engine.

### Moving the agents to AgentCore Runtime (v3)

The agent service follows AgentCore's HTTP contract from v1, so the move is a deployment change, not a rewrite.

| AgentCore Runtime rule | How v1 already fits |
|---|---|
| Container serving `POST /invocations` and `GET /ping` on port 8080 | The agent service exposes exactly these |
| Synchronous requests end after 15 minutes | Each task is accepted at once and runs in the background |
| Idle sessions stop after 15 minutes by default; `HealthyBusy` keeps one alive | `/ping` reports `HealthyBusy` while a task runs |
| Sessions last up to 8 hours | Tasks have a much shorter time limit |
| Memory and disk are lost when a session's compute stops | State is checkpointed in Postgres |
| ARM64 by default | The image is built for ARM64 and x86-64 |

Each agent task gets its own AgentCore session, and so its own isolated compute.

### Other AgentCore services (v3)

Added one at a time, in this order, each only after the previous one works:

| Order | Service | Use in the platform | What stays ours |
|---|---|---|---|
| 1 | **Runtime** | Hosts the agent service | The plan, worker and approvals |
| 2 | **Observability** | Agent traces, latency, token use and errors in CloudWatch | The audit log and per-run cost limits |
| 3 | **Identity** | Checks who is calling the agents (Cognito tokens). Holds API keys and OAuth tokens for outside services | Database passwords, in Secrets Manager |
| 4 | **Gateway** | One secure MCP endpoint for connector tools | `run_code` and `ask_user`, which stay inside the platform |
| 5 | **Policy** | Second check on every tool call that goes through Gateway | Our policy engine and human approvals |
| 6 | **Evaluations** | Scores agent quality on real runs | Our pass or fail eval suite |
| 7 | **Memory** | Remembers user preferences and lessons from past runs | Run state and checkpoints, in Postgres |

- Code Interpreter arrives with Runtime, because the sandbox needs it.
- **Memory is never the source of truth.** It must not store raw data rows, passwords or approvals. Agents treat what they recall as a hint and check it against the current data.
- Browser, Payments, Registry, Harness and Optimization are not planned. Nothing in the platform needs them yet.

**What v1 does to prepare:** all tool calls go through one client, tool definitions follow MCP's format, traces use OpenTelemetry, and every run records which user started it. Nothing else is built early.

## 12. Technology stack

| Concern | Choice |
|---|---|
| Backend | Python 3.11, FastAPI |
| Agent orchestration | LangGraph |
| Agent hosting | Local service in v1, Amazon Bedrock AgentCore Runtime in v3 |
| LLM | Claude Opus 5.6 on Amazon Bedrock (`global.anthropic.claude-opus-5-6`), behind a provider interface. A fake LLM is used until Bedrock is switched on |
| Local AWS | AWS Emulator, pinned to a tested version |
| Metadata and checkpoints | Postgres |
| Artifacts | S3 (AWS Emulator locally) |
| Queue and scheduling | SQS, EventBridge Scheduler |
| Validation | Great Expectations |
| Data versioning | DVC, with S3 as the remote |
| Training | scikit-learn |
| Tracking and registry | MLflow |
| Serving | MLflow serving behind the prediction API. For now our own small model server, because it must run the feature code without internet access |
| Monitoring | Evidently (drift), CloudWatch (service metrics) |
| UI | React and TypeScript, Tailwind CSS and Radix, with our own components in the way of shadcn/ui |
| Sandbox | Container (Podman or Docker) in v1, AgentCore Code Interpreter in v3 |

**Bedrock notes**
- The `global.` model ID may process requests in any AWS region. Use `us.anthropic.claude-opus-5-6` from a US or Canada region if data must stay in those countries.
- Opus 5.6 requires the account's data retention mode to be `aws_review`: prompts and outputs are kept for up to 30 days. This is acceptable for dummy data. Review it before using customer data.

## 13. Cross-cutting concerns

- **Security:** credentials live in Secrets Manager, never in prompts, logs, or the repo. Agent-written code runs without network or credentials. Connector grants are least-privilege and read-only.
- **Untrusted data:** text from the user's database can contain instructions aimed at the LLM. It is marked as data in prompts, and permissions are enforced in code, so a manipulated agent still cannot skip an approval.
- **Reproducibility:** seeded dummy data, a reset script, dataset snapshots hashed per run.
- **Idempotency:** each stage is keyed by run ID and stage ID. SQS can deliver a message twice, so re-running must not duplicate side effects.
- **Observability:** OpenTelemetry trace per run, event per agent step, token and cost per agent.
- **Evaluation of agents:** an eval suite of scenarios (bad label, future leak, missing column, too little data).

## 14. Risks

| Risk | Mitigation |
|---|---|
| Agent-written code is wrong or unsafe | Container sandbox, dry run on a sample, plan approval. |
| Target leakage goes unnoticed | Discovery check, split before features, leak-detection eval. |
| LLM cost runaway | Per-run budgets, fake LLM in tests, approval for paid actions. |
| Emulator loses data | Postgres as source of truth, S3 mirror, bootstrap script. |
| Emulator behaves differently from AWS | Pin the version, run the integration tests on real AWS before v3. |
| Bedrock calls reach the emulator by mistake | Separate client, plus a start-up check that fails if Bedrock points at the emulator. |
| Over-scoped v1 | One source, one project, four agents. |
| Connector sprawl | Interface plus contract tests, few v1 implementations. |

## 15. Version ladder

- **v0:** dry run, UI mockup on dummy data, spec.
- **v1:** end-to-end churn demo on one Postgres source. All 12 stages, including scheduled drift checks and approved retraining. Approvals and dashboards.
- **v2:** multiple projects, second source (Kafka), second tracker (Weights & Biases), agent-drafted connectors, parallel stages.
- **v3:** AWS native. Agents on AgentCore Runtime, followed by its Observability, Identity, Gateway, Policy, Evaluations and Memory services (section 11). Other AWS services in the same version: ECS Fargate, RDS, SageMaker managed MLflow, Cognito login, infrastructure as code. Customer-network option.

## 16. Dry run before coding

Before building the platform, have a coding agent act as the platform on the dummy churn data, using real tools. Record what breaks, then correct these documents.

It must answer these **[SPIKE]** questions:
1. AWS Emulator runs under Podman on Windows: **confirmed 2026-12-30** (`infra/aws-emulator/`). MLflow stores models in its S3 and its registry in Postgres, and both recover after an emulator restart: **confirmed 2026-12-30** (`infra/test_stack.py`).
2. A schedule delivers to SQS, and a CloudWatch alarm reaches SQS through SNS: **confirmed 2026-12-30**.
3. Do typed handoffs work reliably from LangGraph with Opus 5.6, which rejects forced tool calls?
4. Does the emulator stay within its memory limit with the demo's datasets and models?
5. What does one full run cost on Bedrock?

## 17. Decisions

| Decision | Outcome |
|---|---|
| LLM provider | Fake LLM now, Amazon Bedrock with Claude Opus later |
| UI | React |
| Local AWS services | AWS Emulator, used for everything it can do reliably |
| Agent hosting | Amazon Bedrock AgentCore Runtime in v3 |
| Other AgentCore services | Gateway, Memory, Identity and others added step by step after Runtime |
| Direction | AWS native in v3 |
| Component library | shadcn/ui (proposed) |
| Sandbox | Container (proposed) |
| Agent-drafted connectors | v2 (proposed) |
| Metrics backend | CloudWatch instead of Prometheus (proposed) |
| Hosted database | Amazon RDS for PostgreSQL in v3 (proposed) |
