"""Starts one program inside the container, then sends the files it wrote to stdout as a tar archive.

Runs inside the sandbox only. The host treats everything that comes out as untrusted.
"""
import os
import resource
import subprocess
import sys
import tarfile

megabytes, cpus, program = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
# Set here and not by Podman, because rootless Podman cannot limit containers on every machine. They cannot be raised again.
resource.setrlimit(resource.RLIMIT_AS, (megabytes * 2**20,) * 2)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:cpus])
# More threads made training slower: tables are small, and the threads mostly wait for each other.
env = {**os.environ, "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "HOME": "/tmp",
       "PYTHONDONTWRITEBYTECODE": "1"}
with open("/tmp/log.txt", "wb") as log:
    code = subprocess.run([sys.executable, f"/programs/{program}.py"], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                          env=env).returncode
with open("/tmp/log.txt", "rb") as log:
    log.seek(max(0, os.path.getsize("/tmp/log.txt") - 20_000))
    with open("/out/log.txt", "wb") as copy:
        copy.write(log.read())
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
    archive.add("/out", arcname=".")
sys.exit(code)
