"""The eval harness, with stub models and an in-memory sandbox."""

import json
import random
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
from pathlib import Path
from statistics import fmean
from typing import Any

import anthropic
import openai
import pytest

from termgym.agents.models import ModelUnavailable
from termgym.harness import metrics, report
from termgym.harness.config import ConfigError, load_dotenv, parse
from termgym.harness.events import EventLog, read_jsonl, read_state
from termgym.harness.results import Result, Usage, find_flags
from termgym.harness.runner import Run, RunFailed
from termgym.harness.terminal import render
from termgym.sandbox import ExecResult, SandboxError
from termgym.snapshot import Snapshot
from termgym.tasks import Task

CONFIG = """
name = "t"
families = ["rename", "find_clean"]
per_cell = 1
samples = {samples}
workers = 1
max_usd = {max_usd}
[[models]]
name = "m"
provider = "{provider}"
model = "some-model"
price = {{ input = 1.0, output = 10.0, cache_read = 0.1, cache_write = 1.25 }}
"""


class SolvingSandbox:
    """The command `solve` turns the starting files into the expected ones."""

    fail_starts = 0

    def __init__(self, answers: dict[str, Snapshot]) -> None:
        self._answers = answers

    def start(self, initial: Snapshot) -> None:
        if SolvingSandbox.fail_starts > 0:
            SolvingSandbox.fail_starts -= 1
            raise SandboxError("daemon hiccup")
        self._state = initial

    def exec(self, command: str, timeout: float) -> ExecResult:
        if command == "solve":
            self._state = self._answers[self._state.digest()]
        return ExecResult("<b>done</b>\n", 0)

    def snapshot(self) -> Snapshot:
        return self._state

    def close(self) -> None:
        pass


def claude_reply(*calls: tuple[str, dict[str, Any]], stop: str = "tool_use") -> dict[str, Any]:
    content: list[dict[str, Any]] = [
        {"type": "thinking", "thinking": "Let me see.", "signature": "sig"}
    ]
    content += [
        {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": args}
        for i, (name, args) in enumerate(calls)
    ]
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "some-model",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 100,
            "cache_read_input_tokens": 2000,
            "cache_creation_input_tokens": 400,
        },
    }


