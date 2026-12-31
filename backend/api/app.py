"""The platform API. A thin layer over the runtime: it checks input, calls one function and shapes the answer.

There is no login in v1, so it only listens on this machine, and refuses requests that other websites send through the browser.
"""
import getpass
import logging
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import backend.integrations  # noqa: F401  registers the connectors
from backend.aws.clients import AWS_ERRORS
from backend.db.engine import platform_engine
from backend.db.models import Connector, ModelVersion, Project, Question, Run
from backend.guardrails.approvals import ApprovalError
from backend.integrations import registry, service
from backend.integrations.base import ConnectorError
from backend.runtime import runs
from backend.runtime.deployment import Deployment
from backend.runtime.lab import Lab
from backend.runtime.monitoring import Monitoring, as_number, request_check, save_outcomes
from backend.runtime.rollback import go_back
from backend.settings import Settings

from . import events, health, views
from .schemas import (ApprovalOut, CatalogOut, ConnectorOut, Decision, EventOut, ExperimentOut, ModelOut, MonitoredModel, NewConnector, NewLogin,
                      NewRequest, Outcomes, PlatformOut, Problem, ProjectOut, QuestionOut, Reply, RolledBack, RunCreated, RunOut,
                      RunSummary, Saved, Service)

log = logging.getLogger(__name__)
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


