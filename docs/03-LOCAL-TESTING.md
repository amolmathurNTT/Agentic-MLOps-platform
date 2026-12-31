# Testing locally

How to try the platform on your own machine, and how to run its automated tests. Nothing here costs money: the agents use a fake model with scripted replies.

Use PowerShell, and run everything from the project folder.

| You want to | Go to | Time |
|---|---|---|
| Check quickly that nothing is broken | [Step 1](#1-quick-check) | 1 minute |
| Try the platform yourself in the browser | [Steps 2 to 4](#2-start-the-platform) | 10 minutes |
| Run the automated tests | [Step 5](#5-automated-tests) | 1 to 25 minutes |
| Fix a problem | [Troubleshooting](#7-troubleshooting) | |

## What you need

Windows with PowerShell, Podman with a machine named `agentic-mlops`, Docker Compose, `uv`, Node.js, and Chrome or Edge. Keep about 5 GB of disk space and 2 GB of memory free.

**First time only:**

```powershell
Copy-Item .env.example .env          # then set both passwords in .env
uv sync --extra bedrock
Set-Location frontend; npm install; npm run build; Set-Location ..
```

## 1. Quick check

Needs no containers.

```powershell
.venv/Scripts/python -m pytest
```

The last line must say `passed`, with no `failed`.

## 2. Start the platform

**Containers:** the AWS Emulator, Postgres, MLflow and the agent service. The first time, add `--build` to the `up` command; that takes several minutes.

```powershell
podman machine start --update-connection=false agentic-mlops     # an error that it is already running is fine
$env:DOCKER_HOST = "npipe:////./pipe/docker_engine"              # in every new terminal that uses docker-compose
docker-compose --env-file .env -f infra/compose.yml up -d --wait
```

**Data:** tables, queues and the demo customers.

```powershell
.venv/Scripts/python -m backend.aws.bootstrap      # after every start of the containers
.venv/Scripts/python -m demo.seed                  # first time only: loads 5000 example customers
.venv/Scripts/python -m demo.connect               # first time only: connects them as the data source
```

**Programs:** three more terminals, one command in each. Leave them open.

```powershell
.venv/Scripts/python -m backend.worker
```
```powershell
.venv/Scripts/python -m backend.prediction_api
```
```powershell
.venv/Scripts/python -m backend.api
```

**Check:** open http://127.0.0.1:8000 and go to **Settings**. Every service must be shown as running.

## 3. Try it in the browser

The fake model only knows the churn example. It gives the same replies whatever you type, so use the example request.

1. **Runs:** click **Predict which customers will churn**, then **Start**.
2. **Answer two questions** from the Supervisor. Any text will do.
3. **Read the plan** and click **Approve plan**. Nothing is trained before that.
4. **Watch:** the tab **Agent activity** shows every step live. Training takes a few minutes.
5. **Decide about the model:** compare it with guessing, then click **Put into use**.
6. The run says **Finished**, and the model answers predictions.

**What to expect:** `cancel_date` is not used for training, because it is only known after a customer has left. The agents must notice this trap.

**Ending without a new model:** if a model is already in use and there are no new customers, the run ends with "No model was put into use". That is correct: a model that is not clearly better must not replace the current one. To see everything from the beginning, [start over](#start-over) first.

Also worth trying:

| Try | Expected |
|---|---|
| Reject the plan with a comment | You get another version. The fake model repeats its plan, so the content stays the same |
| Cancel a run during training | The run is cancelled, and the training container stops within about 15 seconds |
| Close the worker's terminal during a run, then start the worker again | The run continues where it was, after up to two minutes |

## 4. Use and watch the model

**Ask for a prediction.** The page **Models** shows the exact address and an example.

```powershell
$body = @{ rows = @(@{ entity_id = "1"; features = @{
    signup_date = "2026-11-01"; plan = "basic"; monthly_usage = 5; support_tickets = 9 } }) } | ConvertTo-Json -Depth 5
(Invoke-RestMethod http://127.0.0.1:8090/predict/default.customers.churned -Method Post -ContentType application/json -Body $body).predictions
```

**Let the data change.** This asks for 1000 predictions for customers who use the product less, adds them to the demo table, and starts a check:

```powershell
.venv/Scripts/python -m demo.drift
```

The page **Monitoring** shows what changed. If the change is large, the platform proposes to train again and asks you first. `demo.drift` asks in the terminal; you can answer there or on the page **Approvals**. `demo.seed` brings the original customers back.

**Go back to the version before**, once there are two:

```powershell
.venv/Scripts/python -m backend.runtime.rollback default.customers.churned
```

## 5. Automated tests

The containers from step 2 must be running. The three programs are not needed: tests start their own, with their own database, buckets and queues. Your data is not touched, except that the restart test restarts the emulator.

**Run only what fits your change:**

| You changed | Command, after `.venv/Scripts/python -m` | Time |
|---|---|---|
| Anything | `pytest` | under 1 min |
| A prompt | `backend.agents.prompts`, then `pytest` | under 1 min |
| An agent, its tools or checks | `pytest tests/integration/test_stages.py` | 7 min |
| The Supervisor or planning | `pytest tests/integration/test_supervisor.py tests/integration/test_plan.py` | 5 min |
| Permissions, budgets, approvals | `pytest tests/integration/test_guardrails.py` | 1 min |
| Worker, runs, recovery | `pytest tests/integration/test_runs.py tests/integration/test_commands.py` | 6 min |
| Sandbox programs | `pytest tests/integration/test_sandbox.py tests/integration/test_build.py` | 10 min |
| Connectors | `pytest tests/integration/test_connectors.py` | 1 min |
| API | `pytest tests/integration/test_api.py` | 3 min |
| Agent service container | `pytest tests/integration/test_agent_container.py` | 2 min |
| UI | `pytest tests/integration/test_ui.py`, and `npm test` in `frontend` | 3 min |

One single test: add `-k` and a part of its name, for example `-k killed_worker`.

**Agent scenarios:** 13 difficult situations, such as a missing outcome or a column that gives the answer away. Each is played with a good and, where it makes sense, a bad scripted agent. The bad one must be noticed.

```powershell
.venv/Scripts/python -m evals
```

**Everything:** `.venv/Scripts/python -m pytest tests/integration` runs one file after the other and takes about 40 minutes. In several terminals, give each one different files. Three at a time is the most for 16 GB of memory.

**Emulator restart:** saves your files, restarts the emulator, and checks that running work continues. Close the three programs first.

```powershell
.venv/Scripts/python -m pytest tests/integration/test_restart.py -m restart
```

**What these tests do not show:** how good the agents are with real Claude. They prove that the platform works and that mistakes are caught. For real Claude, which costs money, see [infra/README.md](../infra/README.md#real-claude-on-amazon-bedrock).

## 6. After a change

| You changed | Do this |
|---|---|
| Code of agents, tools or the agent service | Rebuild the container, see below |
| A prompt in `backend/agents/*/prompts/` | Raise `version` in its header, run `backend.agents.prompts`, rebuild the container |
| `configs/` | Restart the container, the worker and the API |
| Other code in `backend/` | Restart the program it belongs to. If the agent service uses it too, rebuild the container |
| Database tables | `.venv/Scripts/python -m backend.aws.bootstrap` |
| `frontend/` | `npm run build` in `frontend`. Or `npm run dev`, which shows changes at once on http://localhost:5173 |

```powershell
docker-compose --env-file .env -f infra/compose.yml up -d --build --no-deps agent-service    # rebuild
docker-compose --env-file .env -f infra/compose.yml restart agent-service                    # restart only
```

### Start over

**This erases all runs, approvals, trained models in use and the audit log.** Close the three programs first.

```powershell
.venv/Scripts/python -m demo.reset --yes
.venv/Scripts/python -m demo.connect
```

MLflow keeps its history, so the next model can get a version number higher than 1.

### Stop

Press Ctrl+C in the three terminals, then:

```powershell
docker-compose --env-file .env -f infra/compose.yml stop
```

Model servers (`model-<id>`) keep running. The database is kept. The emulator forgets its contents, and the next `bootstrap` restores the files and the demo login. The logins of other data sources must be entered again.

## 7. Troubleshooting

| What you see | What to do |
|---|---|
| A run does not move on | **Settings** shows which service is down. Usually the worker is not running |
| `docker-compose` cannot connect | Set `DOCKER_HOST` in this terminal and check that the Podman machine is running, see step 2 |
| `No emulator credentials`, or a queue does not exist | Start the containers, then run `backend.aws.bootstrap` |
| `at most 20000 metric time series` | The emulator is full after two or three complete test runs. Run the restart test from step 5 |
| Port 8080 is in use | The agent service already runs as a container. Do not start `backend.agent_service` as well |
| An agent behaves as before your change | The container still has the old code. Rebuild it |
| `the text has changed, but it is still version 1` | Raise `version` in the prompt's header, then run `backend.agents.prompts` |
| `The UI is not built` | `npm install` and `npm run build` in `frontend` |
| A test runs into a time limit | Often too little memory, or the computer went to sleep. Close other programs and run that test alone |
| Too little disk space | `podman --connection agentic-mlops image prune` removes unused layers. The next image build then takes longer |

**Logs:** the worker, the API and the prediction API write to their terminals. For the agent service:

```powershell
podman --connection agentic-mlops logs --tail 50 agentic-mlops-agent-service-1
```
