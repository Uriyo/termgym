"""Isolation and end-to-end validity on real containers."""

import subprocess
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from termgym.agents import SCRIPTED, ScriptedAgent, run_episode, validity_problem
from termgym.env import TermEnv
from termgym.sandbox import DockerSandbox, SandboxError, WorkspaceTooLarge
from termgym.snapshot import Entry, Snapshot
from termgym.tasks import DIFFICULTIES, FAMILIES, Task, TaskId, make_task
from termgym.tasks.base import Probe, TaskBuilder
from termgym.tasks.checks import IsFile
from termgym.tasks.repair_script import TEMPLATES, Template

pytestmark = pytest.mark.docker

START = Snapshot(
    {
        "a b.txt": Entry(data=b"one", mode=0o640, mtime=1_600_000_000),
        "sub/-x": Entry(data=b"two"),
        "link": Entry("symlink", b"sub", 0o777),
    }
)


@pytest.fixture
def box(image: str) -> Iterator[DockerSandbox]:
    sandbox = DockerSandbox(image)
    sandbox.start(START)
    yield sandbox
    sandbox.close()


def test_files_survive_the_round_trip_exactly(box: DockerSandbox) -> None:
    assert dict(box.snapshot()) == dict(START)
    with pytest.raises(SandboxError):
        box.exec("true", 5)


def test_agent_is_confined(box: DockerSandbox) -> None:
    def fails(command: str) -> bool:
        return box.exec(command, 5).exit_code not in (0, None)

    assert box.exec("id -u", 5).output == "1000\n"
    assert fails("touch /etc/x")
    assert fails("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 2)\"")
    assert fails("ls /var/run/docker.sock")
    assert box.exec("grep CapEff /proc/self/status", 5).output.split()[1].strip("0") == ""


def test_runaway_commands_are_contained(box: DockerSandbox) -> None:
    started = time.monotonic()
    result = box.exec("echo before; sleep 60", 1)
    assert (result.output, result.timed_out) == ("before\n", True)
    noisy = box.exec("yes", 1)
    assert noisy.truncated and len(noisy.output) == 4096
    # A background process that keeps the output pipe open must not hang the episode.
    assert box.exec("sleep 60 & echo hi", 1).output == "hi\n"
    assert time.monotonic() - started < 20
    assert box.exec("echo still alive", 5).output == "still alive\n"


def test_disk_and_sparse_file_limits(box: DockerSandbox) -> None:
    assert box.exec("head -c 100M /dev/zero > big", 10).exit_code != 0
    assert box.exec("rm big; truncate -s 1T huge", 10).exit_code == 0
    with pytest.raises(WorkspaceTooLarge):
        box.snapshot()


def test_special_files_and_hard_links_are_read_safely(box: DockerSandbox) -> None:
    assert box.exec("mkfifo pipe; ln 'a b.txt' hard; ln -s /etc/passwd evil", 5).exit_code == 0
    state = box.snapshot()
    assert state["pipe"].kind == "other"
    assert state["hard"].data == state["a b.txt"].data == b"one"
    assert (state["evil"].kind, state["evil"].data) == ("symlink", b"/etc/passwd")


def test_close_removes_container_and_volume(image: str) -> None:
    sandbox = DockerSandbox(image)
    sandbox.start(START)
    name = sandbox._container
    assert name is not None
    fmt = "{{range .Mounts}}{{.Name}}{{end}}"
    inspect = ["docker", "inspect", "--format", fmt, name]
    volume = subprocess.run(inspect, capture_output=True, text=True, check=True).stdout.strip()
    assert volume
    sandbox.close()
    for kind, target in (("container", name), ("volume", volume)):
        done = subprocess.run(["docker", kind, "inspect", target], capture_output=True)
        assert done.returncode != 0, kind


def test_agent_cannot_kill_its_own_container(box: DockerSandbox) -> None:
    """Otherwise a failing agent could turn its 0 into an infrastructure error."""
    box.exec("kill -9 -1; kill -9 1", 5)
    assert box.exec("echo alive", 5).output == "alive\n"
    box.exec("python3 -c 'x = bytearray(10**9)'", 5)
    box.exec(":(){ :|:& };:", 2)
    assert dict(box.snapshot()) == dict(START)


def run_all(image: str, jobs: list[tuple[Task, str, ScriptedAgent]]) -> list[str]:
    def problem(job: tuple[Task, str, ScriptedAgent]) -> str | None:
        task, name, agent = job
        with TermEnv(lambda: DockerSandbox(image)) as env:
            return validity_problem(name, run_episode(env, agent, task))

    with ThreadPoolExecutor(4) as pool:
        return [found for found in pool.map(problem, jobs) if found]


@pytest.mark.parametrize("level", DIFFICULTIES)
@pytest.mark.parametrize("family", FAMILIES)
def test_oracle_solves_and_cheats_fail(family: str, level: int, image: str) -> None:
    task = make_task(family, level, 0)
    built = ((name, build(task)) for name, build in SCRIPTED.items())
    assert run_all(image, [(task, name, agent) for name, agent in built if agent]) == []


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.name)
def test_hidden_tests_catch_every_script_bug_on_its_own(template: Template, image: str) -> None:
    """So a script with one of two bugs left can never pass."""
    b = TaskBuilder(TaskId("probe", 1, 0))
    b.add("s.sh", b"broken")
    b.add("other")
    cases = tuple(template.case(b) for _ in range(3))
    b.edit("s.sh", template.source(), {"fix": IsFile()}, IsFile(), Probe("s.sh", cases))
    task = b.build("fix s.sh", "true")
    env = TermEnv(lambda: DockerSandbox(image))
    for bug in template.bugs:
        state = Snapshot({**task.expected, "s.sh": Entry(data=template.source((bug,)))})
        assert env._run_probes(task, state) == set(), bug
    assert env._run_probes(task, task.expected) == {"s.sh"}
