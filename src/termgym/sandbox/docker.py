"""One locked-down container per episode, driven through the docker CLI."""

from __future__ import annotations

import hashlib
import tarfile
from pathlib import Path

from termgym.sandbox.base import ExecResult, SandboxError, WorkspaceTooLarge
from termgym.sandbox.process import Completed, run_limited
from termgym.snapshot import AGENT_UID, Snapshot

IMAGE_DIR = Path(__file__).parent / "image"
LABEL = "termgym=1"
WORKSPACE_MB = 64
OUTPUT_LIMIT = 4096
_ADMIN_TIMEOUT = 60.0
_ADMIN_LIMIT = 1_000_000
# How long past the in-container limit to wait before giving up on `docker exec` itself.
_GRACE = 3.0
_KILLED = 137
_USER = f"--user={AGENT_UID}:{AGENT_UID}"


def image_tag() -> str:
    """The tag is a hash of the Dockerfile, so editing it always triggers a rebuild."""
    digest = hashlib.sha256((IMAGE_DIR / "Dockerfile").read_bytes()).hexdigest()
    return f"termgym-sandbox:{digest[:12]}"


def ensure_image() -> str:
    tag = image_tag()
    if _docker("image", "inspect", tag).exit_code != 0:
        _checked(_docker("build", "-t", tag, str(IMAGE_DIR), timeout=900), "build the image")
    return tag


def _docker(*args: str, timeout: float = _ADMIN_TIMEOUT, stdin: bytes | None = None) -> Completed:
    try:
        return run_limited(["docker", *args], timeout=timeout, limit=_ADMIN_LIMIT, stdin=stdin)
    except FileNotFoundError as exc:
        raise SandboxError("the docker command is not installed") from exc


def _checked(done: Completed, action: str) -> Completed:
    if done.exit_code != 0:
        reason = "timed out" if done.exit_code is None else done.stderr.decode(errors="replace")
        raise SandboxError(f"could not {action}: {reason.strip()[-2000:]}")
    return done


class DockerSandbox:
    def __init__(self, image: str) -> None:
        self._image = image
        self._container: str | None = None
        self._frozen = False

    def start(self, initial: Snapshot) -> None:
        if self._container is not None:
            raise SandboxError("sandbox already started")
        # A tmpfs-backed volume rather than --tmpfs, because `docker cp` cannot see the latter.
        workspace = (
            "type=volume,dst=/workspace,volume-driver=local,volume-opt=type=tmpfs,"
            f'volume-opt=device=tmpfs,"volume-opt=o=size={WORKSPACE_MB}m,nr_inodes=20000,'
            f'uid={AGENT_UID},gid={AGENT_UID},mode=0755"'
        )
        done = _docker(
            *("run", "--detach", "--rm", "--init", "--pull=never", "--label", LABEL),
            *("--network=none", "--read-only", "--cap-drop=ALL"),
            # The main process belongs to root so that the agent cannot kill its own container,
            # which would turn a bad result into an "infrastructure failure". _USER runs commands.
            "--user=0:0",
            *("--security-opt=no-new-privileges", "--pids-limit=128", "--cpus=1"),
            *("--memory=256m", "--memory-swap=256m", "--log-driver=none"),
            *("--tmpfs", "/tmp:size=16m,mode=1777", "--mount", workspace),
            *(self._image, "sleep", "infinity"),
        )
        self._container = _checked(done, "start a container").stdout.decode().strip()
        untar = ("exec", "-i", _USER, self._container, "tar", "-xpf", "-", "-C", "/workspace")
        _checked(_docker(*untar, stdin=initial.to_tar()), "load the starting files")

    def exec(self, command: str, timeout: float) -> ExecResult:
        container = self._running()
        limit = ("timeout", "--signal=KILL", str(timeout))
        done = run_limited(
            ["docker", "exec", _USER, container, *limit, "bash", "-c", command],
            timeout=timeout + _GRACE,
            limit=OUTPUT_LIMIT,
            merge_stderr=True,
        )
        if done.exit_code not in (0, None) and not self._alive(container):
            raise SandboxError("the container died while a command was running")
        # 137 also means the out-of-memory killer or a self-inflicted SIGKILL. Either way the
        # command did not finish, and the agent sees whatever it had printed.
        code = None if done.exit_code == _KILLED else done.exit_code
        return ExecResult(done.stdout.decode(errors="replace"), code, done.overflow)

    def snapshot(self) -> Snapshot:
        container = self._running()
        # Pausing stops background processes from changing files while they are being read.
        _checked(_docker("pause", container), "pause the container")
        self._frozen = True
        limit = 2 * WORKSPACE_MB * 1024 * 1024
        done = run_limited(
            ["docker", "cp", f"{container}:/workspace/.", "-"],
            timeout=_ADMIN_TIMEOUT,
            limit=limit,
            stop_on_overflow=True,  # sparse files can claim terabytes without using any space
        )
        if done.overflow:
            raise WorkspaceTooLarge(f"workspace is larger than {limit} bytes")
        _checked(done, "read the workspace")
        try:
            return Snapshot.from_tar(done.stdout)
        except tarfile.TarError as exc:
            raise SandboxError(f"could not parse the workspace archive: {exc}") from exc

    def close(self) -> None:
        container, self._container = self._container, None
        if container is not None:
            _docker("rm", "--force", "--volumes", container)

    def _running(self) -> str:
        if self._container is None or self._frozen:
            raise SandboxError("sandbox is not running")
        return self._container

    @staticmethod
    def _alive(container: str) -> bool:
        done = _docker("container", "inspect", "--format={{.State.Running}}", container)
        return done.exit_code == 0 and done.stdout.strip() == b"true"
