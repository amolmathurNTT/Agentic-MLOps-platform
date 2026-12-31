# High-Level Design (HLD): Agentic MLOps Platform

Status: Draft v0.1. Items marked **[OPEN]** need your decision before implementation.

## 1. Purpose

A platform where a user describes an ML goal in plain language (for example, "build a churn model from my Postgres") and a team of agents carries out the full MLOps lifecycle: ingest, validate, engineer features, train, evaluate, register, deploy, monitor, and retrain. Humans approve the risky steps.

## 2. Goals and non-goals

### Goals (v1)
- Natural-language request in, working registered and served model out.
- The pipeline is **composed by agents from the data**, not hard-coded.
- Connectors are **interfaces by category**; concrete tools plug in behind them.
- Every run is visible in a UI: plan, agent activity, experiments, monitoring, approvals.
- Runs are resumable, auditable, and repeatable with dummy data.

### Non-goals (v1)
- Sign-up, authentication, multi-tenancy.
- Production hosting, enterprise or private-network deployment (v3).
- Multiple simultaneous data sources in one run (design for it, do not build it).
- Real customer data. v1 uses dummy data only.

## 3. Users and primary flow

- **User:** a data or product person with data in a database. Owns the business meaning of the target (what "churn" means) and the acceptable error cost.
- **Platform operator:** installs the platform and adds connectors (v1: the same person).

Primary flow:
1. User connects a data source in the Connectors page.
2. User creates a request in plain language.
3. Clarifier agent asks questions until it has enough evidence, or pushes back (insufficient data).
4. Planner proposes a pipeline. UI shows it as a graph.
5. User approves the plan.
6. Specialist agents execute the stages. Costly or state-changing actions pause for approval.
7. Model is registered, served, and monitored. The UI shows dashboards.
8. Drift or quality loss triggers a proposed retrain, which needs approval to promote.

## 4. The 12 lifecycle stages and who owns them

| # | Stage | Owning agent | Integration category |
|---|---|---|---|
| 1 | Data ingestion | Data Discovery | `DataSource` |
| 2 | Data validation | Data Discovery (quality sub-agent) | `Validator` |
| 3 | Processing and feature engineering | Feature Engineering | (built-in sandbox) |
| 4 | Data versioning and splits | Feature Engineering | `DataVersioning` |
| 5 | Experimentation | Model Selection and Training | `Trainer`, `ExperimentTracker` |
| 6 | Evaluation | Evaluation | `ExperimentTracker` |
| 7 | Model registry | Evaluation / Deployment | `ModelRegistry` |
| 8 | Deployment | Deployment | `Deployer` |
| 9 | Serving and inference | Deployment | `Deployer` |
| 10 | Monitoring | Monitoring | `Monitor` |
| 11 | Drift detection | Monitoring | `Monitor` |
| 12 | Continuous training | Supervisor (loops back to 5) | all of the above |

## 5. System context

```mermaid
flowchart LR
    U[User] --> UI[Web UI]
    UI --> API[Backend API]
    API --> AG[Agent Runtime]
    AG --> LLM[(LLM Provider)]
    AG --> INT[Integration Layer]
    INT --> DS[(Data Source: Postgres / Neon / Tiger)]
    INT --> TRK[(MLflow)]
    INT --> DVC[(DVC)]
    INT --> SRV[(Model Server)]
    INT --> MON[(Prometheus / Evidently)]
    API --> META[(Metadata DB: Postgres)]
    AG --> META
    INT --> ART[(Artifact Store: MinIO / S3)]
```

## 6. Major components

| Component | Responsibility |
|---|---|
| **Web UI** | Request box, plan graph, approvals inbox, connectors, agent activity, experiments, monitoring, per-project views. |
| **Backend API** | HTTP and streaming endpoints for requests, runs, connectors, approvals. Owns auth stubs and validation at the boundary. |
| **Agent Runtime** | Runs the supervisor and sub-agents. Checkpoints state. Streams events. |
| **Guardrails** | Permission tiers, approval gates, cost and retry limits, audit log. Sits between agents and tools. |
| **Integration Layer** | Category interfaces, connector registry, credential handling, permission probes. |
| **Execution Sandbox** | Isolated place where agent-generated code (feature engineering, training) runs. |
| **Metadata DB** | Projects, requests, plans, runs, events, approvals, connector configs. |
| **Artifact Store** | Datasets snapshots, models, reports. |
| **Observability** | Agent traces, token and cost events, model monitoring metrics. |

## 7. Agent architecture

Pattern: **orchestrator with isolated specialist contexts**. Each specialist gets its own context window and returns only a structured summary to the supervisor, so the supervisor's context stays small.

```mermaid
flowchart TD
    SUP[Supervisor] --> CLAR[Clarifier]
    SUP --> DD[Data Discovery]
    DD --> SC[Schema check]
    DD --> LC[Label check]
    DD --> QC[Quality check]
    SUP --> PP[Pipeline Planner]
    SUP --> FE[Feature Engineering]
    SUP --> MS[Model Selection]
    SUP --> TR[Training]
    SUP --> EV[Evaluation]
    SUP --> DP[Deployment]
    SUP --> MO[Monitoring]
```

