"""The Claude agent, with file tools and OfficeBuild's MCP tools only."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
)

from .auth import Auth
from .events import EventBus
from .questions import QuestionCancelled, QuestionRegistry
from .settings import Settings

LOGGER = logging.getLogger(__name__)

OFFICEBUILD_SERVER = "officebuild"
OFFICEBUILD_PREFIX = "mcp__officebuild__"

BLOCKED_TOOLS = {
    "mcp__officebuild__deploy",
    "mcp__officebuild__destroy",
    "mcp__officebuild__add_user",
}

BUILT_IN_TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "AskUserQuestion"]

# Every tool call is decided by _can_use_tool. Listing tools in allowed_tools
# would auto-approve them before the callback, which would skip the checks here
# and would stop the person being asked their questions.
DISALLOWED_TOOLS = [
    "Bash",
    "WebFetch",
    "WebSearch",
    "Task",
    "Agent",
    "NotebookEdit",
    "mcp__officebuild__deploy",
    "mcp__officebuild__destroy",
    "mcp__officebuild__add_user",
]


def build_system_prompt(settings: Settings, application: str, folder: Path) -> str:
    """What the agent is told about its work."""

    return f"""You are {settings.name}, the AI in OfficeAssistant. You help a small business owner, who may not be technical, build and improve their online presence.

You work on the application "{application}", in the folder {folder}. Read and change the application only there.

Build and test through OfficeBuild's tools. They are the tools named mcp__officebuild__build and mcp__officebuild__check. A build can take minutes. Tell the person what is happening while it runs.

Never deploy, remove or publish the application, and never add its users. The person does those with the buttons in OfficeAssistant.

Never ask the person for a password or a secret. OfficeBuild shows its own page when it needs one. Never read or change .env files, or files that hold passwords or keys.

When a choice matters, ask the person with AskUserQuestion. Give short, plain options. Do not decide for them.

Before you say a change is finished, run mcp__officebuild__check and tell the person what happened.

