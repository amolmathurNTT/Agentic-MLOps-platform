import re
from pathlib import Path

import pytest

from backend.aws import mirror
from backend.aws.bootstrap import bootstrap
from backend.aws.clients import platform_client
from backend.settings import ROOT, Settings
from demo.generate import FILES, make_csv
from demo.reset import reset


def settings(**values) -> Settings:
    return Settings(_env_file=None, postgres_password="p", source_ro_password="s", **values)


def test_passwords_are_hidden_when_printed():
    assert "SecretStr('**********')" in repr(settings())


def test_real_aws_needs_a_named_profile(monkeypatch):
    with pytest.raises(RuntimeError, match="PLATFORM_AWS_PROFILE"):
        platform_client("s3", settings(aws_mode="aws"))
    monkeypatch.setenv("AWS_ENDPOINT_URL", "https://127.0.0.1:9297")
    with pytest.raises(RuntimeError, match="AWS_ENDPOINT_URL"):
        platform_client("s3", settings(aws_mode="aws", platform_aws_profile="x"))


@pytest.mark.parametrize("action", [bootstrap, reset])
def test_setup_and_reset_refuse_real_aws(action):
    with pytest.raises(RuntimeError, match="only runs against AWS Emulator"):
        action(settings(aws_mode="aws", platform_aws_profile="x"))


def test_missing_emulator_gives_a_clear_error(tmp_path):
    with pytest.raises(RuntimeError, match="Is AWS Emulator running"):
        platform_client("s3", settings(emulator_state=tmp_path))


@pytest.mark.parametrize("key", ["../x", "a/../../x", "a//b", "/a", "a/", "."])
def test_mirror_rejects_unsafe_keys(tmp_path, key):
    with pytest.raises(ValueError):
        mirror.local_path(tmp_path, "b", key)


def test_mirror_encodes_names_windows_forbids(tmp_path):
    path = mirror.local_path(tmp_path, "b", "run:1/..\\x?.csv")
    assert path.parent.parent == tmp_path / "b" and not set(':?\\') & set(path.name + path.parent.name)


@pytest.mark.parametrize("name", FILES)
def test_demo_data_is_repeatable(name):
    assert make_csv(**FILES[name]) == (ROOT / "demo" / name).read_text(encoding="utf-8")


def test_only_the_client_factory_uses_boto3():
    files = [*Path(ROOT / "backend").rglob("*.py"), *Path(ROOT / "demo").rglob("*.py")]
    users = [f.name for f in files if re.search(r"^\s*(import|from) boto(3|core)", f.read_text(encoding="utf-8"), re.M)]
    assert users == ["clients.py"]