def create_app(settings: Settings, deployment: Deployment | None = None) -> FastAPI:
    sessions = sessionmaker(platform_engine(settings), expire_on_commit=False)
    lab, user = Lab(settings, sessions), getpass.getuser()
    deployment, monitoring = deployment or Deployment(settings, sessions, lab), Monitoring(settings, sessions, lab)
    app = FastAPI(title="Agentic MLOps API", docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
                  separate_input_output_schemas=False, responses={code: {"model": Problem} for code in (409, 422, 503)})
    app.add_middleware(OnlyFromHere, settings=settings)
    _explain_errors(app)

    def reading():
        with sessions() as db:
            yield db
    Db = Annotated[Session, Depends(reading, scope="function")]

    def project(project_id: UUID, db: Db) -> UUID:
        if db.get(Project, project_id) is None:
            raise HTTPException(404, "There is no such project.")
        return project_id
    ProjectId = Annotated[UUID, Depends(project, scope="function")]

    def existing_run(run_id: UUID, db: Db) -> UUID:
        if db.get(Run, run_id) is None:
            raise HTTPException(404, "There is no such run.")
        return run_id
    RunId = Annotated[UUID, Depends(existing_run, scope="function")]

    def champion(db: Session, version_id: UUID) -> ModelVersion:
        version = db.get(ModelVersion, version_id)
        if version is None:
            raise HTTPException(404, "There is no such model version.")
        if version.status != "champion":
            raise HTTPException(409, f"Version {version.version} is not in use. Reload the page.")
        return version

    def connector(db: Session, connector_id: UUID) -> Connector:
        if (row := db.get(Connector, connector_id)) is None:
            raise HTTPException(404, "There is no such connector.")
        return row

    # Projects and connectors

    @app.get("/api/projects")
    def projects(db: Db) -> list[ProjectOut]:
        return [ProjectOut.model_validate(p) for p in db.scalars(select(Project).order_by(Project.created_at))]

    @app.get("/api/connectors/catalog")
    def catalog() -> list[CatalogOut]:
        return [CatalogOut.model_validate(entry) for entry in registry.catalog()]

    @app.get("/api/projects/{project_id}/connectors")
    def connectors(project_id: ProjectId, db: Db) -> list[ConnectorOut]:
        return [views.connector(c) for c in db.scalars(select(Connector).where(Connector.project_id == project_id).order_by(Connector.impl))]

    @app.post("/api/projects/{project_id}/connectors", status_code=201)
    def connect(project_id: ProjectId, body: NewConnector) -> ConnectorOut:
        try:
            category = registry.get(body.impl).category
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        with sessions.begin() as db:
            db.get_one(Project, project_id, with_for_update=True)  # so two requests cannot both add one
            if db.scalar(select(Connector.id).where(Connector.project_id == project_id, Connector.category == category).limit(1)):
                raise HTTPException(409, "This project already has a connector of this kind. Change its login instead.")
            return views.connector(service.connect(settings, db, project_id, body.impl, body.config))

    @app.put("/api/connectors/{connector_id}")
    def reconnect(connector_id: UUID, body: NewLogin) -> ConnectorOut:
        with sessions.begin() as db:
            return views.connector(service.reconnect(settings, db, connector(db, connector_id), body.config))

    @app.post("/api/connectors/{connector_id}/probe")
    def probe(connector_id: UUID) -> ConnectorOut:
        with sessions.begin() as db:
            return views.connector(service.check(settings, connector(db, connector_id)))

    # Runs

    @app.post("/api/projects/{project_id}/requests", status_code=201)
    def start(project_id: ProjectId, body: NewRequest) -> RunCreated:
        return RunCreated(run_id=runs.start(settings, sessions, project_id, body.text, user))

    @app.get("/api/projects/{project_id}/runs")
    def run_list(project_id: ProjectId, db: Db) -> list[RunSummary]:
        return views.run_list(db, project_id)

    @app.get("/api/runs/{run_id}")
    def run(run_id: RunId, db: Db) -> RunOut:
        return views.run_detail(db, run_id)

    @app.get("/api/runs/{run_id}/events", response_class=StreamingResponse,
             responses={200: {"model": EventOut, "description": "Server-sent events, see events.py"}})
    async def follow(run_id: RunId, after: Annotated[int, Query(ge=0)] = 0,
                     last_event_id: Annotated[str, Header()] = "") -> StreamingResponse:
        after = max(after, int(last_event_id) if last_event_id.isdecimal() else 0)
        return StreamingResponse(events.stream(sessions, run_id, after), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.post("/api/runs/{run_id}/cancel", status_code=204)
    def cancel(run_id: RunId) -> None:
        runs.cancel(sessions, run_id, user)

    # Questions and approvals

    @app.get("/api/questions")
    def open_questions(db: Db) -> list[QuestionOut]:
        return views.open_questions(db)

    @app.get("/api/runs/{run_id}/questions")
    def questions(run_id: RunId, db: Db) -> list[QuestionOut]:
        return views.questions(db, Question.run_id == run_id)

    @app.post("/api/questions/{question_id}/answer", status_code=204)
    def answer(question_id: UUID, body: Reply) -> None:
        runs.reply(settings, sessions, question_id, body.text, user)

    @app.get("/api/approvals")
    def approvals(db: Db, status: Literal["pending", "decided"] = "pending") -> list[ApprovalOut]:
        return views.pending_approvals(db) if status == "pending" else views.decided_approvals(db)

    @app.post("/api/approvals/{approval_id}/decision", status_code=204)
    def decide(approval_id: UUID, body: Decision) -> None:
        runs.answer(settings, sessions, approval_id, body.approve, user, body.comment)

    # Models

    @app.get("/api/projects/{project_id}/experiments")
    def experiments(project_id: ProjectId, db: Db) -> list[ExperimentOut]:
        return views.experiments(settings, db, project_id)

    @app.get("/api/projects/{project_id}/models")
    def models(project_id: ProjectId, db: Db) -> list[ModelOut]:
        return views.models(settings, db, project_id)

    @app.post("/api/models/{version_id}/rollback")
    def rollback(version_id: UUID) -> RolledBack:
        """Takes the version that is in use now, so a second click does not go back one version further."""
        with sessions() as db:
            current = champion(db, version_id)
        warning = None
        try:
            go_back(deployment, monitoring, current.mlflow_model, f"user:{user}")
        except AWS_ERRORS:
            log.exception("the model was rolled back, but its checks could not be scheduled")
            warning = "AWS cannot be reached, so the checks of this version are not scheduled yet. Once AWS is back, run: python -m backend.aws.bootstrap"
        with sessions() as db:
            now = db.scalars(select(ModelVersion).where(
                ModelVersion.mlflow_model == current.mlflow_model, ModelVersion.status == "champion")).one()
        return RolledBack(model=now.mlflow_model, version=now.version, warning=warning)

    @app.post("/api/models/{version_id}/drift-checks", status_code=202)
    def check_drift(version_id: UUID) -> None:
        with sessions() as db:
            if champion(db, version_id).monitoring is None:
                raise HTTPException(409, "This model is not being watched yet.")
        request_check(settings, version_id)

    @app.post("/api/models/{version_id}/ground-truth", status_code=201)
    def ground_truth(version_id: UUID, body: Outcomes) -> Saved:
        with sessions.begin() as db:
            labels, actual = champion(db, version_id).bundle["labels"], {}
            for row in body.rows:
                try:
                    value = as_number(row.actual, labels)
                except ValueError:
                    value = None
                if value is None or value - value != 0:  # also refuses infinite, and not a number
                    raise HTTPException(422, f"'{row.actual}' for {row.entity_id} is not " + (
                        f"one of the outcomes this model knows: {', '.join(labels)}." if labels else "a number."))
                actual[row.entity_id] = value
            save_outcomes(db, version_id, actual)
        return Saved(rows=len(actual))

    @app.get("/api/projects/{project_id}/monitoring")
    def monitored(project_id: ProjectId, db: Db, days: Annotated[int, Query(ge=1, le=31)] = 1) -> list[MonitoredModel]:
        return views.monitoring(settings, db, project_id, days)

    # Platform

    @app.get("/api/platform")
    def platform() -> PlatformOut:
        return views.platform(settings)

    @app.get("/api/platform/services")
    def services() -> list[Service]:
        return health.services(settings, sessions)

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
    def unknown(rest: str) -> None:
        raise HTTPException(404, "There is no such address.")

    _serve_ui(app, settings)
    return app


class OnlyFromHere:
    """Refuses other websites and adds the security headers. Plain ASGI, because the wrapper of FastAPI gets in the way of live updates."""
    def __init__(self, app: ASGIApp, settings: Settings):
        self._app = app
        self._hosts = {f"{host}:{urlsplit(settings.api_url).port}" for host in ("127.0.0.1", "localhost")}
        self._origins = {f"http://{host}" for host in self._hosts} | {settings.ui_dev_url}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        headers, refusal = Headers(scope=scope), None
        origin = headers.get("origin")  # browsers always send it with everything but GET and HEAD
        if headers.get("host") not in self._hosts:  # a website can point its own name at this machine (DNS rebinding)
            refusal = JSONResponse({"detail": "Unknown host."}, 400)
        elif scope["method"] not in ("GET", "HEAD") and origin is not None and origin not in self._origins:
            refusal = JSONResponse({"detail": "Requests from other websites are not accepted."}, 403)

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)
        await (refusal or self._app)(scope, receive, with_headers)


