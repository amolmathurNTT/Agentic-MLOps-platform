# Agentic MLOps Platform

Describe a machine learning goal in plain language, such as "predict which customers will churn". A small team of AI agents checks the data, plans the work, and trains and evaluates a model. The platform then deploys and monitors it. People approve the important steps.

> **Status:** a working prototype that runs locally on example data. The agents use a fake language model with scripted replies for the churn example. The adapter for Claude Opus on Amazon Bedrock is written, but has not been run with real Claude yet. There are no user accounts or login, so do not expose the platform to a network.

## What happens in a run

1. **Ask:** you describe the goal, and the Supervisor asks about anything unclear.
2. **Check the data:** the Discovery agent looks for problems, such as a column that gives the answer away. If the data is not good enough, the run stops and explains why.
3. **Plan:** the Supervisor proposes a plan. Nothing is trained until you approve it.
4. **Train:** the Training agent prepares features and tries algorithms in an isolated container.
5. **Evaluate:** the model is measured on data it has never seen, next to a simple baseline and the model already in use. A model that is not clearly better is not proposed.
6. **Deploy:** after your approval, the model answers predictions over HTTP. You can go back to the version before.
7. **Monitor:** the platform compares new predictions with the training data. If they differ too much, it proposes to train again and asks you first.

## The agents

| Agent | Job |
|---|---|
| **Supervisor** | Clarifies the goal, writes the plan, proposes retraining |
| **Discovery** | Finds the right data and checks its quality |
| **Training** | Prepares features, chooses and trains algorithms |
| **Evaluation** | Compares the results and recommends a model |

Splitting data, deploying and monitoring are ordinary code, not agents, because they must be predictable.

**Safeguards**
- Agents act only through tools, and a policy decides on every call: allow, ask a person, or deny.
- Agents can never deploy a model or approve anything themselves.
- Each run has limits for cost and number of tool calls.
- Every decision is written to an audit log that cannot be changed.

## How it fits together

```mermaid
flowchart LR
    User --> UI[React UI] --> API[Backend API]
    API --> DB[(Postgres)]
    API --> Q[[SQS]] --> Worker
    Worker --> Agents[Agent service]
    Agents --> LLM[Language model:<br/>fake, later Claude on Bedrock]
    Worker --> Sandbox[Sandbox containers]
    Worker --> MLflow
    Worker --> S3[(S3)]
    Client[Client app] --> Pred[Prediction API] --> Model[Model server]
```

| Part | Technology |
|---|---|
| Backend | Python, FastAPI, SQLAlchemy, LangGraph |
| UI | React, TypeScript, Vite, Tailwind CSS |
| Data and models | Postgres, MLflow, scikit-learn |
| AWS services | S3, SQS, Secrets Manager, EventBridge Scheduler, CloudWatch and SNS, all in AWS Emulator on your machine |
| Containers | Podman and Docker Compose |

## Get started

You need Windows with PowerShell, Podman with a machine named `agentic-mlops`, Docker Compose, `uv`, Node.js, and Chrome or Edge.

Follow [Testing locally](docs/03-LOCAL-TESTING.md). It covers the setup, a first run in the browser, the tests and common problems. With the fake model, nothing costs money.

A quick check that needs no containers:

```powershell
uv sync --extra bedrock
.venv/Scripts/python -m pytest
```

## Folders

| Folder | Contents |
|---|---|
| `backend/agents/` | One folder per agent, with its code and its prompts |
| `backend/` | API, worker, agent service, prediction API, guardrails, connectors and sandbox |
| `frontend/` | The React UI |
| `configs/` | Policy, budgets, limits and language model settings |
| `demo/` | Example customers and commands to load, run and reset the demo |
| `evals/` | Difficult situations that test how the agents behave |
| `infra/` | Containers for local use |
| `tests/` | Unit and integration tests |

## Documentation

| Document | Read it for |
|---|---|
| [High-level design](docs/01-HLD.md) | Goals, architecture and main decisions |
| [Low-level design](docs/02-LLD.md) | How each part works in detail |
| [Testing locally](docs/03-LOCAL-TESTING.md) | Setting up, trying it out and running tests |
| [Continue on another laptop](docs/04-CONTINUE-ON-ANOTHER-LAPTOP.md) | Moving the work to a new computer with Claude Code |
| [Local infrastructure](infra/README.md) | Containers, addresses, and connecting real Claude |

## What comes next

1. Run the agents with real Claude on Amazon Bedrock and measure how well they work.
2. Move from the emulator to real AWS services.
3. Run the agents on Amazon Bedrock AgentCore Runtime, then add Gateway, Memory and Identity.

Inspired by [this video](https://www.youtube.com/watch?v=01zrKLXiaFc) by Ayush Singh.
