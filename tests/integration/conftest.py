"""Each test session gets its own database, buckets, queues and mirror folder, removed afterwards."""
from uuid import uuid4

import pytest

from backend.aws.bootstrap import create_buckets, create_queues, save_demo_secret
from demo.seed import seed
from isolated import isolated, remove_aws_resources  # noqa: F401
from running import World, make_sessions


@pytest.fixture(scope="session")
def settings(tmp_path_factory):
    with isolated(tmp_path_factory.mktemp("platform")) as test:
        yield test


@pytest.fixture(scope="module")
def base(settings):
    seed(settings)
    return settings


@pytest.fixture
def env(base):
    config = base.model_copy(update={"resource_prefix": f"{base.resource_prefix}{uuid4().hex[:6]}-", "retry_delay_seconds": 0})
    create_queues(config)
    save_demo_secret(config)
    return config


@pytest.fixture
def world(env):
    """A worker and an agent service in one, moved forward step by step."""
    engine, sessions = make_sessions(env)
    yield World(env, engine, sessions)
    engine.dispose()


@pytest.fixture
def factory(env):
    """The same, and it also runs the approved plan in real containers."""
    create_buckets(env)
    engine, sessions = make_sessions(env)
    yield World(env, engine, sessions, execute=True)
    engine.dispose()
