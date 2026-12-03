"""Claude account sign in for development, in the AI's own browser."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from .auth import browser_program
from .settings import Settings

LOGGER = logging.getLogger(__name__)

LOGIN_TIMEOUT_SECONDS = 10 * 60


def find_claude_cli() -> str:
    """Finds the Claude Code program bundled with the Agent SDK."""

    configured = os.environ.get("OFFICEAI_CLAUDE_CLI")
    if configured:
        return configured
    try:
        import claude_agent_sdk

        bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
        if bundled.is_file():
            return str(bundled)
    except Exception:
        pass
    found = shutil.which("claude")
    if found:
        return found
    raise FileNotFoundError("The Claude Code program could not be found")


def account_environment(settings: Settings) -> dict[str, str]:
    """Environment for the account sign in, without any API key."""

    environment = dict(os.environ)
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_SMALL_FAST_MODEL",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CONFIG_DIR",
    ):
        environment.pop(name, None)
    for name in list(environment):
        if name.startswith("ANTHROPIC_DEFAULT_"):
            environment.pop(name, None)
    environment.update(
        {
            "HOME": str(settings.home),
            "BROWSER": browser_program(),
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
    )
    return environment


@dataclass(frozen=True)
class LoginState:
    """What the sign in page shows."""

    status: str = "idle"
    message: str = ""
    address: str | None = None


class AccountLogin:
    """Runs Claude Code's account sign in, shown in the AI's browser."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._state = LoginState()
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self._cancelled = False

    def state(self) -> LoginState:
        """Obtains the current state, for the page."""

        return self._state

    def is_running(self) -> bool:
        """Whether a sign in is in progress."""

        return self._task is not None and not self._task.done()

    async def start(self, force: bool = False) -> None:
        """Starts the account sign in, unless one is already running.

        Args:
            force: Sign in again, replacing a stored sign in that may have
                expired.
        """

        if self.is_running():
            return
        if self.credentials_present() and not force:
            return
        if force:
            try:
                (self.settings.home / ".claude" / ".credentials.json").unlink()
            except FileNotFoundError:
                pass
            except OSError:
                LOGGER.warning("The old Claude sign in could not be removed")
        self._cancelled = False
        self._state = LoginState("running", "A browser window is opening for you to sign in.")
        self._task = asyncio.create_task(self._run())

    async def cancel(self) -> None:
        """Stops a sign in, as the container is stopping."""

        self._cancelled = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._task = None

    def credentials_present(self) -> bool:
        """Whether Claude Code has stored an account sign in."""

        credentials = self.settings.home / ".claude" / ".credentials.json"
        try:
            return credentials.is_file() and credentials.stat().st_size > 0
        except OSError:
            return False

    async def _run(self) -> None:
        process: asyncio.subprocess.Process | None = None
        reader: asyncio.Task[None] | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                find_claude_cli(),
                "auth",
                "login",
                "--claudeai",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=account_environment(self.settings),
            )
            self._process = process
            reader = asyncio.create_task(self._read(process))

            deadline = asyncio.get_running_loop().time() + LOGIN_TIMEOUT_SECONDS
            while asyncio.get_running_loop().time() < deadline:
                if self.credentials_present():
                    self._state = LoginState("connected", "Claude is connected. You can close this window.")
                    return
                if process.returncode is not None:
                    break
                await asyncio.sleep(1)

            if self.credentials_present():
                self._state = LoginState("connected", "Claude is connected. You can close this window.")
            elif self._cancelled:
                self._state = LoginState("idle", "")
            elif asyncio.get_running_loop().time() >= deadline:
                self._state = LoginState("failed", "The sign in did not finish in time. Try again.")
            else:
                self._state = LoginState("failed", "The sign in did not finish. Try again.")
        except asyncio.CancelledError:
            raise
        except FileNotFoundError:
            LOGGER.error("The Claude Code program was not found")
            self._state = LoginState("failed", "Claude Code could not be started. Try again.")
        except Exception as error:
            LOGGER.warning("Account sign in failed: %s", type(error).__name__)
            self._state = LoginState("failed", "Claude could not sign in. Try again.")
        finally:
            self._process = None
            if reader is not None:
                reader.cancel()
                try:
                    await reader
                except (asyncio.CancelledError, Exception):
                    pass
            if process is not None:
                await self._stop_process(process)

    async def _read(self, process: asyncio.subprocess.Process) -> None:
        """Reads what Claude Code prints, without logging it.

        The address is shown on the page in case the browser did not open. It
        is never logged.
        """

        if process.stdout is None:
            return
        while True:
            try:
                line = await process.stdout.readline()
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            for token in text.split():
                if token.startswith("https://") and "claude.ai/oauth" in token:
                    self._state = replace(self._state, address=token)

    @staticmethod
    async def _stop_process(process: asyncio.subprocess.Process) -> None:
        """Stops Claude Code once the sign in is done or no longer wanted."""

        if process.returncode is not None:
            return
        try:
            process.terminate()
            await asyncio.wait_for(process.wait(), timeout=5)
        except (ProcessLookupError, asyncio.TimeoutError):
            try:
                process.kill()
                await process.wait()
            except ProcessLookupError:
                pass
        except Exception:
            pass
