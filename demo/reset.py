"""Returns the platform to a clean demo state: python -m demo.reset --yes

Running models are stopped. MLflow is left alone: its registry would otherwise point at files that no longer exist.
"""
import shutil
import sys

from backend.aws.bootstrap import QUEUES, bootstrap
from backend.aws.clients import platform_client
from backend.aws.mirror import list_keys
from backend.db.engine import migrate
from backend.sandbox.local_container import container
from backend.settings import Settings, get_settings

from .seed import seed

ERASED_BUCKETS = ("datasets", "reports")


def reset(settings: Settings) -> None:
    settings.require_emulator("Reset")
    bootstrap(settings)
    s3, sqs = platform_client("s3", settings), platform_client("sqs", settings)
    for kind in ERASED_BUCKETS:
        bucket = settings.bucket(kind)
        for key in list_keys(s3, bucket):
            s3.delete_object(Bucket=bucket, Key=key)
        shutil.rmtree(settings.mirror_dir / bucket, ignore_errors=True)
    for queue in QUEUES:
        for name in (queue, f"{queue}-dlq"):
            sqs.purge_queue(QueueUrl=sqs.get_queue_url(QueueName=settings.name(name))["QueueUrl"])
    servers = container(settings, "ps", "-a", "--filter", f"name=^{settings.resource_prefix}model-", "--format", "{{.Names}}").split()
    if servers:
        container(settings, "rm", "-f", "--time", "3", *servers)
    shutil.rmtree(settings.models_dir, ignore_errors=True)
    migrate(settings, erase=True)
    bootstrap(settings)
    seed(settings)


if __name__ == "__main__":
    current = get_settings()
    if "--yes" not in sys.argv:
        sys.exit(f"This erases every table in the '{current.platform_db}' database, including runs, approvals and the "
                 "audit log, plus stored datasets, reports and queued jobs. Add --yes to continue.")
    reset(current)
    print("demo reset")
