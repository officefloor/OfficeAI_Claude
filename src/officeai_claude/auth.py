"""Signing in to Claude, by API key in production or account in development."""

from __future__ import annotations

import asyncio
import os
import urllib.error
import urllib.request
from pathlib import Path

from .redact import register_secret
from .settings import Settings, read_api_key


class Auth:
    """Sign in state of the AI provider."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.mode = settings.auth_mode

    def api_key(self) -> str | None:
        """Obtains the API key, in the production path only."""

        if self.mode != "api_key":
            return None
        key = read_api_key(self.settings)
        if key:
            register_secret(key)
        return key

    def account_credentials_present(self) -> bool:
        """Whether Claude Code has a stored account sign in."""

        credentials = self.settings.home / ".claude" / ".credentials.json"
        try:
            return credentials.is_file() and credentials.stat().st_size > 0
        except OSError:
            return False

    def is_ready(self) -> bool:
        """Whether the AI can be used."""

        if self.mode == "api_key":
            return self.api_key() is not None
        return self.account_credentials_present()

    def agent_environment(self) -> dict[str, str]:
        """Environment for the Claude Code process, with its own sign in."""

        environment = {
            "HOME": str(self.settings.home),
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        if self.mode == "api_key":
            key = self.api_key()
            if key:
                environment["ANTHROPIC_API_KEY"] = key
        return environment


def sign_in_message(auth: Auth) -> str:
    """Plain words telling the person how to sign in."""

    if auth.mode == "account":
        return "Claude is not signed in. Open the sign in page and sign in with your Claude account."
    return "Claude is not signed in. Open the sign in page and add an Anthropic API key."


async def verify_api_key(key: str) -> str:
    """Checks an API key with Anthropic.

    Returns:
        <code>valid</code>, <code>invalid</code>, or <code>unreachable</code>.
    """

    def check() -> str:
        request = urllib.request.Request(
            "https://api.anthropic.com/v1/models?limit=1",
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return "valid" if response.status == 200 else "invalid"
        except urllib.error.HTTPError as error:
            if error.code == 429:
                # Rate limited, so the key itself was accepted.
                return "valid"
            if error.code in (401, 403):
                return "invalid"
            return "unreachable"
        except (urllib.error.URLError, TimeoutError, OSError):
            return "unreachable"

    return await asyncio.to_thread(check)


def credentials_file(settings: Settings) -> Path:
    """File Claude Code stores its account sign in in."""

    return settings.home / ".claude" / ".credentials.json"


def browser_program() -> str:
    """Program Claude Code opens web pages with, on the xpra display."""

    return os.environ.get("OFFICEAI_BROWSER", "/usr/local/bin/officeai-browser")
