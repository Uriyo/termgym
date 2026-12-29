"""Agents backed by a language model. Every provider gets the same prompt, tools and limits."""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from termgym.agents.base import Turn
from termgym.env import Action, Bash, Limits, Submit
from termgym.harness.results import Usage

if TYPE_CHECKING:
    from termgym.harness.config import ModelConfig

SYSTEM = """\
You complete file and terminal tasks in a Linux container by running bash commands.

- Every command starts in the working directory /workspace, in a new shell. The files persist \
between commands, but `cd` and variables do not.
- Each command is stopped after {timeout:g} seconds, and output beyond 4096 bytes is cut off.
- You can run at most {steps} commands. There is no network access.
- bash, coreutils, findutils, sed, awk, jq, zip, unzip, tar and python3 are installed.
- No one can answer questions. Work from the task and what you find in the files.

Your work is judged only by the files in /workspace at the end. Call submit when you are done."""

_BASH = "Run a bash command in /workspace and get its output and exit code."
_SUBMIT = "Finish the task. Call this once, when all the work is done."


def _schema(field: str, description: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {field: {"type": "string", "description": description}},
        "required": [field],
        "additionalProperties": False,
    }


TOOLS = (
    ("bash", _BASH, _schema("command", "The command to run.")),
    ("submit", _SUBMIT, _schema("summary", "One or two sentences on what you did.")),
)


_MAX_COMMAND = 100_000  # Linux allows 128 KiB for a single argument
_INVALID = (
    f"Error: invalid call. Use bash(command) or submit(summary). A command must be plain text of "
    f"at most {_MAX_COMMAND} bytes."
)


class ModelUnavailable(RuntimeError):
    """This model cannot work at all: bad credentials, unknown model, missing package."""


class ModelCallFailed(RuntimeError):
    """One request failed after the SDK's own retries. The episode can be tried again."""


class Meter(Protocol):
    def before_call(self) -> None:
        """Raise to stop the episode, for example because the budget is spent."""
        ...

    def add(self, usage: Usage) -> None: ...


@dataclass(frozen=True, slots=True)
class Call:
    id: str
    name: str
    input: object


@dataclass(frozen=True, slots=True)
class Reply:
    calls: tuple[Call, ...]
    text: str
    thinking: str
    stop: str | None  # "refusal" or "output_limit" if the reply must not be acted on


class ModelAgent(ABC):
    """The tool loop. Subclasses only translate to and from one provider's message format."""

    def __init__(self, meter: Meter, limits: Limits) -> None:
        self.stop: str | None = None
        self._meter = meter
        self._system = SYSTEM.format(timeout=limits.command_timeout, steps=limits.max_steps)
        # Enough for normal work, but a model that only makes invalid calls cannot loop forever.
        self._calls_left = 2 * limits.max_steps
        self._queue: list[Call] = []
        self._running: Call | None = None
        self._results: list[tuple[Call, str]] = []
        self._note = ""

    @abstractmethod
    def _start(self, instruction: str) -> None: ...

    @abstractmethod
    def _add_results(self, results: Sequence[tuple[Call, str]]) -> None: ...

    @abstractmethod
    def _request(self) -> tuple[Reply, Usage]: ...

    def act(self, instruction: str, history: Sequence[Turn]) -> Action:
        if self._running is None:
            self._start(instruction)
        else:
            self._results.append((self._running, history[-1].result.observation))
        while True:
            while self._queue:
                call = self._queue.pop(0)
                action = self._to_action(call)
                if action is not None:
                    self._running = call
                    self._note = ""
                    return action
            if self._results:
                self._add_results(self._results)
                self._results = []
            if self._calls_left == 0:
                self.stop = "step_limit"
                return Submit(note=self._note)
            self._calls_left -= 1
            self._meter.before_call()
            reply, usage = self._request()
            self._meter.add(usage)
            self._note = "\n\n".join(part for part in (reply.thinking, reply.text) if part)
            if reply.stop is not None:
                self.stop = reply.stop
                return Submit(note=self._note)
            if not reply.calls:  # finishing without calling submit still counts as done
                return Submit(reply.text, self._note)
            self._queue = list(reply.calls)

    def _to_action(self, call: Call) -> Action | None:
        fields = call.input if isinstance(call.input, dict) else {}
        if call.name == "bash" and isinstance(command := fields.get("command"), str):
            if _runnable(command):
                return Bash(command, self._note)
        elif call.name == "submit":
            return Submit(str(fields.get("summary", "")), self._note)
        self._results.append((call, _INVALID))
        return None


def _runnable(command: str) -> bool:
    """Whether the operating system can take this text as one program argument."""
    try:
        return "\0" not in command and len(command.encode()) <= _MAX_COMMAND
    except UnicodeEncodeError:
        return False