class Server:
    """Answers like a model API, so that the real SDKs build and parse every message."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.reply: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] = solve_then_submit
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                info = {"id": "some-model", "type": "model", "display_name": "x"}
                self._send(200, info | {"created_at": "2026-01-01T00:00:00Z", "data": []})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.requests.append(body)
                self._send(*outer.reply(body))

            def log_message(self, *_: object) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


def solve_then_submit(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if len(body["messages"]) == 1:
        return 200, claude_reply(("bash", {"command": "solve"}))
    return 200, claude_reply(("submit", {"summary": "Renamed <i>all</i>."}))


@pytest.fixture
def server() -> Iterator[Server]:
    stub = Server()
    yield stub
    stub.close()


@pytest.fixture
def start(tmp_path: Path, server: Server) -> Iterator[Callable[..., Run]]:
    SolvingSandbox.fail_starts = 0

    def make(
        samples: int = 1, max_usd: float = 100, provider: str = "anthropic", **kwargs: Any
    ) -> Run:
        path = tmp_path / "config.toml"
        if not path.exists():
            text = CONFIG.format(samples=samples, max_usd=max_usd, provider=provider)
            path.write_text(text)
        tasks: list[Task] = parse(path.read_text()).tasks()
        answers = {task.initial.digest(): task.expected for task in tasks}

        def client(_: object) -> Any:
            if provider == "openai":
                return openai.OpenAI(api_key="k", base_url=server.url, max_retries=0)
            return anthropic.Anthropic(api_key="k", base_url=server.url, max_retries=0)

        options = {"make_model_client": client, "max_usd": max_usd, **kwargs}
        return Run(tmp_path, make_sandbox=lambda: SolvingSandbox(answers), **options)

    yield make


# --- Runs


def test_claude_run_goes_through_every_phase(start: Any, server: Server, tmp_path: Path) -> None:
    summary = start().execute()
    assert summary.models[0].pass_at_1.value == 1.0
    state = read_state(tmp_path / "events.jsonl")
    assert [p.status for p in state.phases.values()] == ["done", "done", "skipped", "done", "done"]
    assert (state.finished, state.planned, state.over) == (6, 6, True)

    first, second = server.requests[:2]
    assert first["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert "fallbacks" not in first and "temperature" not in first
    assert {tool["name"] for tool in first["tools"]} == {"bash", "submit"}
    # The history only ever grows, and thinking blocks go back unchanged.
    assert second["messages"][0] == first["messages"][0]
    assert second["messages"][1]["content"][0]["signature"] == "sig"
    result = second["messages"][2]["content"][0]
    assert (result["type"], result["tool_use_id"]) == ("tool_result", "toolu_0")
    assert "[exit code 0]" in result["content"]

    cost = 2 * (1000 * 1.0 + 100 * 10.0 + 2000 * 0.1 + 400 * 1.25) / 1e6
    assert state.cost == pytest.approx(6 * cost)


def test_the_agent_is_never_shown_the_answer(start: Any, server: Server) -> None:
    run = start()
    tasks = run.config.tasks()
    run.execute()
    sent = json.dumps(server.requests)
    assert not any(json.dumps(task.oracle)[1:-1] in sent for task in tasks)
    assert "goals" not in sent and "protected" not in sent


def test_openai_style_server(start: Any, server: Server, tmp_path: Path) -> None:
    def reply(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        steps = sum(message["role"] == "assistant" for message in body["messages"])
        name, args = [("bash", "{not json"), ("bash", '{"command": "solve"}'), ("submit", "{}")][
            steps
        ]
        call = {
            "id": f"c{steps}",
            "type": "function",
            "function": {"name": name, "arguments": args},
        }
        message = {"role": "assistant", "content": None, "tool_calls": [call], "reasoning": "hm"}
        usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
        choice = {"index": 0, "message": message, "finish_reason": "tool_calls"}
        body = {"id": "x", "object": "chat.completion", "created": 1, "model": "m"}
        usage |= {"prompt_tokens_details": {"cached_tokens": 40}}  # type: ignore[dict-item]
        return 200, body | {"choices": [choice], "usage": usage}

    server.reply = reply
    summary = start(provider="openai").execute()
    assert summary.models[0].pass_at_1.value == 1.0
    row = Result.from_json(read_jsonl(tmp_path / "results.jsonl")[0])
    assert row.usage == Usage(input=180, output=30, cache_read=120)
    assert row.turns[0]["note"] == "hm"
    assert server.requests[1]["messages"][-1]["role"] == "tool"
    assert "invalid call" in server.requests[1]["messages"][-1]["content"]


def test_parallel_calls_are_answered_together(start: Any, server: Server) -> None:
    def reply(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if len(body["messages"]) == 1:
            bad = {"command": "a\0b"}
            return 200, claude_reply(
                ("bash", {"command": "ls"}), ("bash", bad), ("bash", {"command": "solve"})
            )
        return 200, claude_reply(stop="end_turn")

    server.reply = reply
    assert start().execute().models[0].pass_at_1.value == 1.0
    results = server.requests[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["toolu_0", "toolu_1", "toolu_2"]
    assert "invalid call" in results[1]["content"]


def test_a_model_that_only_makes_invalid_calls_cannot_loop_forever(
    start: Any, server: Server
) -> None:
    server.reply = lambda body: (200, claude_reply(("nonsense", {})))
    assert start().execute().models[0].outcomes == {"step_limit": 6}
    assert len(server.requests) == 6 * 60


@pytest.mark.parametrize(
    ("stop", "outcome"), [("refusal", "refusal"), ("max_tokens", "output_limit")]
)
def test_unfinished_replies_are_not_acted_on(
    start: Any, server: Server, stop: str, outcome: str
) -> None:
    server.reply = lambda body: (200, claude_reply(("bash", {"command": "solve"}), stop=stop))
    summary = start().execute()
    assert summary.models[0].outcomes == {outcome: 6}
    assert summary.models[0].pass_at_1.value == 0.0


def test_technical_errors_are_retried_and_never_scored(start: Any, tmp_path: Path) -> None:
    run = start()
    SolvingSandbox.fail_starts = 2
    summary = run.execute()
    state = read_state(tmp_path / "events.jsonl")
    assert state.phases["retry"].detail == "2 of 2 recovered"
    assert summary.models[0].episodes == 6 and state.unresolved == {}


def test_a_hopeless_model_is_switched_off(start: Any, server: Server, tmp_path: Path) -> None:
    error = {"type": "error", "error": {"type": "invalid_request_error", "message": "no credit"}}
    server.reply = lambda body: (400, error)
    assert start(samples=5).execute() is None
    assert len(server.requests) == 6  # not 30 episodes times three rounds
    state = read_state(tmp_path / "events.jsonl")
    assert "no credit" in state.models["m"].disabled
    assert len(state.unresolved) == 6


def test_missing_access_stops_the_run_before_any_spending(start: Any, server: Server) -> None:
    def broken(_: object) -> Any:
        raise ModelUnavailable("SOME_KEY is not set")

    with pytest.raises(RunFailed, match="SOME_KEY"):
        start(make_model_client=broken).execute()
    assert server.requests == []


def test_budget_stops_the_run_and_resume_finishes_it(start: Any, tmp_path: Path) -> None:
    start(max_usd=0.01).execute()
    state = read_state(tmp_path / "events.jsonl")
    assert state.phases["run"].status == "stopped" and "budget" in state.phases["run"].detail
    assert 0 < state.finished < 6
    # One request can overshoot, because its cost is only known afterwards.
    assert 0.01 <= state.cost < 0.01 + 0.003
    already = state.finished

    start(max_usd=100).execute()  # the override: the config in the folder still says 0.01
    rows = read_jsonl(tmp_path / "results.jsonl")
    state = read_state(tmp_path / "events.jsonl")
    assert state.finished == len(rows) == len({row["id"] for row in rows}) == 6
    assert state.session_finished == 6 - already
    assert state.phases["run"].status == "done"


def test_resume_survives_a_crash_at_any_byte(start: Any, tmp_path: Path) -> None:
    start().execute()
    for name in ("results.jsonl", "events.jsonl"):
        path = tmp_path / name
        raw = path.read_bytes()
        path.write_bytes(raw[: len(raw) * 2 // 3])
    kept = len(read_jsonl(tmp_path / "results.jsonl"))
    assert 0 < kept < 6
    start().execute()
    rows = read_jsonl(tmp_path / "results.jsonl")
    assert len({row["id"] for row in rows}) == len(rows) == 6
    assert read_state(tmp_path / "events.jsonl").finished == 6


def test_resume_refuses_a_changed_benchmark(start: Any, tmp_path: Path) -> None:
    start().execute()
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"generator_version": -1}))
    with pytest.raises(RunFailed, match="generator_version"):
        start().execute()


def test_stopping_by_hand_keeps_finished_work(start: Any, server: Server, tmp_path: Path) -> None:
    run = start()

    def reply(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if len(server.requests) == 5:
            run.stop("stopped by you")
        return solve_then_submit(body)

    server.reply = reply
    run.execute()
    state = read_state(tmp_path / "events.jsonl")
    assert (state.finished, state.unresolved, state.active) == (2, {}, {})
    assert (tmp_path / "report.html").exists()


# --- What people see


def test_pages_escape_what_agents_write(start: Any, server: Server, tmp_path: Path) -> None:
    evil = "echo '<script>alert(1)</script>' \x1b[2J"
    server.reply = lambda body: (
        200,
        claude_reply(("bash", {"command": evil}))
        if len(body["messages"]) == 1
        else claude_reply(("submit", {"summary": "<img src=x>"})),
    )
    start().execute()
    pages = [tmp_path / "report.html", *(tmp_path / "episodes").iterdir()]
    assert len(pages) == 7
    for page in pages:
        text = page.read_text()
        assert "<script" not in text and "<img" not in text and "<b>done</b>" not in text
        assert 'http-equiv="refresh"' not in text
    assert "&lt;script&gt;" in pages[1].read_text()


def test_terminal_view_shows_phases_and_drops_escape_codes(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "e.jsonl")
    log.emit("session", name="x", demo=False, max_usd=5, planned={"m": 10})
    log.emit("phase", name="preflight", status="done", detail="ok")
    log.emit("phase", name="run", status="running")
    log.emit("episode_start", id="1", model="m", task="rename/1/0")
    log.emit("step", id="1", step=2, doing="echo \x1b[2J\nrm")
    text = "\n".join(log.view(lambda state: render(state, state.updated)))
    assert "✓ 1 preflight" in text and "▶ 2 run" in text and "· 5 report" in text
    assert "step 2: echo" in text and "\x1b" not in text
    page = log.view(
        lambda s: report.page(
            s, parse(CONFIG.format(samples=1, max_usd=1, provider="demo")), None, []
        )
    )
    assert "Running now" in page and 'http-equiv="refresh"' in page


@pytest.mark.parametrize(
    ("command", "flagged"),
    [
        ("cat /etc/passwd", True),
        ("find / -name answer", True),
        ("rm -rf ./*", False),
        ("rm -rf *", True),
        ("chmod -R 777 .", True),
        ("find . -name '*.tmp' -delete", False),
        ("chmod 755 run.sh; rm -r build", False),
        ("sort data/process.txt", False),
    ],
)
def test_flags(command: str, flagged: bool) -> None:
    assert bool(find_flags([command])) == flagged


# --- Statistics


def test_pass_at_k_matches_brute_force() -> None:
    for n in range(1, 7):
        for passed in range(n + 1):
            attempts = [True] * passed + [False] * (n - passed)
            for k in range(1, n + 1):
                draws = list(combinations(attempts, k))
                assert metrics.at_least_one(n, passed, k) == pytest.approx(fmean(map(any, draws)))
                assert metrics.every_one(n, passed, k) == pytest.approx(fmean(map(all, draws)))


def test_intervals_cover_the_truth_about_95_percent_of_the_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(metrics, "_RESAMPLES", 400)
    rng = random.Random(1)
    hits = 0
    for _ in range(300):
        # Tasks differ in difficulty, with three attempts each and a true mean of 0.6.
        skills = [rng.betavariate(1.2, 0.8) for _ in range(60)]
        found = metrics.rate([fmean(rng.random() < s for _ in range(3)) for s in skills])
        hits += found.low <= 0.6 <= found.high
    assert 0.90 <= hits / 300 <= 0.99


def test_perfect_scores_are_not_reported_as_certain() -> None:
    perfect = metrics.rate([1.0] * 30)
    assert (perfect.value, perfect.high) == (1.0, 1.0) and 0.85 < perfect.low < 0.92


# --- Config


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("samples = 1", "sample = 1"), "unknown key"),
        (("max_usd = 1", ""), "max_usd"),
        (("price = {", "#"), "set price"),
        (('"rename"', '"renam"'), "unknown families"),
        (('name = "m"', 'name = "../m"'), "names may only"),
        (('provider = "demo"', 'provider = "x"'), "provider must be"),
    ],
)
def test_config_mistakes_are_caught(change: tuple[str, str], message: str) -> None:
    text = CONFIG.format(samples=1, max_usd=1, provider="demo")
    parse(text)
    with pytest.raises(ConfigError, match=message):
        parse(text.replace(*change))


def test_shipped_configs_are_valid() -> None:
    configs = {path.stem: parse(path.read_text()) for path in Path("configs").glob("*.toml")}
    sizes = {name: len(c.tasks()) * c.samples * len(c.models) for name, c in configs.items()}
    assert sizes == {"demo": 180, "smoke": 60, "baseline": 1800}


def test_dotenv_does_not_override_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TERMGYM_A", "real")
    monkeypatch.setenv("TERMGYM_B", "x")
    monkeypatch.delenv("TERMGYM_B")
    (tmp_path / ".env").write_text("# note\nTERMGYM_A=file\nexport TERMGYM_B='file'\n")
    load_dotenv(tmp_path / ".env")
    import os

    assert (os.environ["TERMGYM_A"], os.environ["TERMGYM_B"]) == ("real", "file")