Rules:
- Agents act only through tools. Tools are the only path to external systems.
- The Planner composes the stage graph from what Data Discovery found. No fixed template.
- Handoffs use typed summaries (see LLD), for example "column `cancel_date` is a future leak, exclude from training".
- The Clarifier decides whether evidence is sufficient. If not, the run stops and the user is told why.

## 8. Human-in-the-loop and guardrails

| Action | Default policy |
|---|---|
| Read schema and column names | Allowed after connect |
| Read sample rows | Needs approval |
| Define target and business meaning | User decides |
| Approve pipeline plan | Required before execution |
| Spend money or start paid compute | Required, with cost estimate |
| Register a model | Automatic |
| Deploy or promote a model | Required |
| Retrain triggered by drift | Proposed, user approves promotion |
| Exceed retry or cost limits | Run halts and asks |

All decisions and tool calls are written to an append-only audit log.

## 9. Integration strategy

- One **interface per category**: `DataSource`, `Validator`, `DataVersioning`, `Trainer`, `ExperimentTracker`, `ModelRegistry`, `Deployer`, `Monitor`.
- A **connector registry** lists installed implementations and their declared capabilities and required permissions.
- **v1 implementations**: Postgres (Neon or Tiger Data), Great Expectations (local), DVC (local), scikit-learn, MLflow (tracking and registry), MLflow serving, Prometheus and Evidently.
- Seldon Core is excluded (project no longer maintained).
- **Custom integrations** are written against an interface and a contract test suite. An agent may draft one; a human reviews it. **[OPEN]** whether v1 includes the agent-drafts-connector flow or only the interface.
- Connect is verified by a **permission probe**, not by sign-in alone: list tables, read columns, sample rows, each reported as allowed or denied.

## 10. Data and state

- **Metadata DB (Postgres):** platform state.
- **Artifact store (MinIO locally, S3 later):** dataset snapshots, models, reports.
- **Checkpoint store:** LangGraph checkpoints in Postgres, so a run resumes after a failure or closed chat.
- **MLflow backend:** its own Postgres schema and the same artifact store.

## 11. Deployment topology

- **v1:** everything local via Docker Compose: API, UI, Postgres, MinIO, MLflow, Prometheus, model server.
- **v3 (not now):** hosted version, and deployment into a customer's own network (data stays inside).

## 12. Technology stack

| Concern | Choice | Status |
|---|---|---|
| Backend | Python 3.11, FastAPI | proposed |
| Agent orchestration | LangGraph | proposed |
| LLM provider | **[OPEN]** | |
| Metadata and checkpoints | Postgres | proposed |
| Artifacts | MinIO (local), S3 later | proposed |
| Validation | Great Expectations | from video |
| Data versioning | DVC (local) | from video |
| Training | scikit-learn | from video |
| Tracking and registry | MLflow | from video |
| Serving | MLflow serving | from video |
| Monitoring | Prometheus, Evidently | from video |
| UI | React and TypeScript, Effect UI Pro components | **[OPEN]** confirm library and access |
| Dagster | Not used in v1 | proposed |

## 13. Cross-cutting concerns

- **Security:** credentials in env or a secret store, never in prompts, logs, or the repo. Agent-generated code runs in a sandbox with no credentials. Least-privilege connector grants.
- **Reproducibility:** seeded dummy data, a reset script, dataset snapshots hashed per run.
- **Idempotency:** each stage keyed by run ID and stage ID. Re-running does not duplicate side effects.
- **Observability:** trace per run, event per agent step, token and cost per agent.
- **Evaluation of agents:** an eval suite of scenarios (bad label, future leak, missing column, too little data).

## 14. Risks

| Risk | Mitigation |
|---|---|
| Agent-written code is wrong or unsafe | Sandbox, dry-run on a sample, approval gate. |
| Target leakage goes unnoticed | Label-check agent plus a leak-detection eval. |
| Cost runaway | Per-run budgets, approval for paid actions. |
| Over-scoped v1 | Strict ladder; one source, one project flow first. |
| Connector sprawl | Interface plus contract tests, few v1 implementations. |

## 15. Version ladder

- **v0:** questions, research, UI mockup on dummy data, spec.
- **v1:** end-to-end churn demo on one Postgres source, all 12 stages, approvals, dashboards.
- **v2:** drift and retrain loop, second source (Kafka), second tracker (W&B), multiple projects, custom-integration flow.
- **v3:** hosted and enterprise deployment, auth.

## 16. Open decisions

1. LLM provider.
2. UI component library and access.
3. Agent-drafted connectors in v1 or later.
4. Where agent-generated code runs (local subprocess vs container).
5. Which hosted Postgres to demo with (Neon vs Tiger Data).
