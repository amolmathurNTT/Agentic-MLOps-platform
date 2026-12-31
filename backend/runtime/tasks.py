"""Rules for agent tasks that the worker and the agent service share."""
from backend.db.models import AgentTask

MAX_FAILURES = 3  # the first try and two retries


def fail(task: AgentTask, error: str) -> None:
    """Record a failed attempt. The task is tried again until it has failed too often."""
    task.failures += 1
    task.error, task.heartbeat_at = error, None
    task.status = "failed" if task.failures >= MAX_FAILURES else "queued"
