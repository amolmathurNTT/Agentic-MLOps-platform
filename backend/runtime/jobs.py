"""The run-jobs queue. A message only says "work on this run". The facts are in Postgres."""
import logging
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.orm import Session, sessionmaker

from backend.aws.clients import platform_client
from backend.db.models import Run
from backend.settings import Settings

log = logging.getLogger(__name__)
QUEUE = "run-jobs"


def send(settings: Settings, queue: str, run_id: UUID) -> bool:
    """Call this after committing. If sending fails, the reconciler finds the work later."""
    try:
        sqs = platform_client("sqs", settings)
        sqs.send_message(QueueUrl=sqs.get_queue_url(QueueName=settings.name(queue))["QueueUrl"], MessageBody=str(run_id))
        return True
    except Exception:
        log.warning("could not send run %s to %s. The reconciler will try again", run_id, queue, exc_info=True)
        return False


def enqueue(settings: Settings, sessions: sessionmaker[Session], run_id: UUID) -> None:
    """Have the worker look at this run. Call this after committing."""
    if not send(settings, QUEUE, run_id):
        return
    try:
        with sessions.begin() as db:
            db.execute(update(Run).where(Run.id == run_id).values(enqueued_at=func.now()))
    except Exception:  # worst case the run is queued twice
        log.warning("could not note that run %s was queued", run_id, exc_info=True)