class ClaudeAgent(ModelAgent):
    def __init__(self, client: Any, config: ModelConfig, meter: Meter, limits: Limits) -> None:
        super().__init__(meter, limits)
        self._client, self._config = client, config
        self._messages: list[Any] = []

    def _start(self, instruction: str) -> None:
        self._messages = [{"role": "user", "content": instruction}]

    def _add_results(self, results: Sequence[tuple[Call, str]]) -> None:
        blocks = [
            {"type": "tool_result", "tool_use_id": call.id, "content": text}
            for call, text in results
        ]
        self._messages.append({"role": "user", "content": blocks})

    def _request(self) -> tuple[Reply, Usage]:
        import anthropic

        options: dict[str, Any] = {}
        if self._config.thinking:
            options["thinking"] = {"type": "adaptive", "display": "summarized"}
        if self._config.effort:
            options["output_config"] = {"effort": self._config.effort}
        try:
            # No fallback model is set on purpose: an eval must only measure the model it names.
            response = self._client.messages.create(
                model=self._config.model,
                max_tokens=self._config.max_tokens,
                system=self._system,
                tools=[
                    {"name": name, "description": text, "input_schema": schema}
                    for name, text, schema in TOOLS
                ],
                messages=self._messages,
                cache_control={"type": "ephemeral"},
                **options,
                **self._config.params,
            )
        except (
            anthropic.AuthenticationError,
            anthropic.PermissionDeniedError,
            anthropic.NotFoundError,
        ) as exc:
            raise ModelUnavailable(str(exc)) from exc
        except anthropic.AnthropicError as exc:
            raise ModelCallFailed(f"{type(exc).__name__}: {exc}") from exc

        # Sent back unchanged: thinking blocks are only valid in an unedited conversation.
        self._messages.append({"role": "assistant", "content": response.content})
        stop = {"refusal": "refusal", "max_tokens": "output_limit"}.get(response.stop_reason or "")
        calls = tuple(Call(b.id, b.name, b.input) for b in response.content if b.type == "tool_use")
        if response.stop_reason != "tool_use":
            calls = ()
        used = response.usage
        return (
            Reply(
                calls,
                "\n".join(b.text for b in response.content if b.type == "text"),
                "\n".join(b.thinking for b in response.content if b.type == "thinking"),
                stop,
            ),
            Usage(
                used.input_tokens,
                used.output_tokens,
                used.cache_read_input_tokens or 0,
                used.cache_creation_input_tokens or 0,
            ),
        )


class OpenAIAgent(ModelAgent):
    """Any server that speaks the OpenAI chat API: OpenAI, OpenRouter, vLLM, Ollama."""

    def __init__(self, client: Any, config: ModelConfig, meter: Meter, limits: Limits) -> None:
        super().__init__(meter, limits)
        self._client, self._config = client, config
        self._messages: list[Any] = []

    def _start(self, instruction: str) -> None:
        self._messages = [
            {"role": "system", "content": self._system},
            {"role": "user", "content": instruction},
        ]

    def _add_results(self, results: Sequence[tuple[Call, str]]) -> None:
        self._messages += [
            {"role": "tool", "tool_call_id": call.id, "content": text} for call, text in results
        ]

    def _request(self) -> tuple[Reply, Usage]:
        import openai

        try:
            response = self._client.chat.completions.create(
                model=self._config.model,
                messages=self._messages,
                tools=[
                    {
                        "type": "function",
                        "function": {"name": name, "description": text, "parameters": schema},
                    }
                    for name, text, schema in TOOLS
                ],
                **self._config.params,
            )
        except (
            openai.AuthenticationError,
            openai.PermissionDeniedError,
            openai.NotFoundError,
        ) as exc:
            raise ModelUnavailable(str(exc)) from exc
        except openai.OpenAIError as exc:
            raise ModelCallFailed(f"{type(exc).__name__}: {exc}") from exc
        if not response.choices:
            raise ModelCallFailed("the server returned no choices")

        choice = response.choices[0]
        message = choice.message
        self._messages.append(message.model_dump(exclude_none=True))
        stop = {"length": "output_limit", "content_filter": "refusal"}.get(choice.finish_reason)
        calls = []
        for call in (message.tool_calls or []) if stop is None else []:
            try:
                arguments = json.loads(call.function.arguments)
            except ValueError:
                arguments = None  # reported back to the model as an invalid call
            calls.append(Call(call.id, call.function.name, arguments))
        extra = message.model_extra or {}
        thinking = extra.get("reasoning") or extra.get("reasoning_content") or ""
        used = response.usage
        cached = 0
        if used and used.prompt_tokens_details:
            cached = used.prompt_tokens_details.cached_tokens or 0
        return (
            Reply(tuple(calls), message.content or "", str(thinking), stop),
            Usage(used.prompt_tokens - cached, used.completion_tokens, cached) if used else Usage(),
        )


def make_client(config: ModelConfig) -> Any:
    """Build the SDK client. Shared by all episodes of a model."""
    try:
        if config.provider == "anthropic":
            import anthropic

            return anthropic.Anthropic(max_retries=5)
        import openai
    except ImportError as exc:
        raise ModelUnavailable(
            f"{exc.name} is not installed: run `uv sync --extra harness`"
        ) from exc
    key = "unused"  # local servers accept anything
    if config.api_key_env:
        key = os.environ.get(config.api_key_env, "")
        if not key:
            raise ModelUnavailable(f"{config.api_key_env} is not set")
    return openai.OpenAI(api_key=key, base_url=config.base_url, max_retries=5)


def check_access(client: Any, config: ModelConfig) -> None:
    """A free request that proves the credentials and the model name work."""
    try:
        if config.provider == "anthropic":
            client.models.retrieve(config.model)
        else:
            client.models.list()
    except TypeError as exc:  # how the Anthropic SDK reports that it found no credentials
        raise ModelUnavailable(
            "no Claude credentials found. Sign in with `ant auth login`, or set ANTHROPIC_API_KEY "
            "(a .env file works too)"
        ) from exc
    except Exception as exc:  # any failure here means the model cannot be used
        raise ModelUnavailable(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
