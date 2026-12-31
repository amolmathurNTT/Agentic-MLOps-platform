# Local infrastructure

To try the platform or run its tests, start with [docs/03-LOCAL-TESTING.md](../docs/03-LOCAL-TESTING.md).

AWS Emulator, Postgres and MLflow, run with Compose on Podman.
Tested on 2026-12-30: Windows 11, Podman 6.1.4 (rootless, WSL), Docker Compose 5.7.1.
Run everything from the project root in PowerShell.

```powershell
podman machine start --update-connection=false agentic-mlops
$env:DOCKER_HOST = "npipe:////./pipe/docker_engine"   # Podman's Docker-compatible address
Copy-Item .env.example .env                           # first time only, then set the passwords

# Start (first time: add --build)
docker-compose --env-file .env -f infra/compose.yml up -d --wait

# Prepare the platform: tables, buckets, queues, restored files. Run after every emulator start and after updating the code
uv sync --extra bedrock
.venv/Scripts/python -m backend.aws.bootstrap
.venv/Scripts/python -m demo.seed                     # loads the demo customers
.venv/Scripts/python -m demo.connect                  # connects the demo database and shows its permissions

# Run the platform, each in its own terminal. The agent service already runs, as a container: http://127.0.0.1:8080/ping
.venv/Scripts/python -m backend.worker
.venv/Scripts/python -m backend.prediction_api
.venv/Scripts/python -m backend.api                   # the UI: http://127.0.0.1:8000

# After changing a prompt: raise its version, then note it
.venv/Scripts/python -m backend.agents.prompts
# After changes to the agents' code or prompts: a new image. Changes in configs/ only need a restart
docker-compose --env-file .env -f infra/compose.yml up -d --build --no-deps agent-service
docker-compose --env-file .env -f infra/compose.yml restart agent-service
# Or, while working on it, outside the container
docker-compose --env-file .env -f infra/compose.yml stop agent-service
.venv/Scripts/python -m backend.agent_service

# Build the UI. First time, and after changes to it
Set-Location frontend; npm install; npm run build; Set-Location ..

# The same without the UI
.venv/Scripts/python -m demo.run "Predict which customers will churn"   # starts a run and shows its progress
.venv/Scripts/python -m demo.drift      # afterwards: other customers arrive, and the model is checked
.venv/Scripts/python -m backend.runtime.rollback default.customers.churned   # back to the version before

# Stop. Postgres data is kept, emulator data is lost except for mirrored files
docker-compose --env-file .env -f infra/compose.yml stop

# Test
.venv/Scripts/python -m pytest                          # unit tests, needs no containers
.venv/Scripts/python -m pytest tests/integration        # uses its own database, buckets and queues
#   After two or three complete runs the emulator is full ("at most 20000 metric time series"). The next line restarts it
.venv/Scripts/python -m pytest tests/integration/test_restart.py -m restart   # restarts the emulator
.venv/Scripts/python -m pytest tests/integration/test_ui.py   # the UI in a real browser. Needs Chrome or Edge, and the built UI
Set-Location frontend; npm test; Set-Location ..               # parts of the UI
python infra/aws-emulator/smoke_test.py
uv run --no-project --with mlflow-skinny==3.19.0 --with scikit-learn --with skops --with pandas `
  --with boto3 --with "psycopg[binary]" python infra/test_stack.py            # add --recovery to test a restart
```

| Service | Address |
|---|---|
| Platform UI and API | http://127.0.0.1:8000 |
| Prediction API | http://127.0.0.1:8090 |
| AWS Emulator | https://127.0.0.1:9297 |
| MLflow | http://127.0.0.1:5000 |
| Postgres | 127.0.0.1:5432, databases `platform`, `mlflow`, `source` |

- While working on the UI: `npm run dev` in `frontend` shows changes at once at http://localhost:5173. After changes to the API: `npm run types`.
- The sandbox and the model servers use the MLflow image. Model servers are containers named `model-<id>` and keep running after the platform stops.
- Restart the emulator only with `docker-compose ... restart aws-emulator`. Compose then restarts MLflow too, which it needs because the credentials and certificate change.
- `test_stack.py` leaves `churn-test-*` experiments and models in MLflow. To erase all local data, including Postgres: `docker-compose --env-file .env -f infra/compose.yml down -v`.
- `aws-emulator/README.md` covers running the emulator on its own. Do not run both at once.

## Real Claude on Amazon Bedrock

Costs money for every run. The other AWS services stay in the emulator.

1. Sign in to AWS, so that the profile in `configs/llm.yaml` works. The login needs `bedrock:InvokeModel`.
2. Once per account and region, someone who may change the account must allow Bedrock to keep prompts and answers for up to 30 days. Claude Opus 5.6 does not work without it:

```powershell
aws bedrock get-account-data-retention --region us-east-1
aws bedrock put-account-data-retention --mode aws_review --region us-east-1
```

3. Check the connection. It asks before it spends a few cents:

```powershell
.venv/Scripts/python -m backend.llm.check
```

4. In `configs/llm.yaml`, change `provider: fake` to `provider: bedrock` and restart the agent service.

5. Measure how well the agents work. It asks first, and stops starting scenarios at 5 dollars:

```powershell
.venv/Scripts/python -m evals --real
```

Without `--real` the same scenarios run with scripted agents, for free.