def _explain_errors(app: FastAPI) -> None:
    """Every error is {"detail": text}, and never repeats what was sent: it could be a password."""
    def problem(status: int, text: str) -> JSONResponse:
        return JSONResponse({"detail": text}, status)

    def refused(_, error: Exception) -> JSONResponse:
        return problem(409, str(error))

    def invalid(_, error: ValidationError | RequestValidationError) -> JSONResponse:
        parts = [(".".join(str(p) for p in e["loc"] if p != "body"), e["msg"]) for e in error.errors()]
        return problem(422, "; ".join(f"{where}: {message}" if where else message for where, message in parts))

    def database(_, error: Exception) -> JSONResponse:
        log.error("database: %s", error)
        return problem(503, "The platform database cannot be reached.")

    def aws(_, error: Exception) -> JSONResponse:
        log.error("AWS: %s", error)
        return problem(503, "AWS cannot be reached. See the Settings page.")

    for kinds, handler in (((ApprovalError, ConnectorError), refused), ((ValidationError, RequestValidationError), invalid),
                           ((OperationalError,), database), (AWS_ERRORS, aws)):
        for kind in kinds:
            app.add_exception_handler(kind, handler)


def _serve_ui(app: FastAPI, settings: Settings) -> None:
    index = settings.ui_dir / "index.html"
    app.mount("/assets", StaticFiles(directory=settings.ui_dir / "assets", check_dir=False))

    @app.get("/{page:path}", include_in_schema=False)
    def ui(page: str):
        """The UI decides what to show for each address."""
        if not index.exists():
            return PlainTextResponse("The UI has not been built yet. In the folder frontend, run: npm install, then npm run build", 503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
