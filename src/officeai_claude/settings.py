"""Settings of the Claude provider image, read from the environment."""

from __future__ import annotations

import base64
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_WORK = "/work"
DEFAULT_MCP_URL = "http://officeassistant:7879/mcp"
DEFAULT_NAME = "Claude"
DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"
DEFAULT_AUTH_MODE = "api_key"

AUTH_MODES = ("api_key", "account")
EFFORTS = ("low", "medium", "high", "xhigh", "max")

# The models the person may choose. The plain names are shown only when the
# person opens the AI's setting, never in the main screen.
MODELS = (
    {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"},
    {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"},
)
MODEL_IDS = {model["id"] for model in MODELS}

# Plain names, so the person sees the model rather than its identifier.
MODEL_NAMES = {
    "claude-fable-5-2": "Claude Fable 5.2",
    "claude-fable-5-1": "Claude Fable 5.1",
    "claude-fable-5": "Claude Fable 5",
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-opus-5": "Claude Opus 5",
    "claude-opus-4-8": "Claude Opus 4.8",
    "claude-opus-4-7": "Claude Opus 4.7",
    "claude-opus-4-6": "Claude Opus 4.6",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-sonnet-5": "Claude Sonnet 5",
    "claude-sonnet-4-6": "Claude Sonnet 4.6",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-haiku-4-5": "Claude Haiku 4.5",
}

# Variables a development machine may have set, which would otherwise point the
# agent at another account or another service. The image uses its own sign in.
UNSET_ALWAYS = (
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "CLAUDE_CONFIG_DIR",
)

# The image shown for the agent. It is part of the agent interface, so
# OfficeAssistant shows the provider's own image and name.
AGENT_IMAGE = "data:image/svg+xml;base64," + base64.b64encode(
    (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="16" fill="#d97757"/>'
        '<path d="M32 11v42M11 32h42M17 17l30 30M47 17L17 47" '
        'stroke="#fff" stroke-width="5" stroke-linecap="round"/>'
        "</svg>"
    ).encode("utf-8")
).decode("ascii")


@dataclass(frozen=True)
class Settings:
    """What the server needs to run."""

    home: Path
    work: Path
    mcp_url: str
    name: str
    model: str
    effort: str
    auth_mode: str
    # OfficeAssistant's own MCP server, with the web window, or None when not given
    web_mcp_url: str | None = None

    @classmethod
    def from_environment(cls) -> "Settings":
        home = Path(os.environ.get("HOME") or Path.home())
        work = Path(os.environ.get("OFFICEASSISTANT_WORK") or DEFAULT_WORK)
        auth_mode = os.environ.get("OFFICEAI_SIGN_IN", DEFAULT_AUTH_MODE).strip().lower()
        if auth_mode not in AUTH_MODES:
            raise ValueError("OFFICEAI_SIGN_IN must be api_key or account")
        effort = os.environ.get("OFFICEAI_EFFORT", DEFAULT_EFFORT).strip().lower()
        if effort not in EFFORTS:
            effort = DEFAULT_EFFORT
        return cls(
            home=home,
            work=work,
            mcp_url=os.environ.get("OFFICEBUILD_MCP_URL", DEFAULT_MCP_URL),
            name=os.environ.get("OFFICEASSISTANT_AI_NAME", DEFAULT_NAME),
            model=os.environ.get("OFFICEAI_MODEL", DEFAULT_MODEL),
            effort=effort,
            auth_mode=auth_mode,
            web_mcp_url=os.environ.get("OFFICEASSISTANT_MCP_URL", "").strip() or None,
        )

    @property
    def settings_file(self) -> Path:
        """File holding the person's settings, never a token in the clear."""
        return self.home / ".officeai" / "settings.json"


def model_name(model: str) -> str:
    """Obtains the plain name of the model."""

    return os.environ.get("OFFICEAI_MODEL_NAME") or MODEL_NAMES.get(model, model)


def sanitize_environment(settings: Settings) -> None:
    """Removes sign in state a development machine may have exported.

    The image keeps its own sign in in its own home folder. Without this, the
    Claude Code process would use a token from the machine running it.
    """

    for name in UNSET_ALWAYS:
        os.environ.pop(name, None)
    for name in list(os.environ):
        if name.startswith("ANTHROPIC_DEFAULT_"):
            os.environ.pop(name, None)
    if settings.auth_mode == "account":
        # The development path signs in with the Claude account itself.
        os.environ.pop("ANTHROPIC_API_KEY", None)


def _read_settings(settings: Settings) -> dict:
    """Reads the person's settings file, or an empty mapping."""

    try:
        stored = json.loads(settings.settings_file.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return {}
    return stored if isinstance(stored, dict) else {}


def _write_settings(settings: Settings, **updates) -> None:
    """Keeps the person's settings in their own folder, readable by them alone."""

    stored = _read_settings(settings)
    stored.update(updates)
    folder = settings.settings_file.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=".settings-", suffix=".json")
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(stored, output)
            output.write("\n")
        os.replace(temporary, settings.settings_file)
        os.chmod(settings.settings_file, 0o600)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def read_api_key(settings: Settings) -> str | None:
    """Obtains the Anthropic API key, from the environment or the settings file.

    Returns:
        The key, or None when none is configured.
    """

    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    key = _read_settings(settings).get("apiKey")
    return key.strip() if isinstance(key, str) and key.strip() else None


def save_api_key(settings: Settings, key: str) -> None:
    """Keeps the API key in the person's own folder."""

    _write_settings(settings, apiKey=key)


def read_model(settings: Settings) -> str | None:
    """Obtains the model the person chose, or <code>None</code>."""

    model = _read_settings(settings).get("model")
    return model if isinstance(model, str) and model in MODEL_IDS else None


def save_model(settings: Settings, model: str) -> None:
    """Keeps the person's choice of model."""

    _write_settings(settings, model=model)