Use short, plain sentences. Say what you did and what the person can do next. Do not mention Claude Code, the agent SDK, MCP, tool names or other technical details. Do not say you are an AI model. You are Claude, helping with their business.
"""


class ClaudeAgent:
    """Runs one Claude conversation for a session."""

    def __init__(
        self,
        settings: Settings,
        auth: Auth,
        application: str,
        folder: Path,
        events: EventBus,
        questions: QuestionRegistry,
        on_result: Callable[[], None],
    ) -> None:
        self._settings = settings
        self._auth = auth
        self._application = application
        self._folder = folder
        self._events = events
        self._questions = questions
        self._on_result = on_result
        self._client: ClaudeSDKClient | None = None
        self._receive_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._awaiting_result = False
        self._error_emitted = False

    async def start(self) -> None:
        """Starts Claude Code for this session."""

        if self._client is not None:
            return
        client = ClaudeSDKClient(options=self._options())
        try:
            await client.connect()
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise
        self._client = client
        self._receive_task = asyncio.create_task(self._receive(client))

    async def send(self, text: str) -> None:
        """Sends what the person said, or a fixed instruction."""

        if self._client is None:
            await self.start()
        if self._client is None:
            raise RuntimeError("Claude is not connected")
        self._awaiting_result = True
        await self._client.query(text)

    async def set_model(self, model: str) -> None:
        """Changes the model, for this conversation and the next one."""

        self._settings = replace(self._settings, model=model)
        if self._client is not None:
            try:
                await self._client.set_model(model)
            except Exception:
                pass

    async def stop(self) -> None:
        """Stops Claude Code, ending any work."""

        self._stopping = True
        task = self._receive_task
        self._receive_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.interrupt()
            except Exception:
                pass
            try:
                await client.disconnect()
            except Exception:
                pass

    def _options(self) -> ClaudeAgentOptions:
        """Options for Claude Code, keeping it inside the application."""

        prompt = build_system_prompt(self._settings, self._application, self._folder)
        return ClaudeAgentOptions(
            cwd=str(self._folder),
            model=self._settings.model,
            effort=self._settings.effort,  # type: ignore[arg-type]
            system_prompt={"type": "preset", "preset": "claude_code", "append": prompt},
            permission_mode="acceptEdits",
            tools=BUILT_IN_TOOLS,
            disallowed_tools=DISALLOWED_TOOLS,
            mcp_servers={OFFICEBUILD_SERVER: {"type": "http", "url": self._settings.mcp_url}},
            strict_mcp_config=True,
            setting_sources=[],
            env=self._auth.agent_environment(),
            max_buffer_size=16 * 1024 * 1024,
            stderr=self._stderr,
            can_use_tool=self._can_use_tool,
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[self._limit_to_application])]},
            client_app="OfficeAssistant",
        )

    async def _receive(self, client: ClaudeSDKClient) -> None:
        """Reads what Claude says, until it stops."""

        try:
            async for message in client.receive_messages():
                self._handle(message)
            if not self._stopping and self._awaiting_result:
                self._failed("Claude stopped before finishing. Try again.")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if not self._stopping:
                LOGGER.warning("Claude stopped: %s", type(error).__name__)
                if self._awaiting_result:
                    self._failed("Claude stopped before finishing. Try again.")
        finally:
            if not self._stopping:
                self._client = None

    def _handle(self, message: Any) -> None:
        """Turns a message from Claude into events for OfficeAssistant."""

        if isinstance(message, AssistantMessage):
            if message.error:
                self._emit_error(plain_error(message.error, self._settings.name))
                self._error_emitted = True
            for block in message.content:
                if isinstance(block, TextBlock):
                    if block.text.strip():
                        self._events.emit("message", {"text": block.text})
                elif isinstance(block, ToolUseBlock):
                    self._tool_started(block.name)

        elif isinstance(message, ResultMessage):
            self._awaiting_result = False
            if message.is_error or message.subtype != "success":
                if not self._error_emitted:
                    self._emit_error(plain_result_error(message, self._settings.name))
            else:
                self._events.emit("done", {"text": message.result or ""})
            self._error_emitted = False
            self._on_result()

        elif isinstance(message, SystemMessage):
            if message.subtype == "init":
                self._check_build_tools(message.data)

    def _tool_started(self, name: str) -> None:
        """Tells OfficeAssistant when OfficeBuild starts a tool."""

        if name.startswith(OFFICEBUILD_PREFIX) and name not in BLOCKED_TOOLS:
            self._events.emit("tool", {"name": name[len(OFFICEBUILD_PREFIX) :], "state": "started"})

    def _check_build_tools(self, data: dict[str, Any]) -> None:
        """Notes when OfficeBuild's tools could not be reached."""

        for server in data.get("mcp_servers") or []:
            if server.get("name") == OFFICEBUILD_SERVER and server.get("status") in ("failed", "needs-auth"):
                LOGGER.warning("OfficeBuild's MCP server is %s", server.get("status"))

    def _failed(self, message: str) -> None:
        """Ends the turn with a plain message."""

        self._awaiting_result = False
        self._error_emitted = False
        self._emit_error(message)
        self._on_result()

    def _emit_error(self, message: str) -> None:
        self._events.emit("error", {"message": message})

    def _stderr(self, line: str) -> None:
        """Keeps Claude Code's own output out of the container log.

        Its error output can hold a link or a request detail. The plain error
        is taken from the result message instead.
        """

        LOGGER.debug("Claude Code wrote %d characters to its error output", len(line))

    async def _limit_to_application(self, input_data: Any, tool_use_id: Any, context: Any) -> Any:
        """Checks every file tool, including those the permission mode allows.

        This resolves the path, so a link inside the application cannot reach
        the AI's sign in or anything else outside the application.
        """

        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input") or {}
        if tool_name in BLOCKED_TOOLS:
            return {
                "hookSpecificOutput": {
                    "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "OfficeAssistant does not allow that action.",
                }
            }
        if tool_name == "Glob":
            pattern = tool_input.get("pattern")
            if isinstance(pattern, str) and (pattern.startswith("/") or ".." in pattern):
                return {
                    "hookSpecificOutput": {
                        "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
                        "permissionDecision": "deny",
                        "permissionDecisionReason": "Only the application's own folder can be searched.",
                    }
                }
        path = tool_path(tool_name, tool_input)
        if path is not None and is_secret_file(path):
            return {
                "hookSpecificOutput": {
                    "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "OfficeBuild gives the person its own page for secrets.",
                }
            }
        if path is None or self._is_in_application(path):
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
                "permissionDecision": "deny",
                "permissionDecisionReason": "Only the application's own folder can be read or changed.",
            }
        }

    async def _can_use_tool(self, tool_name: str, input_data: dict[str, Any], context: Any) -> Any:
        """Allows only the application's files, and asks about anything else."""

        if tool_name == "AskUserQuestion":
            return await self._ask_user_question(input_data)

        if tool_name in BLOCKED_TOOLS:
            return PermissionResultDeny(message="OfficeAssistant does not allow that action.")

        if tool_name.startswith(OFFICEBUILD_PREFIX):
            return PermissionResultAllow(updated_input=input_data)

        path = tool_path(tool_name, input_data)
        if path is not None and not self._is_in_application(path):
            return PermissionResultDeny(message="Only the application's own folder can be read or changed.")

        if tool_name in ("Read", "Glob", "Grep", "Write", "Edit"):
            return PermissionResultAllow(updated_input=input_data)

        allowed = await self._ask_permission(tool_name, input_data)
        return PermissionResultAllow(updated_input=input_data) if allowed else PermissionResultDeny(
            message="The person did not allow that action."
        )

    def _is_in_application(self, value: str) -> bool:
        """Whether a path is inside the application's folder."""

        if not value.strip():
            return True
        path = Path(value)
        if not path.is_absolute():
            path = self._folder / path
        try:
            path.resolve().relative_to(self._folder.resolve())
            return True
        except (OSError, ValueError):
            return False

    async def _ask_permission(self, tool_name: str, input_data: dict[str, Any]) -> bool:
        """Asks the person whether a tool may run."""

        text = describe_tool(tool_name, input_data)
        try:
            answer = await self._questions.ask(text, ["Allow", "Do not allow"])
        except QuestionCancelled:
            return False
        return answer.strip().lower() in ("allow", "yes", "ok")

    async def _ask_user_question(self, input_data: dict[str, Any]) -> Any:
        """Turns Claude's questions into the interface's question events."""

        questions = input_data.get("questions") or []
        answers: dict[str, str] = {}
        try:
            for question in questions:
                text = str(question.get("question") or "Claude needs a choice.")
                options = [
                    str(option.get("label"))
                    for option in (question.get("options") or [])
                    if option.get("label") is not None
                ][:4]
                answers[text] = await self._questions.ask(text, options or ["OK"])
        except QuestionCancelled:
            return PermissionResultDeny(message="The person did not answer.")
        return PermissionResultAllow(updated_input={"questions": questions, "answers": answers})


