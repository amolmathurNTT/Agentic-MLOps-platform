"""Sandbox for this machine: one new container per program, through Podman or Docker."""
import json
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from backend.settings import Settings

from .base import Limits, Sandbox, SandboxCrash, SandboxError, SandboxResult

PROGRAMS = Path(__file__).parent / "programs"
LOCKED_DOWN = ["--read-only", "--cap-drop", "all", "--security-opt", "no-new-privileges"]


def container(settings: Settings, *args: str, seconds: float = 60) -> str:
    """Run a container command and return what it prints."""
    try:
        done = subprocess.run([*settings.container_command.split(), *args], capture_output=True, timeout=seconds)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SandboxError(f"The container tool does not answer: {type(error).__name__}. Is Podman running?") from error
    if done.returncode:
        raise SandboxError(f"The container tool failed: {done.stderr.decode(errors='replace').strip()[-300:]}")
    return done.stdout.decode(errors="replace").strip()


def mount(source: Path, target: str) -> list[str]:
    return ["--mount", f"type=bind,src={source.resolve().as_posix()},dst={target},ro"]


class LocalContainerSandbox(Sandbox):
    def __init__(self, settings: Settings, limits: Limits | None = None, stopped: threading.Event | None = None):
        self._settings, self._limits, self._stopped = settings, limits or Limits(), stopped or threading.Event()

    def run(self, program: str, job: dict, inputs: dict[str, Path], output: Path) -> SandboxResult:
        limits, name = self._limits, f"mlops-sandbox-{uuid4().hex[:12]}"
        with tempfile.TemporaryDirectory() as folder:
            given = Path(folder) / "in"
            given.mkdir()
            (given / "job.json").write_text(json.dumps(job), encoding="utf-8")
            for target, source in inputs.items():
                shutil.copyfile(source, given / target)
            command = [
                *self._settings.container_command.split(), "run", "--rm", "--name", name, "--network", "none", *LOCKED_DOWN,
                "--timeout", str(limits.seconds), "--tmpfs", f"/out:size={limits.output_mb}m,mode=1777",
                "--tmpfs", "/tmp:size=200m,mode=1777", *mount(PROGRAMS, "/programs"), *mount(given, "/in"),
                self._settings.sandbox_image, "python", "/programs/main.py", str(limits.memory_mb), str(limits.cpus), program]
            archive, errors = Path(folder) / "out.tar", Path(folder) / "errors.txt"
            code = self._capture(command, name, archive, errors)
            try:
                _unpack(archive, output, limits.output_mb)
            except (tarfile.TarError, OSError) as error:
                if self._stopped.is_set():
                    raise SandboxError("The program was stopped, because its result is no longer needed.") from error
                if code is None:
                    raise SandboxError(f"The program did not finish within {limits.seconds} seconds.") from error
                detail = errors.read_text(encoding="utf-8", errors="replace").strip()[-300:]
                raise SandboxError(f"The sandbox stopped without a result (exit code {code}). It may have run out of time or "
                                   f"memory. {detail}".strip()) from error
        return _read(output)

    def _capture(self, command: list[str], name: str, archive: Path, errors: Path) -> int | None:
        """Save what the container sends, up to the size limit. Returns None if it was stopped or took too long."""
        limit, late, done = 2 * self._limits.output_mb * 2**20, threading.Event(), threading.Event()
        with archive.open("wb") as out, errors.open("wb") as err:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=err)

            def guard() -> None:
                deadline = time.monotonic() + self._limits.seconds + 30  # the container stops itself earlier. This is a second guard
                while not done.wait(0.5):
                    if self._stopped.is_set() or time.monotonic() > deadline:
                        late.set()
                        process.kill()
                        return
            threading.Thread(target=guard, daemon=True).start()
            try:
                size = 0
                while chunk := process.stdout.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise SandboxError("The program wrote too much output.")
                    out.write(chunk)
                process.wait()
            finally:
                done.set()
                if process.poll() is None or late.is_set():
                    process.kill()
                    subprocess.run([*self._settings.container_command.split(), "rm", "-f", name], capture_output=True, timeout=60)
                process.wait()
        return None if late.is_set() else process.returncode


def _unpack(archive: Path, output: Path, limit_mb: int) -> None:
    """The archive comes from a place where agent code ran, so nothing in it is trusted."""
    output.mkdir(parents=True, exist_ok=True)
    total = 0
    with tarfile.open(archive) as files:
        for member in files:
            name = member.name.removeprefix("./")
            if member.isdir():
                continue
            total += member.size
            if not member.isfile() or "/" in name or "\\" in name or ":" in name or name in ("", ".", "..") or total > limit_mb * 2**20:
                raise SandboxError("The program wrote files that are not allowed.")
            with files.extractfile(member) as source, (output / name).open("wb") as target:
                shutil.copyfileobj(source, target)


def _read(output: Path) -> SandboxResult:
    log = (output / "log.txt").read_text(encoding="utf-8", errors="replace") if (output / "log.txt").exists() else ""
    try:
        answer = json.loads((output / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SandboxCrash("The program stopped without a result. It may have run out of memory.", log) from error
    if not isinstance(answer, dict):
        raise SandboxCrash("The program returned something unexpected.", log)
    if "result" in answer:
        return SandboxResult(answer["result"], output, log)
    if "fault" in answer:
        raise SandboxError(str(answer["fault"])[:1000])
    line = f" in line {int(answer['line'])} of your code" if isinstance(answer.get("line"), int) else ""
    raise SandboxCrash(f"{str(answer.get('crash'))[:80]}{line}.", log)
