"""What comes out of the sandbox is not trusted."""
import io
import json
import tarfile

import pytest

from backend.sandbox import SandboxCrash, SandboxError
from backend.sandbox.local_container import _read, _unpack


def pack(path, *members):
    with tarfile.open(path, "w") as archive:
        for name, content, kind in members:
            info = tarfile.TarInfo(name)
            info.size, info.type = len(content), kind
            info.linkname = "/etc/passwd" if kind != tarfile.REGTYPE else ""
            archive.addfile(info, io.BytesIO(content))


@pytest.mark.parametrize("name, kind", [("../evil", tarfile.REGTYPE), ("/etc/evil", tarfile.REGTYPE), ("a/b", tarfile.REGTYPE),
                                        ("C:evil", tarfile.REGTYPE), ("..\\evil", tarfile.REGTYPE), ("link", tarfile.SYMTYPE),
                                        ("hard", tarfile.LNKTYPE), ("pipe", tarfile.FIFOTYPE)])
def test_files_cannot_escape(tmp_path, name, kind):
    pack(tmp_path / "a.tar", (name, b"", kind))
    with pytest.raises(SandboxError, match="not allowed"):
        _unpack(tmp_path / "a.tar", tmp_path / "out", 1)
    assert list((tmp_path / "out").iterdir()) == []


def test_large_output_is_refused(tmp_path):
    pack(tmp_path / "a.tar", ("big", b"x" * 2**21, tarfile.REGTYPE))
    with pytest.raises(SandboxError, match="not allowed"):
        _unpack(tmp_path / "a.tar", tmp_path / "out", 1)


@pytest.mark.parametrize("text, message", [("", "without a result"), ("[1]", "unexpected"), (json.dumps({"crash": "KeyError", "line": "x"}), "KeyError")])
def test_strange_results_are_errors(tmp_path, text, message):
    (tmp_path / "result.json").write_text(text)
    with pytest.raises(SandboxCrash, match=message):
        _read(tmp_path)