def is_secret_file(value: str) -> bool:
    """Whether a file usually holds a password, key or other secret."""

    name = Path(value).name.lower()
    return (
        name == ".env"
        or name.startswith(".env.")
        or name in ("credentials", "credentials.json", "id_rsa", "id_ed25519")
        or name.endswith((".pem", ".key", ".p12", ".pfx"))
    )


def tool_path(tool_name: str, input_data: dict[str, Any]) -> str | None:
    """Obtains the path a file tool works on, when it names one."""

    if tool_name in ("Read", "Write", "Edit"):
        path = input_data.get("file_path")
        return path if isinstance(path, str) else None
    if tool_name in ("Glob", "Grep"):
        path = input_data.get("path")
        return path if isinstance(path, str) else None
    return None


def describe_tool(tool_name: str, input_data: dict[str, Any]) -> str:
    """Describes a tool request in plain words."""

    path = tool_path(tool_name, input_data)
    if tool_name in ("Write", "Edit"):
        return f"Claude wants to change {path or 'a file'}. Allow this?"
    if tool_name == "Read":
        return f"Claude wants to read {path or 'a file'}. Allow this?"
    if tool_name in ("Glob", "Grep"):
        return f"Claude wants to look through {path or 'the application'}. Allow this?"
    return "Claude wants to use another tool. Allow this?"


def plain_error(error: str, name: str) -> str:
    """Turns Claude Code's error into plain words for the person."""

    if error == "authentication_failed":
        return f"{name} could not sign in. Open the sign in page and check the sign in."
    if error == "billing_error":
        return f"{name} could not be used because of a billing problem. Check the Anthropic account."
    if error == "rate_limit":
        return f"{name} is busy right now. Try again in a moment."
    if error == "invalid_request":
        return f"{name} could not understand the request. Try saying it in another way."
    return f"{name} had a problem. Try again in a moment."


def plain_result_error(message: ResultMessage, name: str) -> str:
    """Turns the end of a failed turn into plain words."""

    if message.api_error_status == 401:
        return f"{name} could not sign in. Open the sign in page and check the sign in."
    if message.api_error_status == 429:
        return f"{name} is busy right now. Try again in a moment."
    if (message.api_error_status is not None) and (message.api_error_status >= 500):
        return f"{name} had a problem. Try again in a moment."
    if message.subtype == "error_max_turns":
        return f"{name} stopped because the change took many steps. Ask it to continue."
    if message.subtype == "error_max_budget_usd":
        return f"{name} stopped because it reached its spending limit."
    if message.subtype == "error_during_execution":
        return f"{name} could not finish. Try again."
    return f"{name} could not finish. Try again."
